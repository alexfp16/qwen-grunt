# qwen-grunt

A Claude Code skill that turns a local model into Claude's grunt worker. Claude plans the job, writes a short brief,
checks the result and does the final review. The local model (Qwen4-35B-A3B in my tests) writes the code and the
tests and reads the big logs. Your Claude usage goes on the parts that need judgement.

It pays off on big writing jobs. On small ones it roughly breaks even and takes longer.

Video with the full tests: [Claude Code With a Local LLM: Up to 45% Less Usage on Big Jobs](https://youtu.be/1oHdKkF1pcU)

## Results

Five coding tasks, three runs each with Claude alone and with the skill: 30 runs, all 30 passed hidden tests.
Claude handed off 12 jobs, and all 12 were accepted on the first try.

Change with the skill compared with Claude alone, mean of 3 runs:

| Task | Claude output tokens | Cache reads | Net weighted usage |
|---|---|---|---|
| Split a 2,000-line file into 12 | -50% | -26% | **-45%** |
| Pydantic v1 to v2 upgrade | -21% | +15% | **-13%** |
| Login + password reset | -34% | +36% | **-2%** |
| Write tests, then fix the bugs | -30% | +69% | **0%** |
| Find a crash in an 11 MB log | not handed off | not handed off | flat |

"Net weighted usage" weights each token type by Anthropic's API price ratios. How Claude Pro counts usage isn't
published, so treat it as an estimate, not a reading of your plan's meter.

It costs time: the file split went from 2.7 to 9.9 minutes, and tests-then-fix from 1.4 to 5.8.

Setup: RTX 3060 12 GB, Qwen4-35B-A3B (Unsloth UD-Q4_K_XL) on Strata 0.2.29, pi 1.10.0, Claude Code with Opus 5.5 at
default effort. These runs used qwen-grunt 0.1.0. Version 0.1.2 adds the check for a stopped local model described
below; the benchmark was not repeated on it.

## How it works

- `skills/qwen-grunt/SKILL.md` tells Claude **when** to hand work off (about 40+ lines to write from a clear spec,
  1,500+ lines to read, the same change in 3+ places, tests) and **what to keep** (planning, design decisions,
  small edits, the final check). It also tells Claude to wait for a job to finish instead of checking on it,
  because every check costs usage.
- `skills/qwen-grunt/scripts/qwen_grunt.py` runs one job. It starts a coding agent ([pi](https://pi.dev) by default)
  on your local model, prints one line per action, and stops the job at its caps (30 minutes, 100K output tokens or
  80 turns by default). Then it reports why the job stopped, the model's final message, and every file added,
  changed or deleted.

## Requirements

- Claude Code (2.1.275 or later for the one-line install)
- Python 3.9+ (standard library only), available as `python`
- A local model behind an OpenAI-compatible server. I tested with Strata; llama.cpp, LM Studio, Ollama and vLLM
  offer the same kind of API but are untested here.
- The [pi](https://pi.dev) coding agent, with your server added as a provider in `~/.pi/agent/models.json`:

```json
{
  "providers": {
    "local": {
      "baseUrl": "http://127.0.0.1:8080/v1",
      "api": "openai-completions",
      "apiKey": "dummy",
      "models": [{ "id": "qwen4-35b-a3b-ud-q4_k_xl", "contextWindow": 131072, "maxTokens": 32768, "reasoning": true }]
    }
  }
}
```

To use another agent instead of pi, set `"command"` in the config to its non-interactive command as a list, with
`"{prompt}"` where the prompt goes. You then get its printed output as progress, and no token counts or token cap.

## Install

In Claude Code:

```
/plugin install qwen-grunt --marketplace alexfp16/qwen-grunt
```

Or copy the `skills/qwen-grunt` folder into `~/.claude/skills/`.

Then copy [`config.example.json`](skills/qwen-grunt/config.example.json) to `~/.config/qwen-grunt/config.json` and set
your server address, model and pi provider name. Set `"start_hint"` to the command you use to start your local model.

To test it, start your model and ask Claude: "run the qwen-grunt check".

## Use

Ask Claude as usual and add "use qwen-grunt", or let it pick the skill when a job is big. At the end Claude tells you
how many jobs it handed off and how many needed a retry.

You can keep the local model stopped so your GPU stays free. When a big job comes up, Claude tells you the model is
off, shows your `start_hint` command, and asks whether you want to start it or have Claude do the job. Small edits
never wait for it.

## Things to know

- **The local model runs with your user's access to your computer.** The instruction to stay inside the project folder
  is only a request to the model, not a sandbox. Commit first so you can undo its changes.
- I ran Claude Code in auto mode. In the default permission mode you may see approval prompts; I haven't tested that.
- Results depend on your model. Claude checks every result either way.
- Run one job at a time. Two jobs started at the same moment can mix up their progress and token counts.
- Briefs go in `.qwen/` in your project. Add it to `.gitignore` if you don't want to keep them.

## License

[MIT](LICENSE)
