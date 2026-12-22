#!/usr/bin/env bash
# Install the minimal task-worker profile and make code own the initial kanban_show call.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

hermes profile install "$ROOT" --yes --force
python3 "$ROOT/scripts/apply-guidance-patch.py" --apply

printf '\nInstalled profile: task-worker\nVerify: python3 %s/tests/test_distribution.py\n' "$ROOT"
