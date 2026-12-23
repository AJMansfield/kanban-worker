"""Profile-owned conversation turns pre-seeded at the start of a card.

This module is a provider, not a middleware: the dispatcher calls
``prefill_messages(task_id, cwd)`` once at claim time and freezes the rows into
the session's ``prefill_messages_file``. Core then inserts those turns right
after the system prompt on every API call (agent/turn_request_assembly.py), so
the local machinery starts in a context where its orientation calls already
happened. Results are as-if'd by the cheapest means that answers the question —
``os.scandir`` / board reads / one short git call (only for real repos) — with no tool subprocess or
per-call refresh.

Worker identity and lifecycle rules live in SOUL.md; there is no system-prompt
section and no request middleware here.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

_GIT_TIMEOUT_S = 3
_RESULT_CHAR_LIMIT = 4000
_ENTRY_LIMIT = 30
_SEED_SHOW = "call_seed_kanban_show"
_SEED_WORKSPACE = "call_seed_workspace"
_SEED_GIT = "call_seed_git"
_WORKSPACE_CMD = "pwd && ls -la"
_GIT_CMD = "git status --short --branch && git rev-parse --short HEAD"

_CHILD_NOTE = (
    "Inspect these with `kanban_show(task_id=...)` if a child's role could change your "
    "terminal action: review/QA/release children are released by `kanban_complete` — never "
    "sticky-block for review-required or request same-card review as well. Otherwise finishing "
    "your own card is enough."
)


def _bounded(text) -> str:
    text = str(text).strip()
    if len(text) > _RESULT_CHAR_LIMIT:
        return text[:_RESULT_CHAR_LIMIT] + "\n… (truncated)"
    return text or "(no result)"


def _children(task_id: str) -> list[dict]:
    """Read-only board lookup, pinned to HERMES_KANBAN_DB by core's connector."""
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect_closing() as conn:
        out = []
        for cid in kb.child_ids(conn, task_id):
            task = kb.get_task(conn, cid)
            title = (task.title if task is not None else "") or "(untitled)"
            out.append({"id": cid, "title": title})
        return out


def _show_result(task_id: str, cwd: str) -> str:
    """As-if `kanban_show` result: compact task state, children and guidance.

    The first user message already carries the full worker_context, so this is
    the efficient projection of what the call would have returned, not a
    duplicate of that context.
    """
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc
    with kbc.connect_closing() as conn:
        task = kb.get_task(conn, task_id)
    if task is None:
        return json.dumps({"task": {"id": task_id}, "note": "no board row"})
    state = {"id": task.id, "title": task.title, "status": task.status,
             "assignee": task.assignee, "workspace_kind": task.workspace_kind,
             "workspace_path": cwd or task.workspace_path}
    out = {"task": state, "children": _children(task_id),
           "worker_context": "in the task message above"}
    if out["children"]:
        out["child_guidance"] = _CHILD_NOTE
    return json.dumps(out)


def _workspace_result(cwd: str) -> str:
    """As-if `terminal("pwd && ls -la")` result, from os.scandir (no subprocess)."""
    if not cwd:
        return json.dumps({"output": "", "exit_code": 1, "error": "no workspace"})
    try:
        with os.scandir(cwd) as it:
            entries = []
            for e in it:
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                    size = None if is_dir else e.stat(follow_symlinks=False).st_size
                except OSError:
                    is_dir, size = False, None
                entries.append((e.name, is_dir, size))
    except OSError as exc:
        return json.dumps({"output": "", "exit_code": 1, "error": str(exc)})
    entries.sort(key=lambda e: e[0])
    lines = [cwd, "total " + str(len(entries))]
    for name, is_dir, size in entries[:_ENTRY_LIMIT]:
        lines.append(f"- `{name}` ({'dir' if is_dir else 'file'}"
                     + (f", {size} B" if size is not None else "") + ")")
    if len(entries) > _ENTRY_LIMIT:
        lines.append(f"- … {len(entries) - _ENTRY_LIMIT} more")
    return json.dumps({"output": "\n".join(lines), "exit_code": 0, "error": None})


def _git_result(cwd: str) -> str:
    """As-if terminal git-state result; an honest non-repo result when there is none.

    The check is a filesystem stat, not a git call: on a scratch workspace there
    is nothing to ask git, and the synthetic call's result is simply what git
    would have said. Only a real `.git` workspace pays for the two short reads.
    """
    non_repo = json.dumps({"output": "fatal: not a git repository (or any of the parent mounts): .git",
                           "exit_code": 128, "error": None})
    if not cwd or not (Path(cwd) / ".git").exists():
        return non_repo
    try:
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--short", "--branch", "--porcelain=v1"],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S)
        head = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=_GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return ""
    if status.returncode or head.returncode:
        return non_repo
    branch = ""
    if status.stdout.startswith("## "):
        branch = "branch: " + status.stdout.splitlines()[0][3:].split("...")[0].split(" [")[0]
    lines = [branch, "HEAD: " + head.stdout.strip().splitlines()[0] if head.stdout.strip() else ""]
    changes = [l for l in status.stdout.splitlines()[1:] if l.strip()]
    lines += [f"- `{l[:80]}`" for l in changes[:_ENTRY_LIMIT]] or ["clean"]
    return json.dumps({"output": "\n".join(l for l in lines if l),
                       "exit_code": 0, "error": None})


def prefill_messages(task_id: str, cwd: str) -> list[dict]:
    """Conversation rows the dispatcher freezes into prefill_messages_file.

    One assistant row with the orientation `tool_calls` and one result row per
    call id — a well-formed round, so core's insert-and-sanitize path accepts it.
    Every result is computed once, here, by the cheapest means available.
    """
    cwd = (cwd or "").strip()
    calls = [{"id": _SEED_SHOW, "type": "function",
              "function": {"name": "kanban_show", "arguments": "{}"}},
             {"id": _SEED_WORKSPACE, "type": "function",
              "function": {"name": "terminal",
                           "arguments": json.dumps({"command": _WORKSPACE_CMD})}}]
    results = [(_SEED_SHOW, lambda: _show_result(task_id, cwd)),
               (_SEED_WORKSPACE, lambda: _workspace_result(cwd))]
    calls.append({"id": _SEED_GIT, "type": "function",
                  "function": {"name": "terminal",
                               "arguments": json.dumps({"command": _GIT_CMD})}})
    results.append((_SEED_GIT, lambda: _git_result(cwd)))
    rows = [{"role": "assistant", "content": "", "tool_calls": calls}]
    for call_id, call in results:
        try:
            text = call()
        except Exception:
            text = ""
        rows.append({"role": "tool", "tool_call_id": call_id,
                     "content": _bounded(text) if text else "(no result)"})
    return rows


def register(ctx):
    """No registrations: the dispatcher imports this module as a provider."""
    return None
