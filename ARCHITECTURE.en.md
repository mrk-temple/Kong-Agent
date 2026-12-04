# How Kong-Agent works

[Home](README.md) · [简体中文架构](ARCHITECTURE.md)

The browser interface, CLI, and terminal UI share the application layer. The model proposes a decision; the runtime authorizes it, executes allowed actions, and checks the resulting evidence.

```text
Prepare context → structured decision → authorization → tool + observation
  → state transition → checkpoint → continue, wait, stop, fail, or complete
```

## Execution and completion

PLAN approval covers a particular revision. It does not authorize later changes to that revision. The completion gate separates a reply ending from a task passing its checks. A successful write is an observation, not proof that the artifact satisfies an agreed constraint. The no-key demo makes the distinction visible by reading a file back and checking its contents.

An interruption can leave an action intent without a confirmed outcome. The runtime requires reconciliation before resuming that action rather than automatically repeating it. See [recovery](RECOVERY.md).

## Memory and context

The context compiler prepares the model's run input. The separate SQLite Memory Core stores durable records. Explicit saves, corrections, and scoped recall are different from model training. A recalled record is not authorization to act. Automatic retention of ordinary conversation is off by default. See [memory guide](MEMORY_GUIDE.md) for commands, supported operations, and limits.

## Code map

| Layer | Paths |
| --- | --- |
| Shared application and memory bridge | [src/kong/application](src/kong/application) |
| Decisions, execution, and completion | [src/kong/runtime](src/kong/runtime) |
| Durable memory and context continuity | [src/kong/memory](src/kong/memory) · [src/kong/continuity](src/kong/continuity) |
| UI and local API | [web](web) · [src/kong/local_api](src/kong/local_api) |
| Evaluation and tests | [src/kong/evaluation](src/kong/evaluation) · [tests](tests) |

The scripted demo does not establish live-model reliability. Workspace restrictions are not equivalent to OS isolation. See [evaluation](EVALUATION.md) and the [release checklist](PUBLIC_RELEASE_CHECKLIST.md) for the supported evidence and its limits.
