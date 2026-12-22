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
4. **A config gate replaces prompt-text surgery.** There is no prompt-assembly override API, and
   `KANBAN_GUIDANCE` has no config switch. `patches/kanban-guidance-gate.patch` adds one:
   `agent.kanban_guidance` (default `True`), read in `_apply_agent_section` so the
   dispatcher worker's frozen config snapshot controls it too. The profile sets it to `false` in
   `config.yaml`. `scripts/apply-core-gate.py` applies the patch idempotently (`--check` by
   default). Nothing in the patch edits guidance text.
5. **Profile-owned conditional guidance.** `plugins/worker-guidance` registers one cache-safe
   system-prompt section via `ctx.register_system_prompt_section(...)`. Its callable receives the
   session-info mapping, runs once per session, and returning `""` omits the section entirely
   (`hermes_cli/plugins_dispatch.py::_render_prompt_section_text`). Code therefore decides:
   - non-worker sessions → no guidance;
   - no child cards → integrated git+kanban rules, with **no** `kanban_show` mention at all;
   - child cards present → additionally lists each child as `- <id>: <title>` (read-only
     `kb.child_ids` + `kb.get_task`) and offers `kanban_show(task_id=...)` **conditionally** —
     "if a child's role could change your terminal action", with the review/QA/release handoff
     as the why. Code provides the data; the model decides whether to look. `build_worker_context`
     has no child IDs, so this is the only way to know.

   Plugin sections are bounded (`max_chars` 4000), sorted by ID, frozen for the session, and
   placed at `after_memory` in the volatile tier (`agent/system_prompt.py`). They cannot replace
   core content — hence the config gate above. Distributions ship plugins because
   `distribution_owned` accepts arbitrary paths, discovery scans `<home>/plugins` (the profile
   dir), and `plugins.enabled` opts them in.
6. **Fresh workspace data, dispatcher-style.** A directory listing frozen into the system prompt
   goes stale the moment the worker writes a file. The same plugin registers
   `ctx.register_middleware("llm_request", ...)`; core calls `apply_llm_request_middleware`
   on every API call with a deep-copied provider payload
   (`agent/turn_api_request.py:169`), so the listing is rebuilt each call from
   `HERMES_KANBAN_WORKSPACE` (fallback `resolve_context_cwd()`). It is appended to the request
   tail as a trailing user message — the same shape as the dispatcher's per-task `context['context']`
   injection — leaving the cached system-prompt prefix untouched. Only the copy is rewritten, so
   nothing accumulates in the stored conversation. Bounded: top-level names/types/sizes only,
   30 entries, 1200 chars, no commands. Gated on `owned_kanban_task()`.

## Layout

```
distribution.yaml              profile distribution manifest
config.yaml                    minimal profile config (installed)
SOUL.md                        minimal worker instructions (installed)
plugins/worker-guidance/       conditional guidance plugin (installed)
patches/kanban-guidance-gate.patch  adds agent.kanban_guidance to Hermes core
scripts/install.sh             install the profile + apply the core gate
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
this directory, apply the core gate to scratch copies of `agent/agent_init.py` and
`hermes_cli/config_defaults.py`, and exercise the plugin's callable with fake session-info and
mocked child IDs. They never write to the live install or the board.

## Status

Verified end-to-end. The `task-worker` profile is installed; the core gate patch is
applied both to `/home/hermes/hermes-agent` and to the install workspace the `hermes` launcher
actually imports, so `agent.kanban_guidance: false` takes effect for dispatched workers.
A hello-world card (`t_b10fc0e3`) completed with the profile-owned `# Task worker` section in
its stored system prompt and no `# Kanban task execution protocol` block; its final assistant
message also reflects the per-call workspace context, so the plugin and its `llm_request`
middleware both ran in a real worker. Next: dispatch a card with child tasks to exercise the
conditional `kanban_show` guidance end-to-end, and trim the config-gated guidance blocks
identified in the transcript review.

## Troubleshooting a dispatch that never completes

Read `<profile>/logs/managed-worker.log` first — that is where the spawned worker's own stderr
(and tracebacks) land, redacted. `Session: local-...` followed by
`Kanban owner refused: Kanban execution unknown; retained by owner` in `hermes kanban log`
means the owner lost its worker *before* prompt assembly; it is a symptom, not the cause.
The durable fix for an `AuthError: Profile 'task-worker' has no model provider set` is the
`model:` block in `config.yaml`: provider selection is per profile, and `--force` installs
replace that file, so a `hermes config set` on the installed profile would not survive.
