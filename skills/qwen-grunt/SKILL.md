---
name: qwen-grunt
description: Hand the bulk of a coding job (writing code from a clear spec, writing tests, reading big logs or files, repetitive edits) to a free local model such as Qwen4 running on this PC, so Claude's own usage goes on planning, review and the final check. Use for any task where Claude would otherwise write a lot of code or read a lot of text itself.
when_to_use: The user says "use the local model", "use qwen-grunt", "hand it to Qwen", "save my Claude usage", or the task involves writing more than a few dozen lines, writing tests, or digging through large files or logs.
allowed-tools: Bash(python "${CLAUDE_SKILL_DIR}/scripts/qwen_grunt.py" *) PowerShell(python "${CLAUDE_SKILL_DIR}/scripts/qwen_grunt.py" *)
---

# qwen-grunt: you plan and check, the local model does the bulk

A local model (the "helper") runs on this computer through a coding agent. It costs nothing to use but is less
reliable than you. The user's Claude usage is limited, so your own output tokens are the expensive part: hand the
helper the work that would make you write or read a lot, and keep the parts that need judgement.

## When to hand off

Decide for each piece of work, before you start doing it yourself. Hand it off when **any** of these is true:

1. You would write or rewrite about **40 lines or more**, and you can say exactly what the result must do.
2. You need the findings from **about 1,500 lines or more** of logs, data or unfamiliar code, not the text itself.
3. The **same mechanical change** goes into 3 or more places or files.
4. **Tests** have to be written from a spec, a README or existing behaviour.

Do it yourself when the change is small (under ~40 lines), when it needs design judgement you cannot write down
precisely, when the brief would be as long as the change, and for the final check. A small codebase is not a
reason to skip the helper: what counts is how much **you** would write or read.

Hand off the **main** work. Don't give the helper side jobs (extra harnesses, nice-to-have checks) while you still
do the main work yourself: that adds cost and saves nothing.

## How to run a job

0. Once per session, before your first hand-off, check that the helper is up:
   `python "${CLAUDE_SKILL_DIR}/scripts/qwen_grunt.py" --check`. If it says the helper is off, see
   "When the helper is off" below before you do the work yourself.
1. Write the brief to a file inside the project, e.g. `.qwen/brief01.md` (one job per brief, template below).
2. Start it **in the background** from the project folder:
   `python "${CLAUDE_SKILL_DIR}/scripts/qwen_grunt.py" --brief .qwen/brief01.md`
   (use `python3` if that is the name on this system). Jobs take minutes. Each one is stopped at its caps
   (default 30 min / 100K output tokens).
3. **Wait for the finish notification. Do not keep checking the output while it runs**: every check re-reads your
   whole context and costs the user's usage. Meanwhile you may work on parts that touch other files.
4. Read the report it prints at the end: why it stopped, the helper's final message, and every file added,
   changed or deleted with +/- line counts. It separates the files the helper wrote with its own edit/write tools
   from other changes made in the folder while the job ran; those can be your own edits made in the meantime, or
   changes the helper made through shell commands.

Run one job at a time on any set of files; jobs on separate files may run side by side.

## Brief template

The helper sees only the brief and the project files, never this conversation. Every brief must stand alone:

```markdown
# Job: <one line>
Goal: <what must be true when it is done>
Read first: <files, with what to look for>
Change: <files to create or edit; exact names, signatures, formats, edge cases>
Do not change: <files or behaviour to leave alone>
Check: <a command to run, e.g. `python -m pytest -q tests/test_x.py`, and what it must show>
Reply with: <what to report back, e.g. the check output and anything left undone>
```

## Checking the result (always)

- Start from the report's file list: open the changed files that matter and run the check command yourself.
  Don't reread every file in full if the check proves the result.
- Good: accept it. Wrong or incomplete: **one** retry with a sharper brief that names what went wrong. If the
  retry fails too, do that part yourself.

## When the helper is off

Many users keep the local model stopped so their GPU is free, and start it only for big jobs. So when `--check` or
a job says the helper is off:
- **The work meets a hand-off trigger above:** don't quietly do it yourself, because that spends exactly the usage
  the user installed this skill to save. Stop and ask in one short message: name the job, say the helper is off,
  give the start command if the check printed one, and offer two choices: they start it and you hand the job off, or
  you do it yourself. Then wait for their answer. If they start it, run `--check` again before the hand-off.
- **Small work you would keep anyway:** just do it; don't ask.
- If the user already said to work without the helper in this session, don't ask again.

## At the end

Tell the user in one line how many jobs you handed off, how many needed a retry, and which parts you did yourself.

Heads-up for the user: the helper has the same access to this computer that you have. Commit first if you want an
easy way to undo its changes.
