#!/usr/bin/env python3
"""Open inbox task count for the lock screen."""
import json
from pathlib import Path

try:
    data = json.loads((Path.home() / '.cache/ttui/snapshot.json').read_text())
    tasks = [t for t in data.get('Tasks', [])
             if t.get('status', 0) == 0
             and str(t.get('projectId', '')).startswith('inbox')]
    print(f'  {len(tasks)}' if tasks else '')
except (OSError, ValueError):
    pass
