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
3. **Code owns the initial `kanban_show` call.** The dispatcher already does the equivalent at
   spawn time: `gateway/session_kanban.py::build_kanban_policy` calls
   `hermes_cli.kanban_db.build_worker_context`, and `_run_task_turns` builds the worker's first
   message as `skills + context['context'] + frame['text']`. `kanban_show`'s `worker_context`
   field is that same string (`tools/kanban_tools.py::_handle_show`). The remaining overhead is
   `KANBAN_GUIDANCE` in `agent/prompt_builder.py`, whose step 1 tells every dispatcher worker to
   "Call `kanban_show()` first" — an agent decision for information the code already injected.
   `patches/kanban-guidance.patch` replaces that step with a statement that the context is
   injected; `kanban_show(task_id=...)` remains for child cards and thread refreshes. The patch
   is applied by `scripts/apply-guidance-patch.py` (idempotent, `--check` by default).
4. **Kanban comments are durable memory.** The profile's `SOUL.md` says so in one line: short
   decisions, evidence, commit/series state, blockers at checkpoints. Nothing instructs the
   worker to re-read the card to get started.

## Layout

```
distribution.yaml              profile distribution manifest
config.yaml                    minimal profile config (installed)
SOUL.md                        minimal worker instructions (installed)
patches/kanban-guidance.patch  removes the framework's "call kanban_show() first" step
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

Scaffold + verified install path. Next: dispatch a real card to `task-worker` and measure the
fixed prompt (`hermes -p task-worker prompt-size`) against a default-profile worker.
