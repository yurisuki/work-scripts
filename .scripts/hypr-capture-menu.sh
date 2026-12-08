#!/usr/bin/env bash
# SUPER+SHIFT+S: stop a running recording, otherwise pick a capture action.
# Shift+Enter in the menu opens the screenshot editor (like rtemplate.py).
set -euo pipefail

# While recording, the same shortcut stops it instead of opening the menu.
if pgrep -x wf-recorder >/dev/null 2>&1; then
    exec "$HOME/.scripts/hypr-record.sh" stop
fi

# Dva sloupce: vlevo screenshoty, vpravo nahrávání. Vlastní téma s columns: 2.
rofi_capture() {
    rofi -no-config -theme "$HOME/.config/rofi/violet-night-capture.rasi" "$@"
}

# Header rows sit above each column. They are nonselectable (Enter does
# nothing) and marked active so the theme can hide the highlight when rofi's
# navigation lands on them; -selected-row starts on the first real action.
header() {
    printf '%b\n' "$1\0nonselectable\x1ftrue\x1factive\x1ftrue\x1fdisplay\x1f<span foreground=\"#cf5aff\" font_weight=\"bold\">$2</span>"
}

status=0
# Only the action icon is shown; the target word says the rest. rofi fills the
# grid column-major: the first four entries go down the left column
# (Capture header + screenshots), the next four down the right one
# (Video header + recordings).
# \0display keeps the short label while the line itself stays a unique value
# (screenshot-full, record-window, ...) that the cases below match on. printf
# must use %b: rofi needs real NUL/0x1f separators, not the literal text "\0".
choice=$(
    {
        header hdr-shot 'Capture'
        printf '%b\n' \
            'screenshot-full\0display\x1f󰹑  Full screen' \
            'screenshot-window\0display\x1f󰹑  Window' \
            'screenshot-area\0display\x1f󰹑  Area'
        header hdr-rec 'Video'
        printf '%b\n' \
            'record-full\0display\x1f󰕧  Full screen' \
            'record-window\0display\x1f󰕧  Window' \
            'record-area\0display\x1f󰕧  Area'
    } |
        rofi_capture -dmenu -i -format p -markup-rows \
        -selected-row 1 \
        -p 'Capture' \
        -kb-accept-alt '' \
        -kb-accept-custom '' \
        -kb-custom-3 'Shift+Return,Shift+KP_Enter' \
        -kb-custom-4 'Control+Return,Control+KP_Enter' \
        -mesg 'Enter  Select    ·    Shift+Enter  Edit / record with audio    ·    Ctrl+Enter  Save    ·    Esc  Close'
) || status=$?

# Let rofi's closing animation finish before the capture/selection begins.
sleep 1

# rofi returns 12 for kb-custom-3 (Shift+Enter): edit a screenshot, or start a
# recording with audio when the selected row is a recording.
if [[ $status -eq 12 ]]; then
    case "$choice" in
        record-*) exec "$HOME/.scripts/hypr-record.sh" "${choice#record-}" audio ;;
    esac
    case "$choice" in
        *-full)   target=full ;;
        *-window) target=window ;;
        *)        target=area ;;
    esac
    exec "$HOME/.scripts/hypr-screenshot.sh" edit "$target"
fi
# rofi returns 13 for kb-custom-4 (Ctrl+Enter): save a screenshot to a file.
if [[ $status -eq 13 ]]; then
    case "$choice" in
        screenshot-*) exec "$HOME/.scripts/hypr-screenshot.sh" save "${choice#screenshot-}" ;;
    esac
    exit 0
fi
[[ $status -eq 0 ]] || exit 0

case "$choice" in
    screenshot-full)   exec "$HOME/.scripts/hypr-screenshot.sh" copy full ;;
    screenshot-window) exec "$HOME/.scripts/hypr-screenshot.sh" copy window ;;
    screenshot-area)   exec "$HOME/.scripts/hypr-screenshot.sh" copy area ;;
    record-full)       exec "$HOME/.scripts/hypr-record.sh" full ;;
    record-window)     exec "$HOME/.scripts/hypr-record.sh" window ;;
    record-area)       exec "$HOME/.scripts/hypr-record.sh" area ;;
esac
