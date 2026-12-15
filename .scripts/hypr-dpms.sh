#!/usr/bin/env bash
# Wake displays after hypridle blanks them. On some DisplayPort sinks, DPMS
# enable reports success but leaves the link untrained, so the panel stays
# black until a real mode change forces a modeset.
set -uo pipefail

read_monitor() {
    hyprctl monitors 2>/dev/null | awk '
        /^Monitor / { name = $2 }
        /^[[:space:]]+[0-9]+x[0-9]+@[0-9.]+/ { print name, $1; exit }
    '
}

case ${1:-} in
    off)
        hyprctl dispatch 'hl.dsp.dpms({action = "off"})' >/dev/null 2>&1
        ;;
    on)
        dpms=$(hyprctl -j monitors 2>/dev/null | jq -r '.[0].dpmsStatus' 2>/dev/null)
        hyprctl dispatch 'hl.dsp.dpms({action = "on"})' >/dev/null 2>&1
        if [[ $dpms == false ]]; then
            read -r output mode <<< "$(read_monitor)"
            [[ -n $output && -n $mode ]] || exit 0
            # hyprctl reports 239.99800 for a 240 Hz mode; hl.monitor needs 240.
            target=$(awk -v m="$mode" 'BEGIN {
                split(m, a, "@"); rate = a[2] + 0; rounded = int(rate + 0.5);
                if (rate - rounded < 0.5 && rounded - rate < 0.5) rate = rounded;
                printf "%s@%s", a[1], rate
            }')
            base=${target%@*}
            alternate="${base}@60"
            [[ $target == "$alternate" ]] && alternate="${base}@120"
            hyprctl eval "hl.monitor({ output = \"$output\", mode = \"$alternate\", position = \"0x0\", scale = 1 })" >/dev/null 2>&1
            sleep 0.3
            hyprctl eval "hl.monitor({ output = \"$output\", mode = \"$target\", position = \"0x0\", scale = 1 })" >/dev/null 2>&1
        fi
        ;;
    *)
        exit 2
        ;;
esac
