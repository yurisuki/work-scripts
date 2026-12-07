#!/usr/bin/env python3
"""Shared watcher loop for Waybar custom modules."""
import json
import os
import sys
import time


def run(main):
    """Run main(), exiting quietly when Waybar closes our stdout pipe."""
    try:
        main()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)


class Emitter:
    """Print Waybar JSON, deduplicated with an optional heartbeat.

    heartbeat is the number of seconds after which an unchanged line is
    printed again (so a closed stdout pipe from a Waybar reload is noticed),
    or None to only print when the rendered line changes.
    """

    def __init__(self, *, heartbeat=None, ensure_ascii=True):
        self.heartbeat = heartbeat
        self.ensure_ascii = ensure_ascii
        self.previous = None
        self.last_beat = 0.0

    def emit(self, data):
        if data is None:
            return
        line = data if isinstance(data, str) else json.dumps(data, ensure_ascii=self.ensure_ascii)
        now = time.monotonic()
        if line != self.previous or (self.heartbeat is not None
                                     and now - self.last_beat >= self.heartbeat):
            print(line, flush=True)
            self.previous = line
            self.last_beat = now


def watch(render, *, interval, heartbeat=None, ensure_ascii=True):
    """Repeatedly emit render() and sleep interval seconds between rounds.

    render() returns a dict (or a pre-encoded JSON string), or None to skip
    printing this round.
    """
    emitter = Emitter(heartbeat=heartbeat, ensure_ascii=ensure_ascii)
    while True:
        emitter.emit(render())
        if interval:
            time.sleep(interval)
