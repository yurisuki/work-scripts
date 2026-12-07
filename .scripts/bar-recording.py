#!/usr/bin/env python3
"""Show a recording indicator while wf-recorder runs; clicking stops it."""
import json
import os
import subprocess
import sys
import time


def recording():
    return subprocess.run(['pgrep', '-x', 'wf-recorder'],
                          stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL).returncode == 0


def main():
    # One instance per bar (Waybar runs a bar on every monitor). The heartbeat
    # lets an instance left over from a config reload exit on a closed pipe.
    previous = None
    last_beat = 0.0
    while True:
        current = recording()
        now = time.monotonic()
        if current != previous or now - last_beat >= 2:
            print(json.dumps({'text': '󰻂' if current else '',
                              'tooltip': 'Recording · click to stop' if current else '',
                              'class': 'recording' if current else 'idle'}), flush=True)
            previous = current
            last_beat = now
        time.sleep(0.5)


if __name__ == '__main__':
    try:
        main()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
