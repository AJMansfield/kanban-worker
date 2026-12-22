#!/usr/bin/env python3
"""Add the `agent.kanban_guidance` opt-out gate to Hermes core.

An agent definition can then disable the default KANBAN_GUIDANCE block from its
own config and ship its guidance as a plugin system-prompt section. This script
applies the checked-in patch idempotently to the source tree the `hermes`
launcher runs — it is an API addition, not prompt-text surgery.

    python3 apply-core-gate.py --check    # default, no writes
    python3 apply-core-gate.py --apply
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches" / "kanban-guidance-gate.patch"
FILES = ("agent/agent_init.py", "hermes_cli/config_defaults.py")
NEW = 'if not bool(_agent_section.get("kanban_guidance", True)):'
DEFAULT_MARKER = '"kanban_guidance": True,'
ANCHOR_INIT = '    agent._execution_guidance = _agent_section.get("execution_guidance", "auto")'
ANCHOR_DEFAULTS = '        "parallel_tool_call_guidance": True,'


def resolve_target(explicit: str | None) -> Path:
    candidates = [
        explicit,
        os.environ.get("HERMES_AGENT_ROOT"),
        "/home/hermes/hermes-agent",
    ]
    for c in candidates:
        if c and (Path(c) / FILES[0]).is_file():
            return Path(c).resolve()
    # Fall back to whatever hermes_cli this interpreter imports (an installed workspace).
    try:
        import hermes_cli
        p = Path(hermes_cli.__file__).resolve().parent
        if (p / FILES[0]).is_file():
            return p
    except ImportError:
        pass
    raise SystemExit(f"Cannot locate {FILES[0]}; pass --target or set HERMES_AGENT_ROOT")


def git_apply(target: Path, patch: str, *, check: bool) -> subprocess.CompletedProcess:
    args = ["git", "apply"]
    if check:
        args.append("--check")
    return subprocess.run(args, input=patch, text=True, capture_output=True, cwd=target)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target", help="Hermes source tree root (default: auto-detect)")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="only verify the patch applies (default)")
    group.add_argument("--apply", action="store_true", help="apply the patch")
    args = ap.parse_args()

    target = resolve_target(args.target)
    patch = PATCH.read_text(encoding="utf-8")
    init = (target / FILES[0]).read_text(encoding="utf-8")
    defaults = (target / FILES[1]).read_text(encoding="utf-8")

    if NEW in init and DEFAULT_MARKER in defaults:
        print(f"already applied: {target / FILES[0]}")
        return 0
    if ANCHOR_INIT not in init or ANCHOR_DEFAULTS not in defaults:
        print(f"ERROR: core files no longer match the expected anchors; patch needs regeneration", file=sys.stderr)
        return 2

    probe = git_apply(target, patch, check=True)
    if probe.returncode != 0:
        print(f"ERROR: patch does not apply to {target}:\n{probe.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"core gate applies cleanly: {target / FILES[0]}")
    if not args.apply:
        return 0

    applied = git_apply(target, patch, check=False)
    if applied.returncode != 0:
        print(f"ERROR: git apply failed:\n{applied.stderr.strip()}", file=sys.stderr)
        return 1
    result_init = (target / FILES[0]).read_text(encoding="utf-8")
    result_defaults = (target / FILES[1]).read_text(encoding="utf-8")
    assert NEW in result_init and DEFAULT_MARKER in result_defaults, "post-apply verification failed"
    print(f"applied: {target / FILES[0]}, {target / FILES[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
