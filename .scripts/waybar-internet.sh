#!/bin/sh
# Waybar indicator: shows an alert glyph when NetworkManager reports no full
# internet, except while the Wi-Fi radio is off (the network module already
# shows the Wi-Fi-off glyph then).
conn=$(LC_ALL=C nmcli -g CONNECTIVITY general 2>/dev/null)
wifi=$(LC_ALL=C nmcli -g WIFI radio 2>/dev/null)
if [ "$conn" = full ] || [ "$wifi" != enabled ]; then
    printf '{"text":"","tooltip":"Internet OK"}\n'
else
    printf '{"text":"󰀦","tooltip":"No internet connectivity"}\n'
fi
