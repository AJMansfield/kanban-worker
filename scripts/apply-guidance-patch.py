#!/usr/bin/env python3
"""Delete the orientation step from kanban worker guidance.

Hermes' dispatcher already injects build_worker_context() into a worker's
first message. KANBAN_GUIDANCE still opens its lifecycle with an Orient step
that names the lookup, which is what makes a worker reach for the tool. The
checked-in patch removes that step entirely; this applies it idempotently to
the Hermes source tree the `hermes` launcher runs.

    python3 apply-guidance-patch.py --check    # default, no writes
    python3 apply-guidance-patch.py --apply
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches" / "kanban-guidance.patch"
REL = Path("agent/prompt_builder.py")
OLD = 'Call `kanban_show()` first (no args — it defaults to your task).'
NEW = '"1. **Work inside the workspace.**'


def resolve_target(explicit: str | None) -> Path:
    candidates = [
        explicit,
        os.environ.get("HERMES_AGENT_ROOT"),
        "/home/hermes/hermes-agent",
    ]
    for c in candidates:
        if c and (Path(c) / REL).is_file():
            return Path(c).resolve()
    # Fall back to whatever hermes_cli this interpreter imports (an installed workspace).
    try:
        import hermes_cli
        p = Path(hermes_cli.__file__).resolve().parent
        if (p / REL).is_file():
            return p
    except ImportError:
        pass
    raise SystemExit("Cannot locate agent/prompt_builder.py; pass --target or set HERMES_AGENT_ROOT")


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
    content = (target / REL).read_text(encoding="utf-8")

    if NEW in content and OLD not in content:
        print(f"already applied: {target / REL}")
        return 0
    if OLD not in content:
        print(f"ERROR: {target / REL} no longer contains the expected guidance; patch needs regeneration", file=sys.stderr)
        return 2

    probe = git_apply(target, patch, check=True)
    if probe.returncode != 0:
        print(f"ERROR: patch does not apply to {target}:\n{probe.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"patch applies cleanly: {target / REL}")
    if not args.apply:
        return 0

    applied = git_apply(target, patch, check=False)
    if applied.returncode != 0:
        print(f"ERROR: git apply failed:\n{applied.stderr.strip()}", file=sys.stderr)
        return 1
    result = (target / REL).read_text(encoding="utf-8")
    assert NEW in result and OLD not in result, "post-apply verification failed"
    print(f"applied: {target / REL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
