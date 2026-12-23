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
   several core prompt blocks had no config switch. Three checked-in patches add them:
   `patches/kanban-guidance-gate.patch` adds `agent.kanban_guidance` (default `True`);
   `patches/worker-prompt-trim.patch` adds `agent.hermes_agent_help_guidance` and
   `agent.wsl_environment_hint` (both default `True`), excludes `platform == "kanban"` from
   `STEER_CHANNEL_NOTE` alongside the existing cron/oneshot exclusions, and threads the WSL gate
   through `build_environment_hints()`; `patches/kanban-prefill.patch` adds the claim-time hook
   in item 6. Gates are read in `_apply_agent_section`, so the dispatcher worker's frozen config
   snapshot controls them. `scripts/apply-core-gate.py` applies all three patches idempotently
   (`--check` by default). No patch edits guidance text.
   `config.yaml` sets them to `false` and also turns off the existing
   `task_completion_guidance`, `parallel_tool_call_guidance` and `environment_probe` gates —
   those three are pure config, no core change.
5. **SOUL.md is the only worker-facing prose.** `plugins/worker-guidance` registers **no**
   `register_system_prompt_section`: a frozen `# Task worker` section duplicated SOUL.md's
   lifecycle rules and carried git-workflow instructions into every worker's prompt. The
   workflow document stays an on-demand skill in the default profile. Distributions ship plugins
   because `distribution_owned` accepts arbitrary paths, discovery scans `<home>/plugins` (the
   profile dir), and `plugins.enabled` opts them in. Code owns every remaining decision, so there
   is no `hermes-plugin-sections` wrapper in the prompt at all.
6. **The worker starts after its orientation calls — supplied at the start, not per call.**
   `agent.kanban_prefill_provider: worker-guidance` names the profile plugin, and
   `patches/kanban-prefill.patch` makes the dispatcher call its
   `prefill_messages(task_id, cwd)` **once at claim time**, write the rows to
   `<profile>/kanban-prefill/<task_id>.json`, and freeze that path into the session's
   `prefill_messages_file`. Core's `assemble_api_request` inserts those rows right after the
   system prompt on every request (`agent/turn_request_assembly.py`) — a stable, pre-seeded
   prefix, no `llm_request` middleware and no PS1-style per-call refresh.
   The rows are a wire-valid tool round: one assistant row (`content: ""`) with `tool_calls`,
   then one `tool` result per call id:
   - `kanban_show` → compact task state, children, and a pointer to the worker_context already
     in the task message;
   - `terminal("pwd && ls -la")` → an `ls -la`-shaped listing from `os.scandir`;
   - `terminal("git status --short --branch && git rev-parse --short HEAD")` **always** —
     for a real repo, two short `git` reads produce branch/HEAD/porcelain data; for a
     non-repo workspace, the as-if result is an honest
     `fatal: not a git repository ...` with exit code 128 (a filesystem stat, no git call).

   Results are **as-if'd efficiently**: `os.scandir`, a read-only board lookup and two short
   git reads (only for real repos), not tool handlers or a shell. The local machinery owns
   orientation, so it is free to supply the decision to make those calls (or equivalently,
   what they would have returned) by the cheapest means. Each result is capped at 4000 chars
   with a truncation marker and fails open to `(no result)`. Child IDs and titles live in the
   `kanban_show` result; inspection
   guidance appears there only when `kb.child_ids` is non-empty, and it stays conditional
   ("if a child's role could change your terminal action", with the review/QA/release handoff
   as the why). Prefill rows are API-call-time only: they never land in stored history.

## Layout

```
distribution.yaml              profile distribution manifest
config.yaml                    minimal profile config (installed)
SOUL.md                        minimal worker instructions (installed)
plugins/worker-guidance/       start-of-session prefill provider (installed)
patches/kanban-guidance-gate.patch  adds agent.kanban_guidance to Hermes core
patches/worker-prompt-trim.patch     adds docs/WSL gates + kanban steering exclusion
patches/kanban-prefill.patch          adds the claim-time prefill hook
scripts/install.sh             install the profile + apply all core patches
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
this directory, apply the core patches to scratch copies, exercise the prefill provider's
wire-valid round and bounds with patched board/result helpers, and call the patched core's
claim-time hook against a temporary profile home. They never write to the live install or the
board.

## Status

Verified end-to-end. The `task-worker` profile is installed; all three core patches are applied
to `/home/hermes/hermes-agent` and to the install workspace the launcher imports. The gateway
was restarted so the claim-time hook is live. A hello-world card (`t_9c7a3c46`) completed with a
**1479-char** stored system prompt, down from 5723 before the trim: no Hermes docs/help pointer,
no `# Task worker` plugin section, no mid-turn steering note, no Windows host-filesystem
paragraph, and no config-gated `Finishing the job` / `Parallel tool calls` / Python-toolchain
blocks. `hermes -p task-worker prompt-size` reports 2610 chars (was 4828).

With pre-seeded tool calls at the start, card `t_92c547bd` completed with **8 messages / 3 tool
calls**: first turn `write_file`, no `kanban_show`, no `pwd && ls -la`. The claim-time hook wrote
`kanban-prefill/t_92c547bd.json` (863 bytes): a wire-valid round with compact as-if results.
Ablation — setting `kanban_prefill_provider: ""` in the installed profile config and
dispatching `t_9375ed79` — brought the orientation calls straight back: `kanban_show` and
`pwd && ls -la` as the first two turns, **12 messages / 5 tool calls**. Absolute token counts
vary with the provider's cache state; message/call counts are the stable metric. No provider
rejections and zero managed-worker errors in either run.

The integrated git feature-branch workflow guidance is back in `SOUL.md` (905 bytes). With it,
a scratch card (`t_aeb6efd0`) opened with `pwd; git status 2>&1 | head -20; ls -la` — the
worker checked git on a non-repo workspace that had no `.git`, exactly the predictable
knowledge gap the guidance creates. Making the synthetic git call unconditional (with an
honest `fatal: not a git repository ...`, exit 128, result for non-repos) removed that turn:
`t_f1680f7c` opened with `write_file`, 8 messages / 3 tool calls, no git check. Both cards
were left on the board for inspection.

Next: dispatch a card with child tasks to exercise the conditional `kanban_show` guidance
end-to-end.

## Troubleshooting a dispatch that never completes

Read `<profile>/logs/managed-worker.log` first — that is where the spawned worker's own stderr
(and tracebacks) land, redacted. `Session: local-...` followed by
`Kanban owner refused: Kanban execution unknown; retained by owner` in `hermes kanban log`
means the owner lost its worker *before* prompt assembly; it is a symptom, not the cause.
The durable fix for an `AuthError: Profile 'task-worker' has no model provider set` is the
`model:` block in `config.yaml`: provider selection is per profile, and `--force` installs
replace that file, so a `hermes config set` on the installed profile would not survive.
