"""Session-stable rules plus fresh, code-owned per-call context for task workers.

Code owns every decision here: which sessions get guidance, whether a workspace
is a git worktree, whether child cards exist, and therefore which facts (and
which tool name) ever reach the model.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

PROFILE = "task-worker"
SECTION_ID = "task-worker.guidance"
_WORKSPACE_ENTRY_LIMIT = 30
_WORKSPACE_CHAR_LIMIT = 1200
_WORKSPACE_NAME_LIMIT = 80
_GIT_ENTRY_LIMIT = 30
_GIT_CHAR_LIMIT = 1200
_GIT_TIMEOUT_S = 3
_CONTEXT_CHAR_LIMIT = 4000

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

_CHILD_NOTE_TAIL = (
    "\n\nInspect these with `kanban_show(task_id=...)` if a child's role could change your "
    "terminal action: review/QA/release children are released by `kanban_complete` — never "
    "sticky-block for review-required or request same-card review as well. Otherwise finishing "
    "your own card is enough."
)


def _workspace_snapshot(cwd: str) -> str:
    """Bounded top-level workspace listing, assembled at request time.

    Names and sizes only — no contents, no recursion, no commands. Cheap
    enough to recompute on every API call so the data never goes stale.
    """
    cwd = (cwd or "").strip()
    if not cwd:
        return ""
    head = "\n\n# Workspace\n`" + cwd + "`\n"
    try:
        with os.scandir(cwd) as it:
            entries = []
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = None if is_dir else entry.stat(follow_symlinks=False).st_size
                except OSError:
                    is_dir, size = False, None
                name = entry.name[:_WORKSPACE_NAME_LIMIT]
                if len(entry.name) > _WORKSPACE_NAME_LIMIT:
                    name += "…"
                entries.append((name, is_dir, size))
    except OSError:
        return head + "not listable"
    entries.sort(key=lambda e: e[0])
    if not entries:
        return head + "empty"
    lines, used = [], len(head)
    for name, is_dir, size in entries[:_WORKSPACE_ENTRY_LIMIT]:
        detail = f", {size} B" if size is not None else ""
        line = f"- `{name}` ({'dir' if is_dir else 'file'}{detail})"
        if used + len(line) + 1 > _WORKSPACE_CHAR_LIMIT:
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        lines = [f"- … {len(entries)} entries, listing truncated"]
    elif len(entries) > len(lines):
        lines.append(f"- … {len(entries) - len(lines)} more")
    return head + "\n".join(lines)


def _git_state(cwd: str) -> str:
    """Bounded git facts for `.git` workspaces, rebuilt at request time.

    Two short git reads (status with branch, abbreviated HEAD), each with a
    timeout and fail-open on any error. The block is data only: branch, HEAD
    and porcelain status lines, never a command to run.
    """
    cwd = (cwd or "").strip()
    if not cwd or not (Path(cwd) / ".git").exists():
        return ""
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
        return ""
    branch, changes = "", []
    for line in status.stdout.splitlines():
        if line.startswith("## "):
            branch = line[3:].split("...")[0].split(" [")[0].strip()
        elif line.strip():
            changes.append(line)
    short = head.stdout.strip().splitlines()
    out = ["\n\n# Git state", "`" + cwd + "`"]
    if branch:
        out.append("branch: " + branch)
    if short:
        out.append("HEAD: " + short[0])
    if not changes:
        out.append("clean")
    else:
        used, kept = sum(len(x) + 1 for x in out), []
        for line in changes[:_GIT_ENTRY_LIMIT]:
            entry = "- `" + line[:_WORKSPACE_NAME_LIMIT] + "`"
            if used + len(entry) + 1 > _GIT_CHAR_LIMIT:
                break
            kept.append(entry)
            used += len(entry) + 1
        if not kept:
            kept = [f"- … {len(changes)} changes, listing truncated"]
        elif len(changes) > len(kept):
            kept.append(f"- … {len(changes) - len(kept)} more")
        out.extend(kept)
    return "\n".join(out)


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


def render(session_info) -> str:
    """Render once per session: stable rules only. Empty means omit the section."""
    if str(session_info.get("profile_name") or "") != PROFILE:
        return ""
    # Core's single identity predicate: agent.session_id is a `local-...`
    # conversation id, not the task id, and delegate children must not inherit it.
    from agent.delegation_context import owned_kanban_task
    if not owned_kanban_task():
        return ""
    return _BASE


def _child_block(task_id: str) -> str:
    try:
        children = _children(task_id)
    except Exception:
        return ""  # fail open: no child clause, no lookup instruction
    return _children_clause(children) if children else ""


def _per_call_context(**kw):
    """llm_request middleware: dispatcher-style fresh facts on every API call.

    Core calls apply_llm_request_middleware on every API call with a deep-copied
    provider payload (agent/turn_api_request.py:169). Rebuilding the bounded
    blocks here keeps workspace, git and child data current after the worker
    edits files or creates cards; appending to the request tail keeps the cached
    system-prompt prefix untouched. Only the copy is rewritten, so nothing
    accumulates in the stored conversation.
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
    parts = []
    for fn in (lambda: _workspace_snapshot(cwd), lambda: _git_state(cwd),
               lambda: _child_block(task_id)):
        try:
            text = fn().strip()
        except Exception:
            text = ""
        if text:
            parts.append(text)
    while len(parts) > 1 and len("\n\n".join(parts)) > _CONTEXT_CHAR_LIMIT:
        parts.pop()
    block = "\n\n".join(parts)
    if not block:
        return None
    last = messages[-1]
    if isinstance(last, dict) and last.get("role") == "user" and isinstance(last.get("content"), str):
        updated = dict(last)
        updated["content"] = updated["content"] + "\n\n" + block
        out = messages[:-1] + [updated]
    else:
        out = messages + [{"role": "user", "content": block}]
    return {"request": {**request, "messages": out}, "source": "worker-guidance.context"}


def register(ctx):
    ctx.register_system_prompt_section(SECTION_ID, render, position="after_memory")
    ctx.register_middleware("llm_request", _per_call_context)
