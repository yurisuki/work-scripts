#!/usr/bin/env bash
# Screen recording with wf-recorder. Modes: full | window | area | stop.
set -euo pipefail

mode=${1:-full}
[[ $mode == full || $mode == window || $mode == area || $mode == stop ]] || exit 2
# Optional second argument "audio" records the default output as well.
audio=${2:-}

recorder=$(command -v wf-recorder || true)
if [[ -z $recorder && -x $HOME/.local/bin/wf-recorder ]]; then
    recorder="$HOME/.local/bin/wf-recorder"
fi
icon_dir="$HOME/.local/share/device-notifications/icons"
icon="$icon_dir/recording.svg"
icon_done="$icon_dir/recording-done.svg"

# Desktop notification whose click opens a folder in superfile.
notify_folder() {
    local icon=$1 app=$2 title=$3 message=$4 folder=$5 action
    [[ -n $folder ]] || return 0
    mkdir -p -- "$folder" 2>/dev/null || true
    (
        action=$(notify-send --app-name "$app" --icon "$icon" \
            --action 'default=Open folder' "$title" "$message" 2>/dev/null) || exit 0
        [[ $action == default ]] || exit 0
        exec kitty --title superfile -e spf "$folder"
    ) 9>&- >/dev/null 2>&1 &
}

if [[ $mode == stop ]]; then
    if pkill -INT -x wf-recorder 2>/dev/null; then
        notify-send --app-name 'Recording' --icon="$icon" 'Stopping recording' 'The video is being finalized and saved to Videos.' || true
    else
        notify-send --app-name 'Recording' --icon="$icon" 'No recording is running' || true
    fi
    exit 0
fi

# One recording at a time: take a per-user lock and keep fd 9 open for the whole
# lifetime of this process (wf-recorder runs as its child), so a second start
# exits quietly. `stop` returns before this point and is never blocked.
runtime=${XDG_RUNTIME_DIR:-/tmp}
exec 9>"$runtime/violet-recording-$UID.lock"
flock -n 9 || exit 0

if pgrep -x wf-recorder >/dev/null 2>&1; then
    notify-send --app-name 'Recording' --icon="$icon" 'A recording is already running' 'Stop it with Super+Shift+S.' || true
    exit 1
fi

if [[ ! -x $recorder ]]; then
    notify-send --app-name 'Recording' --icon="$icon" 'wf-recorder is missing' || true
    exit 1
fi

geometry=
output=
case $mode in
    full)
        # A geometry spanning several outputs is rejected by wf-recorder, so
        # full screen records the monitor under the pointer (fallback: the
        # focused one).
        cursor=$(hyprctl cursorpos 2>/dev/null || true)
        read -r cx cy <<< "${cursor//,/ }" || true
        if [[ ${cx:-} =~ ^-?[0-9]+$ && ${cy:-} =~ ^-?[0-9]+$ ]]; then
            output=$(hyprctl -j monitors | jq -r --argjson cx "$cx" --argjson cy "$cy" '
                .[] | select(.x <= $cx and $cx < .x + .width and .y <= $cy and $cy < .y + .height) | .name
            ' | head -n 1)
        fi
        [[ -n $output ]] || output=$(hyprctl -j monitors | jq -r '.[] | select(.focused) | .name')
        ;;
    window)
        monitors=$(hyprctl -j monitors)
        clients=$(hyprctl -j clients)
        boxes=$(jq -r --argjson monitors "$monitors" '
            [$monitors[] | if (.specialWorkspace.id // 0) != 0 then .specialWorkspace.id else .activeWorkspace.id end] as $visible
            | .[]
            | select(.mapped and (.hidden != true))
            | select(.workspace.id as $id | $visible | index($id))
            | select(.size[0] > 0 and .size[1] > 0)
            | "\(.at[0]),\(.at[1]) \(.size[0])x\(.size[1])"
        ' <<< "$clients")
        [[ -n $boxes ]] || exit 0
        geometry=$(slurp -r -d <<< "$boxes") || exit 0
        ;;
    area)
        geometry=$(slurp -d) || exit 0
        ;;
esac
[[ -z $geometry ]] || [[ $geometry =~ ^[0-9]+,[0-9]+\ [0-9]+x[0-9]+$ ]] || exit 0

# Without -o, wf-recorder asks interactively which output to capture when the
# geometry covers more than one. Pick the output under the capture centre.
if [[ -z $output && -n $geometry ]]; then
    read -r gx gy gwh <<< "${geometry//,/ }"
    gw=${gwh%x*}
    gh=${gwh#*x}
    cx=$((gx + gw / 2))
    cy=$((gy + gh / 2))
    output=$(hyprctl -j monitors | jq -r --argjson cx "$cx" --argjson cy "$cy" '
        .[] | select(.x <= $cx and $cx < .x + .width and .y <= $cy and $cy < .y + .height) | .name
    ' | head -n 1)
fi

videos=$(xdg-user-dir VIDEOS 2>/dev/null || true)
[[ -n $videos && -d $videos ]] || videos="$HOME/Videos"
mkdir -p "$videos"
file="$videos/recording-$(date +%Y%m%d-%H%M%S).mp4"

args=(-f "$file")
[[ -n $output ]] && args+=(-o "$output")
[[ -n $geometry ]] && args+=(-g "$geometry")
if [[ $audio == audio ]]; then
    # wf-recorder's default audio device aborts on this PipeWire setup; the
    # monitor of the default sink records what is playing and works.
    sink=$(pactl get-default-sink 2>/dev/null || true)
    if [[ -n $sink ]]; then
        args+=("--audio=$sink.monitor")
    else
        args+=(-a)
    fi
fi

log=$(mktemp)
notify-send --app-name 'Recording' --icon="$icon" 'Recording started' 'Stop it with Super+Shift+S.' || true
"$recorder" "${args[@]}" >/dev/null 2>"$log" &
pid=$!
if wait "$pid"; then
    rm -f -- "$log"
    notify_folder "$icon_done" 'Recording' 'Video saved' "$file" "$videos"
else
    error=$(tail -n 3 "$log" 2>/dev/null | tr '\n' ' ')
    rm -f -- "$log" "$file"
    notify-send --app-name 'Recording' --icon="$icon" 'Recording failed' \
        "${error:-wf-recorder exited with an error}" || true
    exit 1
fi
