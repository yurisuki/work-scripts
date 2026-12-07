#!/usr/bin/env python3
"""Show Caps Lock only while enabled, without intercepting keyboard input."""
import json
import os
from pathlib import Path
import sys
import time


def enabled():
    for device in Path('/sys/class/leds').glob('*::capslock'):
        try:
            if int((device / 'brightness').read_text()) > 0:
                return True
        except (OSError, ValueError):
            pass
    return False


def main():
    # Waybar runs one instance per monitor, so every bar needs its own watcher.
    # On a config reload the old watcher notices the closed stdout pipe through
    # the heartbeat below and exits.
    previous = None
    last_beat = 0.0
    while True:
        current = enabled()
        now = time.monotonic()
        if current != previous or now - last_beat >= 2:
            print(json.dumps({'text': '󰘲' if current else '',
                              'tooltip': 'Caps Lock is on' if current else '',
                              'class': 'active' if current else 'inactive'}), flush=True)
            previous = current
            last_beat = now
        time.sleep(0.1)


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
