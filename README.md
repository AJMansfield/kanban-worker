# kanban-workers

A Hermes **profile distribution** for a very-low-overhead kanban task worker.

The `feature-branch-workflow` skill stays in the default profile's skills directory: it is
useful as a document another agent can load on demand. It is *not* how a worker gets its
operating rules. Workers are spawned by the kanban dispatcher and should start with almost
nothing: a few lines of identity, four toolsets, and the task context already in front of them.

## Design

1. **Minimal instructions by default.** `SOUL.md` is two short paragraphs. No `AGENTS.md`, no
   bundled skills, no memory blocks: `distribution_owned` in `distribution.yaml` names only
   `SOUL.md` and `config.yaml`, so the installer creates the profile's `skills/` directory but
   ships nothing into it. `memory.*` is off in `config.yaml`.
2. **Minimal tools by default.** An explicit `platform_toolsets.cli` list is authoritative in
   `tools/toolsets.py` — no core/composite bundle is merged in. Only `file`, `kanban`, `skills`,
   `terminal` are enabled. `skills` stays so a skill can still be loaded on demand when a task
   needs it; indexing an empty skills directory costs essentially nothing.
3. **Code owns setup; the prompt says nothing about it.** The dispatcher injects context at
   spawn time: `gateway/session_kanban.py::build_kanban_policy` calls
   `hermes_cli.kanban_db.build_worker_context`, and `_run_task_turns` builds the worker's first
   message as `skills + context['context'] + frame['text']`; `kanban_show`'s `worker_context` is
   that same string (`tools/kanban_tools.py::_handle_show`). It also pins the working directory:
   `cwd = task.workspace_path` → `gateway/session_policy.py::build_policy` sets `TERMINAL_CWD`,
   and `agent/runtime_cwd.py::resolve_agent_cwd` is the single source of truth for the agent cwd.
   `KANBAN_GUIDANCE` still opened with an Orient step and a `cd $HERMES_KANBAN_WORKSPACE` step —
   decisions code had already made. Saying the agent doesn't need to make them is no better; it
   still puts the idea in the prompt. `patches/kanban-guidance.patch` deletes both steps and
   renumbers the lifecycle; `scripts/apply-guidance-patch.py` applies it (idempotent, `--check`
   by default). `kanban_show(task_id=...)` remains for child cards.
4. **Kanban comments are durable memory.** The profile's `SOUL.md` says so in one line: short
   decisions, evidence, commit/series state, blockers at checkpoints. `SOUL.md` and the patched
   guidance contain no orientation instruction, no injection explanation, no cd instruction, and
   no no-args `kanban_show()` reference. `tests/test_distribution.py` guards that the dispatcher
   still owns `TERMINAL_CWD`.

## Layout

```
distribution.yaml              profile distribution manifest
config.yaml                    minimal profile config (installed)
SOUL.md                        minimal worker instructions (installed)
patches/kanban-guidance.patch  deletes the framework's Orient and workspace steps
scripts/install.sh             install the profile + apply the patch
scripts/apply-guidance-patch.py  idempotent patch application (--check / --apply)
tests/test_distribution.py     validates manifest, config, SOUL.md and patch against live Hermes
README.md, AGENTS.md           development content (never installed into the profile)
```

## Install

```sh
./scripts/install.sh
```

Equivalent pieces:

```sh
hermes profile install /home/hermes/kanban-workers --yes --force   # -> profile "task-worker"
python3 scripts/apply-guidance-patch.py --apply                    # -> live Hermes source repo
python3 tests/test_distribution.py                                 # verify
```

`hermes profile update task-worker` re-pulls from this directory; only the two dist-owned files
are overwritten, user data is preserved. The patch target defaults to `/home/hermes/hermes-agent`
(the source repo the `hermes` launcher runs) and can be overridden with `--target` or
`HERMES_AGENT_ROOT`.

## Verify

```sh
python3 tests/test_distribution.py
hermes -p task-worker prompt-size          # measure the real fixed prompt
hermes kanban create --title ... --assignee task-worker ...
```

`tests/test_distribution.py` resolves the tool surface with Hermes' own
`tools/toolsets.py`, runs `plan_install` on this directory, and applies the patch to a scratch
copy of `agent/prompt_builder.py`. It never writes to the live install or the board.

## Status

Scaffold + verified install path. The `task-worker` profile is installed; the guidance patch is
verified applicable but **not applied** to the live Hermes source repo (still clean) — that is a
global change, so `./scripts/install.sh` is the opt-in step. Next: dispatch a real card to
`task-worker` and measure the fixed prompt against a default-profile worker.
