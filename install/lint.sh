#!/usr/bin/env bash
# Lint the repository: shell scripts, Python syntax, waybar JSON, rofi themes
# and patch whitespace.
set -uo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
cd -- "$repo" || exit 1

status=0

printf '== shellcheck ==\n'
if ! command -v shellcheck >/dev/null 2>&1; then
    printf 'shellcheck is not installed; skipping (pacman -S shellcheck).\n' >&2
    status=1
else
    mapfile -d '' scripts < <(
        find . -path ./.git -prune -o -type f -name '*.sh' -print0
        find .local/bin -maxdepth 1 -type f ! -name '*.py' -print0
    )
    shellcheck "${scripts[@]}" || status=1
fi

printf '== python syntax ==\n'
python3 -m compileall -q .scripts install || status=1

printf '== waybar config ==\n'
python3 - <<'PY' || status=1
import json
import sys

path = '.config/waybar/config.jsonc'
with open(path, encoding='utf-8') as handle:
    source = handle.read()

try:
    json.loads(source)
except json.JSONDecodeError:
    # Allow // comments later without breaking // inside strings.
    stripped = []
    index, length = 0, len(source)
    in_string = escaped = False
    while index < length:
        char = source[index]
        if in_string:
            stripped.append(char)
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            stripped.append(char)
        elif char == '/' and source[index + 1:index + 2] == '/':
            while index < length and source[index] != '\n':
                index += 1
            continue
        else:
            stripped.append(char)
        index += 1
    try:
        json.loads(''.join(stripped))
    except json.JSONDecodeError as exc:
        print(f'{path}: invalid JSON: {exc}', file=sys.stderr)
        sys.exit(1)
PY

printf '== rofi themes ==\n'
if ! command -v rofi >/dev/null 2>&1; then
    printf 'rofi not installed, skipped.\n'
else
    shopt -s nullglob
    themes=(.config/rofi/*.rasi)
    shopt -u nullglob
    for theme in "${themes[@]}"; do
        err=$(mktemp)
        if ! rofi -no-config -theme "$theme" -dump-theme >/dev/null 2>"$err" || [[ -s $err ]]; then
            printf '%s: failed to parse\n' "$theme" >&2
            cat -- "$err" >&2
            status=1
        fi
        rm -f -- "$err"
    done
fi

printf '== patch whitespace ==\n'
if git rev-parse --verify --quiet 'HEAD^' >/dev/null; then
    git diff --check 'HEAD^' HEAD || status=1
else
    git diff --check || status=1
fi

exit "$status"
