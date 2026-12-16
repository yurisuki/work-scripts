#!/usr/bin/env bash
# Clock click in Waybar toggles the integrated calendar popup.
set -euo pipefail
exec python3 "$HOME/.scripts/bar-calendar.py"
