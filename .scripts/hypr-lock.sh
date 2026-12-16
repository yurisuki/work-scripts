#!/usr/bin/env bash
set -euo pipefail

wallpaper_file="$HOME/.config/hypr/wallpaper"
if [[ -e "$wallpaper_file" ]]; then
    source_wallpaper=$(cat -- "$wallpaper_file")
else
    source_wallpaper="$HOME/.local/share/backgrounds/dark.jpg"
fi

# Hyprlock decodes and blurs the wallpaper for every monitor. The desktop
# wallpaper can be 24 MP, so keep a small lock-only copy in the runtime dir.
lock_wallpaper="${XDG_RUNTIME_DIR:-/tmp}/violet-lock-wallpaper.jpg"
if [[ ! -s "$lock_wallpaper" || "$source_wallpaper" -nt "$lock_wallpaper" ]]; then
    python3 - "$source_wallpaper" "$lock_wallpaper" <<'PY'
import sys
from PIL import Image

source, target = sys.argv[1:]
image = Image.open(source).convert('RGB')
image.thumbnail((1920, 1200), Image.LANCZOS)
image.save(target, quality=85, optimize=True)
PY
fi
export HYPRLOCK_WALLPAPER="$lock_wallpaper"

# Resolve every label to a literal value before Hyprlock starts, so nothing
# pops in later while the screen is locked.
lock_config=$(python3 "$HOME/.scripts/hypr-lock-config.py") || exit 1

# Record notifications arriving while locked; summarise them on unlock.
"$HOME/.scripts/lock-notification-summary.py" begin || true

set +e
hyprlock -c "$lock_config" "$@"
lock_status=$?
set -e

"$HOME/.scripts/lock-notification-summary.py" end || true
exit "$lock_status"
