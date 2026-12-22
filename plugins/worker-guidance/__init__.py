"""Conditional system-prompt guidance for the task-worker profile.

Code owns every decision here: which sessions get guidance, whether child
cards exist, and therefore whether `kanban_show` is ever mentioned at all.
"""
from __future__ import annotations

PROFILE = "task-worker"
SECTION_ID = "task-worker.guidance"

_BASE = (
    "# Task worker\n\n"
    "Git: short topic branches, one logical change, micro-commits. Test commits before "
    "implementation commits in history; prove each red on an isolated `git worktree` checkout "
    "of the red commit, failing for the intended reason. Prototypes may inform test selection, "
    "not the red. Corrections and contained refactors are fixups folded with "
    "`rebase -i --autosquash`; refactors that expand what the diff touches get standalone "
    "commits. LKML-style messages: imperative subject, blank line, why-body, honest trailers.\n\n"
    "Keep kanban comments as durable memory — short decisions, evidence "
    "(`command` → `result`), commit/series state, blockers at checkpoints. "
    "`kanban_heartbeat(note=...)` on long runs, at least hourly. `kanban_block(kind=..., "
    "reason=...)` only for genuine external blockers. Finish with `kanban_complete` "
    "(summary + metadata), or `kanban_request_review` when this card needs review first. "
    "Don't scope-creep: `kanban_create` a child for follow-up work. Flag collision hotspots "
    "with a `hotspot: <path>` comment."
)

_CHILDREN = (
    "\n\nThis task has child cards: inspect them with `kanban_show(task_id=...)` before "
    "choosing the terminal action. When a review/QA/release child depends on this task, "
    "`kanban_complete` releases it — never sticky-block for review-required or request "
    "same-card review as well."
)


def _child_ids(task_id: str) -> list[str]:
    """Read-only board lookup, pinned to HERMES_KANBAN_DB by core's connector."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect_closing() as conn:
        return kb.child_ids(conn, task_id)


def render(session_info) -> str:
    """Render once per session. Empty string means the section is omitted."""
    if str(session_info.get("profile_name") or "") != PROFILE:
        return ""
    # Core's single identity predicate: agent.session_id is a `local-...`
    # conversation id, not the task id, and delegate children must not inherit it.
    from agent.delegation_context import owned_kanban_task
    task_id = owned_kanban_task()
    if not task_id:
        return ""
    try:
        children = _child_ids(task_id)
    except Exception:
        children = []  # fail open: no child clause, no lookup instruction
    return _BASE + (_CHILDREN if children else "")


def register(ctx):
    ctx.register_system_prompt_section(SECTION_ID, render, position="after_memory")
