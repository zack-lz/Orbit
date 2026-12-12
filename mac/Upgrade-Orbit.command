#!/bin/bash
# Upgrade a paired Mac to this download. Keeps pairing and hooks, and restores the old version if the new one fails.
set -euo pipefail
cd "$(dirname "$0")"
py="$HOME/.claude-watch/venv/bin/python"
test -x "$py" || { echo "Orbit is not installed yet. Run: bash install.sh"; exit 1; }
"$py" -B orbit_update.py install .
echo "Done. Orbit now updates itself; to turn that off: python3 ~/.claude-watch/orbit_update.py off"
