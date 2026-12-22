#!/usr/bin/env bash
# Install the minimal task-worker profile and add the core config gate.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

hermes profile install "$ROOT" --yes --force
python3 "$ROOT/scripts/apply-core-gate.py" --apply

printf '\nInstalled profile: task-worker\nVerify: python3 -m unittest discover -s %s/tests\n' "$ROOT"
