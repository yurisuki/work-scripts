#!/usr/bin/env python3
"""Mirror SwayNC's Do Not Disturb switch into focus mode.

SwayNC exposes DND only through methods, without a D-Bus property signal, so
this daemon polls GetDnd and asks hypr-focus.py to follow the switch. DND
changes made by hypr-focus.py itself are skipped via a short-lived intent file.
"""
import os
import subprocess
import time
from pathlib import Path

from gi.repository import Gio

FOCUS = Path.home() / '.scripts/hypr-focus.py'
DEST = 'org.erikreider.swaync.cc'
PATH = '/org/erikreider/swaync/cc'
IFACE = 'org.erikreider.swaync.cc'
POLL_SECONDS = 0.75
INTENT_SECONDS = 3
INTENT = Path(os.environ['XDG_RUNTIME_DIR']) / 'violet-focus.dnd-intent'


def dnd_state(bus):
    try:
        reply = bus.call_sync(DEST, PATH, IFACE, 'GetDnd', None, None,
                              Gio.DBusCallFlags.NONE, 1000, None)
    except Exception:
        return None
    return bool(reply.unpack()[0])


def consume_intent(state):
    """True when this DND change came from hypr-focus.py, not the user."""
    try:
        age = time.time() - INTENT.stat().st_mtime
        text = INTENT.read_text().strip()
    except OSError:
        return False
    INTENT.unlink(missing_ok=True)
    return age <= INTENT_SECONDS and text == ('true' if state else 'false')


def sync(state):
    subprocess.run(
        [str(FOCUS), 'manual-on' if state else 'manual-off'],
        check=False,
        timeout=15,
    )


def main():
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    previous = dnd_state(bus)
    while True:
        time.sleep(POLL_SECONDS)
        state = dnd_state(bus)
        if state is None or state == previous:
            continue
        previous = state
        if consume_intent(state):
            continue
        sync(state)


if __name__ == '__main__':
    main()
