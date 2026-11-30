#!/usr/bin/env bash
# Number of unread SwayNC notifications for the lock screen.
set -uo pipefail
count=$(swaync-client -c 2>/dev/null || printf 0)
case $count in
    ''|*[!0-9]*|0) ;;
    *) printf '󰂚  %s\n' "$count" ;;
esac
