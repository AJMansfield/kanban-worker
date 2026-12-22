#!/usr/bin/env python3
"""Add the profile-owned prompt gates to Hermes core.

Three API additions, applied idempotently to the source tree the `hermes`
launcher runs — config gates and a dispatcher-side start-of-session hook, not
prompt-text surgery:

* ``agent.kanban_guidance``: opt out of core's KANBAN_GUIDANCE block.
* ``agent.hermes_agent_help_guidance`` / ``agent.wsl_environment_hint``: opt out
  of the docs pointer and the WSL host-filesystem paragraph; kanban workers also
  lose STEER_CHANNEL_NOTE (no live steer channel on an unattended run).
* ``agent.kanban_prefill_provider``: the dispatcher generates the profile's
  pre-seeded conversation turns at claim time and freezes them into
  ``prefill_messages_file``, so core supplies them at the start of every request.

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
PRIMARY = "agent/agent_init.py"

SPECS = (
    {
        "name": "kanban-guidance-gate",
        "patch": ROOT / "patches" / "kanban-guidance-gate.patch",
        "markers": {
            "agent/agent_init.py": 'if not bool(_agent_section.get("kanban_guidance", True)):',
            "hermes_cli/config_defaults.py": '"kanban_guidance": True,',
        },
        "anchors": {
            "agent/agent_init.py":
                '    agent._execution_guidance = _agent_section.get("execution_guidance", "auto")',
            "hermes_cli/config_defaults.py": '        "parallel_tool_call_guidance": True,',
        },
    },
    {
        "name": "worker-prompt-trim",
        "patch": ROOT / "patches" / "worker-prompt-trim.patch",
        "markers": {
            "agent/agent_init.py": '"hermes_agent_help_guidance",',
            "agent/system_prompt.py":
                'if getattr(agent, "platform", None) not in ("cron", "kanban")',
            "agent/prompt_builder.py": 'def build_environment_hints(*, wsl_hint: bool = True)',
            "hermes_cli/config_defaults.py": '"wsl_environment_hint": True,',
        },
        "anchors": {
            "agent/agent_init.py":
                '"stall_guards", "task_completion_guidance", "parallel_tool_call_guidance",',
            "agent/system_prompt.py":
                '    if "skill_view" in (agent.valid_tool_names or set())',
            "agent/prompt_builder.py":
                '    hints += [WSL_ENVIRONMENT_HINT] if is_wsl() else []',
            "hermes_cli/config_defaults.py": '        "kanban_guidance": True,',
        },
    },
    {
        "name": "kanban-prefill",
        "patch": ROOT / "patches" / "kanban-prefill.patch",
        "markers": {
            "gateway/session_kanban.py": "def _kanban_prefill(task, cwd):",
        },
        "anchors": {
            "gateway/session_kanban.py": "    policy = kanban_launch_policy(task, cwd, config, private)",
        },
    },
)


def resolve_target(explicit: str | None) -> Path:
    candidates = [
        explicit,
        os.environ.get("HERMES_AGENT_ROOT"),
        "/home/hermes/hermes-agent",
    ]
    for c in candidates:
        if c and (Path(c) / PRIMARY).is_file():
            return Path(c).resolve()
    # Fall back to whatever hermes_cli this interpreter imports (an installed workspace).
    try:
        import hermes_cli
        p = Path(hermes_cli.__file__).resolve().parent
        if (p / PRIMARY).is_file():
            return p
    except ImportError:
        pass
    raise SystemExit(f"Cannot locate {PRIMARY}; pass --target or set HERMES_AGENT_ROOT")


def git_apply(target: Path, patch: str, *, check: bool) -> subprocess.CompletedProcess:
    args = ["git", "apply"]
    if check:
        args.append("--check")
    return subprocess.run(args, input=patch, text=True, capture_output=True, cwd=target)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target", help="Hermes source tree root (default: auto-detect)")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="only verify the patches apply (default)")
    group.add_argument("--apply", action="store_true", help="apply the patches")
    args = ap.parse_args()

    target = resolve_target(args.target)
    for spec in SPECS:
        texts = {f: (target / f).read_text(encoding="utf-8") for f in spec["markers"]}
        if all(marker in texts[f] for f, marker in spec["markers"].items()):
            print(f"already applied: {spec['name']} -> {target}")
            continue
        if any(anchor not in texts[f] for f, anchor in spec["anchors"].items()):
            print(f"ERROR: {spec['name']} no longer matches expected anchors; "
                  "patch needs regeneration", file=sys.stderr)
            return 2
        patch = spec["patch"].read_text(encoding="utf-8")
        probe = git_apply(target, patch, check=True)
        if probe.returncode != 0:
            print(f"ERROR: {spec['name']} does not apply to {target}:\n"
                  f"{probe.stderr.strip()}", file=sys.stderr)
            return 1
        print(f"{spec['name']} applies cleanly: {target}")
        if not args.apply:
            continue
        applied = git_apply(target, patch, check=False)
        if applied.returncode != 0:
            print(f"ERROR: git apply failed for {spec['name']}:\n"
                  f"{applied.stderr.strip()}", file=sys.stderr)
            return 1
        result = {f: (target / f).read_text(encoding="utf-8") for f in spec["markers"]}
        assert all(marker in result[f] for f, marker in spec["markers"].items()), \
            f"post-apply verification failed for {spec['name']}"
        print(f"applied: {spec['name']} -> {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
