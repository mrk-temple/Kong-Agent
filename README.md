# Kong-Agent

**A local-first personal AI agent with editable memory and file tasks you can verify.**

[简体中文](README.zh-CN.md) · [Technical overview](ARCHITECTURE.en.md) · [Windows prerelease downloads](https://github.com/mrk-temple/Kong-Agent/releases)

## Try it without an API key

On Windows, run this in PowerShell. Kong will create a file, read it back, and check its contents against the agreed result.

```powershell
git clone https://github.com/mrk-temple/Kong-Agent.git
cd Kong-Agent
uv run --frozen --extra local --extra tui kong --global-memory-db .\.local-preview\demo-memory.db demo --auto-approve
```

You'll need Git, Python 3.12+, and [uv](https://docs.astral.sh/uv/getting-started/installation/). The first install needs network access. The demo uses scripted decisions and does not call a model. Remove `--auto-approve` to review and approve the plan yourself. The current terminal transcript and parts of the UI are in Simplified Chinese. In the demo, look for `kong-demo.txt`, `completed`, and the `1/1` acceptance count.

![Memory view in Kong-Agent with a confirmed sample record](assets/memory-preview.png)

*The Windows Local Preview shown with a synthetic memory record.*

## What makes Kong different?

- **Check what got done.** An action's success does not prove the task is complete. Kong can inspect file artifacts and show the evidence behind the result.
- **Correct what it remembers.** A separate SQLite Memory Core provides explicit saves and corrections, scoped recall, and source inspection. Ordinary chat does not automatically become durable memory by default.
- **Stay in control.** PLAN asks for approval of a specific revision. If an interruption leaves a write's result unknown, Kong does not blindly replay it.

## Use your own model

```powershell
.\scripts\start-local-preview.ps1
```

In the browser, enter your endpoint, model ID, and key in the model settings. Use a Chat Completions-compatible model that can produce Kong's structured decisions. Connection checks and live tasks call your provider and can incur charges. The preview listens on loopback and is primarily intended for Windows. Press **Ctrl+C** to stop the server.

The scripted demo checks installation and control flow; it is not a benchmark for a live model. Local workspace rules are not an OS sandbox.

## Documentation

| If you want to… | Start here |
| --- | --- |
| Understand runtime, memory, and recovery | [Technical overview](ARCHITECTURE.en.md) |
| Use the browser, CLI, or terminal interface | [User guide (中文)](USER_GUIDE.md) |
| Inspect, correct, or forget a memory | [Memory guide (中文)](MEMORY_GUIDE.md) |
| Read test limitations and recovery details | [Evaluation](EVALUATION.md) · [Recovery](RECOVERY.md) |
| Develop or check what changed | [Development](DEVELOPMENT.md) · [Changelog](CHANGELOG.md) |

If the demo fails, report your OS, Python and uv versions, command, and first error. Remove credentials and private paths from logs before sharing. [MIT License](LICENSE)
