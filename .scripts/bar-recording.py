#!/usr/bin/env python3
"""Show a recording indicator while wf-recorder runs; clicking stops it."""
import os
import subprocess
import time
from pathlib import Path

try:
    from bar_watch import run, watch
except ModuleNotFoundError:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from bar_watch import run, watch

# Single dot; a wider gap keeps the icon visually separate from the timer.
ICON = '󰻂'


def recording_info():
    """Return (elapsed_seconds, output_file) of the running recorder, or None."""
    try:
        pids = subprocess.run(['pgrep', '-x', 'wf-recorder'],
                              capture_output=True, text=True, check=False).stdout.split()
    except OSError:
        return None
    if not pids:
        return None
    pid = pids[0]
    elapsed = 0
    output = ''
    try:
        # Elapsed time comes from the process start, so it survives a Waybar
        # reload that restarts this watcher.
        stat = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        started = int(stat[19]) / os.sysconf('SC_CLK_TCK')
        uptime = float(Path('/proc/uptime').read_text().split()[0])
        elapsed = max(0, int(uptime - started))
        args = Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
        if b'-f' in args:
            index = args.index(b'-f')
            if index + 1 < len(args):
                output = args[index + 1].decode(errors='replace')
    except (OSError, IndexError, ValueError):
        pass
    return elapsed, output


def stamp(seconds):
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    if hours:
        return f'{hours:d}:{minutes:02d}:{seconds:02d}'
    return f'{minutes:02d}:{seconds:02d}'


def main():
    def render():
        info = recording_info()
        if info is None:
            return {'text': '', 'tooltip': '', 'class': 'idle'}
        elapsed, output = info
        text = f'{ICON}  {stamp(elapsed)}'
        tooltip = output or 'Recording'
        return {'text': text,
                'tooltip': f'{tooltip}\nLeft click: stop · Right click: open folder',
                'class': 'recording'}

    watch(render, interval=0.5, heartbeat=2)


if __name__ == '__main__':
    run(main)
