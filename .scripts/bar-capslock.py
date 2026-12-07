#!/usr/bin/env python3
"""Show Caps Lock only while enabled, without intercepting keyboard input."""
from pathlib import Path

try:
    from bar_watch import run, watch
except ModuleNotFoundError:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from bar_watch import run, watch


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
    def render():
        current = enabled()
        return {'text': '󰘲' if current else '',
                'tooltip': 'Caps Lock is on' if current else '',
                'class': 'active' if current else 'inactive'}

    watch(render, interval=0.1, heartbeat=2)


if __name__ == '__main__':
    run(main)
