# kanban-workers

A Hermes **profile distribution** for a very-low-overhead kanban task worker.

The `feature-branch-workflow` skill stays in the default profile's skills directory: it is
useful as a document another agent can load on demand. It is *not* how a worker gets its
operating rules. Workers are spawned by the kanban dispatcher and start with almost nothing: a
few lines of identity, four toolsets, and the task context already in front of them.

## Design

1. **Minimal instructions by default.** `SOUL.md` is one short paragraph. No `AGENTS.md`, no
   bundled skills, no memory blocks: `distribution_owned` in `distribution.yaml` ships only
   `SOUL.md`, `config.yaml` and the guidance plugin. `memory.*` is off in `config.yaml`.
2. **Minimal tools by default.** An explicit `platform_toolsets.cli` list is authoritative in
   `tools/toolsets.py` — no core/composite bundle is merged in. Only `file`, `kanban`, `skills`,
   `terminal` are enabled. `skills` stays so a skill can be loaded on demand; indexing an empty
   skills directory costs essentially nothing.
3. **Core owns setup; prompt text doesn't.** The dispatcher injects context at spawn time
   (`gateway/session_kanban.py::build_kanban_policy` → `hermes_cli.kanban_db.build_worker_context`;
   `_run_task_turns` builds the first message as `skills + context['context'] + frame['text']`) and
   pins the working directory (`cwd = task.workspace_path` → `TERMINAL_CWD` in
   `gateway/session_policy.py::build_policy` → `agent/runtime_cwd.py::resolve_agent_cwd`). No
   worker-facing text mentions any of it. `tests/test_distribution.py` guards the cwd ownership.
4. **Config gates replace prompt-text surgery.** There is no prompt-assembly override API, and
   several core prompt blocks had no config switch. Two checked-in patches add them:
   `patches/kanban-guidance-gate.patch` adds `agent.kanban_guidance` (default `True`);
   `patches/worker-prompt-trim.patch` adds `agent.hermes_agent_help_guidance` and
   `agent.wsl_environment_hint` (both default `True`), excludes `platform == "kanban"` from
   `STEER_CHANNEL_NOTE` alongside the existing cron/oneshot exclusions, and threads the WSL gate
   through `build_environment_hints()`. Gates are read in `_apply_agent_section`, so the
   dispatcher worker's frozen config snapshot controls them. `scripts/apply-core-gate.py`
   applies both patches idempotently (`--check` by default). Neither patch edits guidance text.
   `config.yaml` sets them to `false` and also turns off the existing
   `task_completion_guidance`, `parallel_tool_call_guidance` and `environment_probe` gates —
   those three are pure config, no core change.
5. **SOUL.md is the only worker-facing prose.** `plugins/worker-guidance` registers **no**
   `register_system_prompt_section`: a frozen `# Task worker` section duplicated SOUL.md's
   lifecycle rules and carried git-workflow instructions into every worker's prompt. The
   workflow document stays an on-demand skill in the default profile. The plugin registers only
   the `llm_request` middleware (item 6); distributions ship plugins because
   `distribution_owned` accepts arbitrary paths, discovery scans `<home>/plugins` (the profile
   dir), and `plugins.enabled` opts them in. Code owns every remaining decision, so there is no
   `hermes-plugin-sections` wrapper in the prompt at all.
6. **Fresh, dispatcher-style context on every call.** A directory listing frozen into the system
   prompt goes stale the moment the worker writes a file; the same is true of git state and child
   cards. The plugin registers `ctx.register_middleware("llm_request", _per_call_context)`; core
   calls `apply_llm_request_middleware` on every API call with a deep-copied provider payload
   (`agent/turn_api_request.py:169`), so `_per_call_context` rebuilds up to three bounded,
   data-only blocks and joins them into one trailing user message — the same shape as the
   dispatcher's per-task `context['context']` injection — leaving the cached system-prompt prefix
   untouched. Only the copy is rewritten, so nothing accumulates in stored history.
   - `# Workspace` — top-level names/types/sizes from `HERMES_KANBAN_WORKSPACE` (fallback
     `resolve_context_cwd()`), capped at 30 entries / 1200 chars, no contents, recursion or commands.
   - `# Git state` — only for `.git` workspaces: `git status --short --branch` and
     `git rev-parse --short HEAD` with a 3 s timeout, rendered as branch, HEAD and porcelain
     lines (`clean` when empty), capped at 30 entries / 1200 chars. Fail-open on any error.
   - `This task has child cards:` — only when `kb.child_ids` is non-empty: `- <id>: <title>`
     from a read-only `kb.child_ids` + `kb.get_task` lookup, then `kanban_show(task_id=...)`
     **conditionally** ("if a child's role could change your terminal action", with the
     review/QA/release handoff as the why). Code provides the data; the model decides whether
     to look. `build_worker_context` carries no child IDs, so this is the only way to know.

   Each block fails open independently; the joined block is capped at 4000 chars by dropping
   trailing blocks. The whole middleware is gated on `owned_kanban_task()`.

## Layout

```
distribution.yaml              profile distribution manifest
config.yaml                    minimal profile config (installed)
SOUL.md                        minimal worker instructions (installed)
plugins/worker-guidance/       per-call context plugin (installed)
patches/kanban-guidance-gate.patch  adds agent.kanban_guidance to Hermes core
patches/worker-prompt-trim.patch     adds docs/WSL gates + kanban steering exclusion
scripts/install.sh             install the profile + apply both core patches
scripts/apply-core-gate.py     idempotent patch application (--check / --apply)
tests/                         validates manifest, config, plugin and patch against live Hermes
README.md, AGENTS.md           development content (never installed into the profile)
```

## Install

```sh
./scripts/install.sh
```

Equivalent pieces:

```sh
hermes profile install /home/hermes/kanban-workers --yes --force   # -> profile "task-worker"
python3 scripts/apply-core-gate.py --apply                       # -> live Hermes source repo
python3 -m unittest discover -s tests                            # verify
```

`hermes profile update task-worker` re-pulls from this directory; dist-owned paths are
overwritten and user data preserved (config.yaml is preserved on update by default). The patch
target defaults to `/home/hermes/hermes-agent` (the source repo the `hermes` launcher runs) and
can be overridden with `--target` or `HERMES_AGENT_ROOT`.

## Verify

```sh
python3 -m unittest discover -s tests
python3 scripts/apply-core-gate.py --check
hermes -p task-worker prompt-size          # measure the real fixed prompt
hermes kanban create --title ... --assignee task-worker ...
```

The tests resolve the tool surface with Hermes' own `tools/toolsets.py`, run `plan_install` on
this directory, apply both core patches to scratch copies, and exercise the plugin's per-call
middleware with fake requests and mocked child IDs. They never write to the live install or the
board.

## Status

Verified end-to-end. The `task-worker` profile is installed; both core patches are applied to
`/home/hermes/hermes-agent` and to the install workspace the launcher actually imports. A
hello-world card (`t_9c7a3c46`) completed with a **1479-char** stored system prompt, down from
5723 before the trim: no Hermes docs/help pointer, no `# Task worker` plugin section, no
mid-turn steering note, no Windows host-filesystem paragraph, and no config-gated
`Finishing the job` / `Parallel tool calls` / Python-toolchain blocks. `hermes -p task-worker
prompt-size` reports 2610 chars (was 4828). The `llm_request` middleware is still registered;
the real-chain probes still show all three fresh blocks. The worker still spent its first turn on
`kanban_show` + `pwd && ls -la` — the former is invited by the `kanban_show` schema, and is the
next cut. Next: dispatch a card with child tasks to exercise the conditional `kanban_show`
guidance end-to-end.

## Troubleshooting a dispatch that never completes

Read `<profile>/logs/managed-worker.log` first — that is where the spawned worker's own stderr
(and tracebacks) land, redacted. `Session: local-...` followed by
`Kanban owner refused: Kanban execution unknown; retained by owner` in `hermes kanban log`
means the owner lost its worker *before* prompt assembly; it is a symptom, not the cause.
The durable fix for an `AuthError: Profile 'task-worker' has no model provider set` is the
`model:` block in `config.yaml`: provider selection is per profile, and `--force` installs
replace that file, so a `hermes config set` on the installed profile would not survive.
