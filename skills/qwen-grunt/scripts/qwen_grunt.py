#!/usr/bin/env python3
"""qwen-grunt worker: hand one job to a local model through a coding agent and report what it did.

    python qwen_grunt.py --brief .qwen/brief01.md          run a job in the current folder
    python qwen_grunt.py --check                           test the config and the local server

The local agent gets a one-line prompt pointing at the brief file, works in the current folder, and is stopped at
the job caps. While it works, one line per action is printed; at the end a report: why it stopped, the agent's
final message, and every file it added, changed or deleted (+/- lines), plus its token use when known.

Config (first found wins): $QWEN_GRUNT_CONFIG, ~/.config/qwen-grunt/config.json, config.json next to this
folder's parent (the skill folder). See config.example.json. Python 3.9+, standard library only.
"""
import argparse
import difflib
import glob
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
WINDOWS = os.name == "nt"
SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules", ".git", ".qwen", ".venv", "venv", ".mypy_cache"}
# Windows device names: Git Bash's `> nul` creates a real file called nul that most tools cannot read
RESERVED = {"nul", "con", "prn", "aux"} | {f"{d}{i}" for d in ("com", "lpt") for i in range(1, 10)}

DEFAULTS = {
    "agent": "pi",
    "server_url": "http://127.0.0.1:8080/v1",
    "model": "",
    "pi_provider": "",
    "pi_thinking": "high",
    "command": None,
    "max_minutes": 30,
    "max_output_tokens": 100000,
    "max_turns": 80,
    "max_file_snapshot_mb": 50,
    "start_hint": "",  # how the user starts the local model, shown when it is off (e.g. a launch command)
}
HELPER_OFF = 3  # exit code when the local model is not reachable


def off_message(cfg, msg):
    hint = cfg.get("start_hint")
    start = f" Start it with: {hint}" if hint else " The user starts it the way they usually do."
    return (f"HELPER OFF: {msg}.{start}\nFor a job that meets a hand-off trigger, ask the user before doing it "
            "yourself: they start the helper and you hand the job off, or you do it yourself.")


def load_config():
    paths = [os.environ.get("QWEN_GRUNT_CONFIG"), os.path.expanduser("~/.config/qwen-grunt/config.json"),
             os.path.join(os.path.dirname(HERE), "config.json")]
    for p in paths:
        if p and os.path.isfile(p):
            with open(p, encoding="utf8") as f:
                return {**DEFAULTS, **json.load(f)}, p
    return dict(DEFAULTS), None


# ---------- workspace snapshot and diff
def snapshot(root, max_mb):
    snap, budget = {}, max_mb * 1024 * 1024
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in files:
            if WINDOWS and name.split(".")[0].lower() in RESERVED:
                continue
            p = os.path.join(dirpath, name)
            try:
                size = os.path.getsize(p)
                data = open(p, "rb").read() if size <= budget else None
            except OSError:
                continue
            if data is not None:
                budget -= size
            key = os.path.relpath(p, root).replace("\\", "/")
            snap[key] = (hashlib.sha1(data).hexdigest() if data is not None else f"big:{size}:{os.path.getmtime(p)}", data)
    return snap


def as_lines(data):
    if data is None:
        return None
    try:
        return data.decode("utf8").splitlines()
    except UnicodeDecodeError:
        return None


def rel_key(path, root):
    """A path as the agent gave it -> the snapshot's key (relative to root, forward slashes)."""
    p = os.path.normpath(os.path.join(root, os.path.expanduser(path)))
    k = os.path.relpath(p, root).replace("\\", "/")
    return k.lower() if WINDOWS else k


def split_changes(changes, edited, root):
    """Split diff lines into (by the helper's edit/write tools, everything else). Files changed only through shell
    commands (the helper's or anyone's) land in the second list, so that list is "check who made these"."""
    mine = {rel_key(p, root) for p in edited}
    by_helper, other = [], []
    for line in changes:
        path = line.split()[1]
        (by_helper if (path.lower() if WINDOWS else path) in mine else other).append(line)
    return by_helper, other


def diff_report(before, after):
    out = []
    for path in sorted(set(before) | set(after)):
        b, a = before.get(path), after.get(path)
        if b and a and b[0] == a[0]:
            continue
        if not b:
            n = as_lines(a[1])
            out.append(f"  added    {path}" + (f"  (+{len(n)} lines)" if n is not None else ""))
        elif not a:
            out.append(f"  deleted  {path}")
        else:
            lb, la = as_lines(b[1]), as_lines(a[1])
            if lb is None or la is None:
                out.append(f"  changed  {path}")
                continue
            plus = minus = 0
            for d in difflib.unified_diff(lb, la, lineterm="", n=0):
                if d.startswith("+") and not d.startswith("+++"):
                    plus += 1
                elif d.startswith("-") and not d.startswith("---"):
                    minus += 1
            out.append(f"  changed  {path}  (+{plus} -{minus})")
    return out


# ---------- process handling
def start(cmd, cwd):
    kw = {"cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    if WINDOWS:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


def kill_tree(proc):
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass


def server_ok(cfg):
    url = (cfg.get("server_url") or "").rstrip("/")
    if not url:
        return True, "no server_url set, not checked"
    try:
        with urllib.request.urlopen(url + "/models", timeout=5) as r:
            ids = [d.get("id") for d in json.load(r).get("data", [])]
    except Exception as e:
        return False, f"cannot reach {url}/models ({type(e).__name__})"
    if cfg.get("model") and cfg["model"] not in ids:
        return False, f"server is up but does not list model {cfg['model']!r} (it lists: {', '.join(map(str, ids))})"
    return True, f"server up, models: {', '.join(map(str, ids))}"


# ---------- agents
class PiFollower:
    """Follows the session log pi writes, for live progress and token counts (usage.output includes thinking)."""

    def __init__(self):
        self.dir = os.path.expanduser(os.path.join("~", ".pi", "agent", "sessions"))
        self.known = set(glob.glob(os.path.join(self.dir, "*", "*.jsonl")))
        self.file, self.offset, self.buf = None, 0, b""
        self.turns = self.tokens = 0
        self.final = ""
        self.edited = set()  # paths the helper wrote with its own edit/write tools (raw, as it gave them)

    def poll(self, emit):
        if not self.file:
            new = [f for f in glob.glob(os.path.join(self.dir, "*", "*.jsonl")) if f not in self.known]
            if not new:
                return
            self.file = max(new, key=os.path.getmtime)
        try:
            with open(self.file, "rb") as f:
                f.seek(self.offset)
                data = f.read()
                self.offset = f.tell()
        except OSError:
            return
        self.buf += data
        while b"\n" in self.buf:
            line, self.buf = self.buf.split(b"\n", 1)
            try:
                r = json.loads(line.decode("utf8", "replace"))
            except ValueError:
                continue
            m = r.get("message") or {}
            if r.get("type") != "message" or m.get("role") != "assistant":
                continue
            self.turns += 1
            self.tokens += int((m.get("usage") or {}).get("output") or 0)
            texts = [b.get("text", "") for b in m.get("content") or [] if isinstance(b, dict) and b.get("type") == "text"]
            if any(t.strip() for t in texts):
                self.final = "\n".join(t for t in texts if t.strip())
            for b in m.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "toolCall":
                    a = b.get("arguments") or {}
                    if b.get("name") in ("write", "edit") and a.get("path"):
                        self.edited.add(str(a["path"]))
                    s = str(a.get("path") or a.get("command") or "").strip()
                    emit(f"{b.get('name')} {s.splitlines()[0][:100] if s else ''}")


def build_command(cfg, prompt):
    if cfg.get("command"):  # any other agent: a list with a {prompt} placeholder
        return [prompt if part == "{prompt}" else part for part in cfg["command"]]
    pi = shutil.which("pi")
    if not pi:
        sys.exit("qwen-grunt: `pi` is not on PATH. Install it or set \"command\" in the config.")
    cmd = [pi]
    if cfg.get("pi_provider"):
        cmd += ["--provider", cfg["pi_provider"]]
    if cfg.get("model"):
        cmd += ["--model", cfg["model"]]
    if cfg.get("pi_thinking"):
        cmd += ["--thinking", cfg["pi_thinking"]]
    return cmd + ["--print", prompt]


def main():
    ap = argparse.ArgumentParser(description="Hand one job to a local model and report what it did")
    ap.add_argument("--brief", help="job description file, inside the current folder (e.g. .qwen/brief01.md)")
    ap.add_argument("--check", action="store_true", help="test the config and the local server, run no job")
    ap.add_argument("--max-minutes", type=float)
    ap.add_argument("--max-tokens", type=int)
    a = ap.parse_args()
    cfg, cfg_path = load_config()
    if a.max_minutes:
        cfg["max_minutes"] = a.max_minutes
    if a.max_tokens:
        cfg["max_output_tokens"] = a.max_tokens
    ok, msg = server_ok(cfg)
    if a.check:
        print(f"config: {cfg_path or 'none found, using defaults'}")
        print(f"agent: {cfg['command'][0] if cfg.get('command') else 'pi'}  model: {cfg.get('model') or '(agent default)'}")
        print(("OK: " + msg) if ok else off_message(cfg, msg))
        sys.exit(0 if ok else HELPER_OFF)
    if not a.brief:
        ap.error("--brief is required (or use --check)")
    if not ok:
        print(off_message(cfg, msg), file=sys.stderr)
        sys.exit(HELPER_OFF)
    cwd = os.getcwd()
    brief = os.path.abspath(a.brief)
    rel = os.path.relpath(brief, cwd).replace("\\", "/")
    if not os.path.isfile(brief) or rel.startswith(".."):
        sys.exit(f"qwen-grunt: put the brief in a file inside the current folder (got {a.brief})")
    # one line: Windows .cmd shims (npm installs) cut arguments at the first newline
    prompt = (f"Read the job description in {rel} and do exactly what it asks. Work only inside this folder. "
              "When you are finished, reply with a short summary of what you did and anything you could not do.")
    cmd = build_command(cfg, prompt)
    use_pi = not cfg.get("command")
    follower = PiFollower() if use_pi else None
    before = snapshot(cwd, cfg["max_file_snapshot_mb"])
    t0 = time.time()

    def emit(text):
        el = int(time.time() - t0)
        tok = f" | {follower.tokens / 1000:.1f}K tok" if follower else ""
        print(f"[local turn {follower.turns if follower else '-'}{tok} | {el // 60}:{el % 60:02d}] {text}", flush=True)

    proc = start(cmd, cwd)
    print(f"qwen-grunt: started on {rel} (caps: {cfg['max_minutes']:g} min, "
          f"{cfg['max_output_tokens'] // 1000}K output tokens, {cfg['max_turns']} turns)", flush=True)
    tail = []

    def pump():  # always drain the agent's output; for non-pi agents it is the progress feed
        for raw in iter(proc.stdout.readline, b""):
            line = raw.decode("utf8", "replace").rstrip()
            if line:
                tail.append(line)
                del tail[:-40]
                if not use_pi:
                    emit(line[:140])
    threading.Thread(target=pump, daemon=True).start()
    reason = "finished"
    while proc.poll() is None:
        if follower:
            follower.poll(emit)
            if follower.turns >= cfg["max_turns"]:
                reason = f"stopped at the {cfg['max_turns']}-turn cap"
            elif follower.tokens >= cfg["max_output_tokens"]:
                reason = f"stopped at the {cfg['max_output_tokens'] // 1000}K output-token cap"
        if time.time() - t0 >= cfg["max_minutes"] * 60:
            reason = f"stopped at the {cfg['max_minutes']:g}-minute cap"
        if reason != "finished":
            kill_tree(proc)
            break
        time.sleep(1)
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
    time.sleep(1)
    if follower:
        follower.poll(emit)
    if reason == "finished" and proc.returncode not in (0, None):
        reason = f"the agent exited with code {proc.returncode}"
    wall = time.time() - t0
    changes = diff_report(before, snapshot(cwd, cfg["max_file_snapshot_mb"]))
    print("\n=== qwen-grunt report ===")
    usage = f", {follower.turns} turns, {follower.tokens:,} output tokens" if follower else ""
    print(f"result: {reason} after {wall / 60:.1f} min{usage}")
    def show(lines):
        print("\n".join(lines[:60]) + (f"\n  ... and {len(lines) - 60} more" if len(lines) > 60 else ""))

    if not changes:
        print("files: none added, changed or deleted")
        by_helper, other = [], []
    elif follower:
        by_helper, other = split_changes(changes, follower.edited, cwd)
        if by_helper:
            print("files the local model wrote with its edit/write tools:")
            show(by_helper)
        if other:
            print("other changes in this folder while the job ran (made by you, by another process, or by the local "
                  "model's shell commands; check which):")
            show(other)
    else:  # other agents: no tool log to attribute changes with
        by_helper, other = [], changes
        print("files changed in this folder while the job ran (by the local model, or by you if you edited in the "
              "meantime):")
        show(changes)
    final = (follower.final if follower else "\n".join(tail[-15:])).strip() or "(no final message)"
    print("local model's final message:\n" + (final[:2500] + " ... [cut]" if len(final) > 2500 else final))
    print("Check its work before relying on it.")
    log_dir = os.environ.get("QWEN_GRUNT_LOG")
    if log_dir:  # optional job log (benchmarks)
        os.makedirs(log_dir, exist_ok=True)
        n = len(glob.glob(os.path.join(log_dir, "job*.json"))) + 1
        if follower and follower.file and os.path.exists(follower.file):
            shutil.copy(follower.file, os.path.join(log_dir, f"job{n:02d}.transcript.jsonl"))
        shutil.copy(brief, os.path.join(log_dir, f"job{n:02d}.brief.md"))
        with open(os.path.join(log_dir, f"job{n:02d}.json"), "w", encoding="utf8") as f:
            json.dump({"job": n, "brief": rel, "reason": reason, "wall_s": round(wall, 1),
                       "turns": follower.turns if follower else None,
                       "output_tokens": follower.tokens if follower else None, "changes": changes,
                       "changes_by_helper_tools": by_helper, "changes_other": other,
                       "final_message": final[:4000], "start": t0}, f, indent=2)


if __name__ == "__main__":
    main()
