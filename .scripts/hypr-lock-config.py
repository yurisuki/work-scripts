#!/usr/bin/env python3
"""Precompute the static Hyprlock labels before the lock screen starts.

Clock, caps lock, status, notifications, tasks, music and artwork stay dynamic
in hyprlock.conf; the rest is resolved here so it appears immediately.
"""
from concurrent.futures import ThreadPoolExecutor
import html
import os
from pathlib import Path
import subprocess

HOME = Path.home()
RUNTIME = Path(os.environ.get('XDG_RUNTIME_DIR', '/tmp'))
SCRIPTS = HOME / '.scripts'
SOURCE = HOME / '.config/hypr/hyprlock.conf'
TARGET = RUNTIME / 'violet-hyprlock.conf'


def run(command, timeout=5):
    try:
        return subprocess.check_output(command, text=True, timeout=timeout).rstrip('\n')
    except (OSError, subprocess.SubprocessError):
        return ''


def weather_lines():
    lines = [line for line in run([str(SCRIPTS / 'lock-weather.py')],
                                  timeout=8).splitlines() if line.strip()]
    reading = lines[0] if lines else ''
    city = lines[1] if len(lines) > 1 else ''
    if len(lines) > 2:
        city = f'{city} · {lines[2]}'
    return html.escape(reading), html.escape(city)


def main():
    jobs = {
        'DATE': lambda: run(['date', '+%A, %d %B']),
        'WEATHER': weather_lines,
        'ART': lambda: run([str(SCRIPTS / 'lock-music.py'), 'art'], timeout=5)
                      or str(HOME / '.cache/violet-lock-music/empty.png'),
    }
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {key: pool.submit(job) for key, job in jobs.items()}
        values = {key: future.result() for key, future in futures.items()}
    values['WEATHER'], values['WEATHER_CITY'] = values.pop('WEATHER')

    config = SOURCE.read_text()
    for key, value in values.items():
        config = config.replace(f'@{key}@', value)
    TARGET.write_text(config)
    print(TARGET)


if __name__ == '__main__':
    main()
