#!/usr/bin/env python3
"""Preserve SwayNC's live status and highlight it while focus mode is active."""
import json
import os
import selectors
import subprocess

try:
    from bar_watch import run, watch
except ModuleNotFoundError:
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from bar_watch import run, watch


def notification_count(payload):
    text = str(payload.get('text', ''))
    digits = ''.join(value for value in text if value.isdigit())
    return int(digits) if digits else 0


def decorate(payload, focus):
    result = dict(payload)
    classes = result.get('class', [])
    if isinstance(classes, str):
        classes = [classes]
    result['class'] = [value for value in classes if value not in ('focus', 'unread')]
    if notification_count(result) >= 1:
        result['class'].append('unread')
    result['alt'] = 'focus-on' if focus else 'focus-off'
    if focus:
        result['class'].append('focus')
        result['tooltip'] = 'Focus mode active · DND + keep screen awake\nSuper+Ctrl+F to disable'
    return result


def main():
    # One watcher per output. Waybar spawns a separate process for each
    # module on each monitor, so a global lock would leave the bell missing
    # on secondary monitors.
    child = subprocess.Popen(['swaync-client', '-swb'], stdout=subprocess.PIPE)
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ)
    payload = None
    pending = b''

    def render():
        nonlocal payload, pending
        if selector.select(timeout=1):
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk:
                raise SystemExit(0)
            pending += chunk
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                try:
                    payload = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
        if payload is None:
            return None
        try:
            focus = subprocess.run(
                ['systemctl', '--user', 'is-active', '--quiet', 'violet-focus.service'],
                timeout=2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            focus = False
        return decorate(payload, focus)

    try:
        watch(render, interval=0, heartbeat=3, ensure_ascii=False)
    finally:
        selector.close()
        child.terminate()
        child.wait()


if __name__ == '__main__':
    run(main)
