"""Code-owned per-call context for task workers: a seeded, real tool round.

Worker identity and lifecycle rules live in SOUL.md; there is deliberately no
system-prompt section here. Code owns every decision: which sessions get context,
whether a workspace is a git worktree, whether child cards exist, and therefore
which facts (and which tool name) ever reach the model.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

_TERMINAL_TIMEOUT_S = 10
_SEED_CHAR_LIMIT = 12000
_SEED_SHOW = "call_seed_kanban_show"
_SEED_WORKSPACE = "call_seed_workspace"
_SEED_GIT = "call_seed_git"
_WORKSPACE_CMD = "pwd && ls -la"
_GIT_CMD = "git status --short --branch && git rev-parse --short HEAD"

_CHILD_NOTE_TAIL = (
    "\n\nInspect these with `kanban_show(task_id=...)` if a child's role could change your "
    "terminal action: review/QA/release children are released by `kanban_complete` — never "
    "sticky-block for review-required or request same-card review as well. Otherwise finishing "
    "your own card is enough."
)


def _show_result(task_id: str) -> str:
    """The exact `kanban_show` result: core's own read-only board handler."""
    from tools.kanban_tools import _handle_show
    return _handle_show({"task_id": task_id})


def _terminal_result(command: str, cwd: str) -> str:
    """The exact `terminal` result: core's own terminal tool ran the command."""
    from tools.terminal_tool import terminal_tool
    return terminal_tool(command, force=True, timeout=_TERMINAL_TIMEOUT_S,
                         workdir=cwd or None)


def _bounded_result(call) -> str:
    """Run a real handler, fail open, and cap only the injected copy."""
    try:
        text = str(call()).strip()
    except Exception:
        return "(no result)"
    if len(text) > _SEED_CHAR_LIMIT:
        return text[:_SEED_CHAR_LIMIT] + "\n… (truncated)"
    return text or "(no result)"


def _seed_round(task_id: str, cwd: str) -> list[dict]:
    """A wire-valid tool-call round whose results are genuine tool outputs.

    Code makes the orientation calls on the worker's behalf before the first
    model turn, so the agent starts *after* them rather than being told about
    them in a user-message data block. The assistant row claims no reasoning:
    content is empty and the calls are read-only.
    """
    calls = [{"id": _SEED_SHOW, "type": "function",
              "function": {"name": "kanban_show", "arguments": "{}"}},
             {"id": _SEED_WORKSPACE, "type": "function",
              "function": {"name": "terminal",
                           "arguments": json.dumps({"command": _WORKSPACE_CMD})}}]
    results = [(_SEED_SHOW, lambda: _show_result(task_id)),
               (_SEED_WORKSPACE, lambda: _terminal_result(_WORKSPACE_CMD, cwd))]
    if cwd and (Path(cwd) / ".git").exists():
        calls.append({"id": _SEED_GIT, "type": "function",
                      "function": {"name": "terminal",
                                   "arguments": json.dumps({"command": _GIT_CMD})}})
        results.append((_SEED_GIT, lambda: _terminal_result(_GIT_CMD, cwd)))
    out = [{"role": "assistant", "content": "", "tool_calls": calls}]
    for call_id, call in results:
        out.append({"role": "tool", "tool_call_id": call_id,
                    "content": _bounded_result(call)})
    return out


def _children(task_id: str) -> list[tuple[str, str]]:
    """Read-only board lookup, pinned to HERMES_KANBAN_DB by core's connector."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect_closing() as conn:
        children = []
        for cid in kb.child_ids(conn, task_id):
            task = kb.get_task(conn, cid)
            title = (task.title if task is not None else "") or "(untitled)"
            children.append((cid, title))
        return children


def _children_clause(children: list[tuple[str, str]]) -> str:
    lines = "\n".join(f"- {cid}: {title}" for cid, title in children)
    return "\n\nThis task has child cards:\n" + lines + _CHILD_NOTE_TAIL


def _child_block(task_id: str) -> str:
    try:
        children = _children(task_id)
    except Exception:
        return ""  # fail open: no child clause, no lookup instruction
    return _children_clause(children) if children else ""


def _per_call_context(**kw):
    """llm_request middleware: start every API call after the seeded tool round.

    Core calls apply_llm_request_middleware on every API call with a deep-copied
    provider payload (agent/turn_api_request.py:169), so the round is rebuilt
    from real handlers each call and inserted at a *fixed* position — right
    after the first user message — keeping that prefix byte-stable. Only the
    copy is rewritten: the seeded turns never land in stored history, so the
    model's real turns follow them coherently and nothing accumulates.
    """
    from agent.delegation_context import owned_kanban_task
    task_id = owned_kanban_task()
    if not task_id:
        return None
    request = kw.get("request")
    if not isinstance(request, dict):
        return None
    messages = request.get("messages")
    if not isinstance(messages, list) or not messages:
        return None
    cwd = (os.environ.get("HERMES_KANBAN_WORKSPACE") or "").strip()
    if not cwd:
        try:
            from agent.runtime_cwd import resolve_context_cwd
            cwd = str(resolve_context_cwd() or "")
        except Exception:
            cwd = ""
    seed = _seed_round(task_id, cwd)
    idx = next((i for i, m in enumerate(messages)
                if isinstance(m, dict) and m.get("role") == "user"), 0)
    out = messages[:idx + 1] + seed + messages[idx + 1:]
    clause = _child_block(task_id).strip()
    if clause:
        last = out[-1]
        if isinstance(last, dict) and last.get("role") == "user" and isinstance(last.get("content"), str):
            updated = dict(last)
            updated["content"] = updated["content"] + clause
            out = out[:-1] + [updated]
        else:
            out = out + [{"role": "user", "content": clause}]
    return {"request": {**request, "messages": out}, "source": "worker-guidance.context"}


def register(ctx):
    # No system-prompt section: SOUL.md already owns the worker's rules, and a
    # second copy in the frozen prefix is pure redundancy.
    ctx.register_middleware("llm_request", _per_call_context)
