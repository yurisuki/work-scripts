#!/usr/bin/env bash
# Start a native Wayland file drag for the current Sioyek PDF, reusing the
# same GTK helper as Superfile's Ctrl+Shift+D in Kitty.
set -uo pipefail
input=${1:?PDF path required}
input=${input#\"}
input=${input%\"}
input=${input#\'}
input=${input%\'}
[[ -f $input ]] || exit 2
exec "$HOME/.scripts/superfile-drag.sh" "$input"
