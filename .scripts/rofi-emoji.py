#!/usr/bin/env python3
"""Search the bundled Unicode emoji set in rofi and copy a selection."""
from pathlib import Path
from collections import defaultdict
import json
import os
import subprocess
import sys

HISTORY_LIMIT = 10
TONES = {
    '\U0001F3FB': ('light', 'Light'),
    '\U0001F3FC': ('medium-light', 'Medium-Light'),
    '\U0001F3FD': ('medium', 'Medium'),
    '\U0001F3FE': ('medium-dark', 'Medium-Dark'),
    '\U0001F3FF': ('dark', 'Dark'),
}
TONE_ORDER = ('light', 'medium-light', 'medium', 'medium-dark', 'dark')
TONE_LABELS = {tone: label for tone, label in TONES.values()}


def history_path():
    state = Path(os.environ.get('XDG_STATE_HOME') or str(Path.home() / '.local/state'))
    return state / 'rofi-emoji' / 'recent.json'


def load_recent(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, str)]


def save_recent(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(items, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def normalized(emoji):
    return emoji.replace('\ufe0f', '')


def load_catalog(data):
    raw = []
    group = subgroup = ''
    for line in data.read_text(encoding='utf-8').splitlines():
        if line.startswith('# group: '):
            group = line.removeprefix('# group: ')
        elif line.startswith('# subgroup: '):
            subgroup = line.removeprefix('# subgroup: ')
        elif line and not line.startswith('#'):
            definition, description = line.split('#', 1)
            codepoints, status = definition.split(';')
            if status.strip() not in ('fully-qualified', 'component'):
                continue
            emoji = ''.join(chr(int(code, 16)) for code in codepoints.split())
            parts = description.strip().split(' ', 2)
            name = parts[2] if len(parts) >= 3 else parts[-1]
            if status.strip() == 'component' and subgroup == 'skin-tone':
                continue
            raw.append((emoji, name, group))

    by_emoji = {}
    for emoji, name, group in raw:
        by_emoji.setdefault(emoji, (name, group))

    main = []
    basis = {}
    for emoji, name, group in raw:
        if any(char in TONES for char in emoji):
            continue
        main.append((emoji, name, group))
        basis.setdefault(normalized(emoji), emoji)
    main_by_name = {}
    for emoji, name, _group in main:
        main_by_name.setdefault(name, emoji)

    uniform = defaultdict(dict)
    mixed = defaultdict(dict)
    for emoji, name, _group in raw:
        modifiers = tuple(TONES[char][0] for char in emoji if char in TONES)
        if not modifiers:
            continue
        if len(set(modifiers)) == 1:
            stripped = normalized(''.join(
                char for char in emoji if char not in TONES))
            base = basis.get(stripped)
            if base is not None:
                uniform[base].setdefault(modifiers[0], emoji)
        else:
            base = main_by_name.get(name.split(':', 1)[0].strip())
            if base is not None:
                mixed[base].setdefault(modifiers, emoji)
    return main, by_emoji, uniform, mixed


def rofi_select(rows, prompt, message):
    command = ['rofi', '-no-config']
    config = Path(os.environ.get('XDG_CONFIG_HOME', str(Path.home() / '.config')))
    theme = config / 'rofi/violet-night-emoji.rasi'
    if theme.is_file():
        command += ['-theme', str(theme)]
    command += ['-dmenu', '-i', '-no-custom', '-matching', 'normal',
                '-normalize-match', '-format', 'i', '-p', prompt,
                '-mesg', message]
    result = subprocess.run(command, input='\n'.join(rows) + '\n',
                            text=True, encoding='utf-8', stdout=subprocess.PIPE)
    if result.returncode == 1:
        return None  # Escape cancels without changing the clipboard.
    if result.returncode != 0:
        raise subprocess.CalledProcessError(result.returncode, 'rofi')
    selected = result.stdout.strip()
    if not selected.isdecimal() or int(selected) >= len(rows):
        raise ValueError(f'unexpected rofi selection: {selected!r}')
    return int(selected)


def choose_mixed(variants):
    pairs = sorted(variants, key=lambda modifiers: tuple(
        TONE_ORDER.index(tone) for tone in modifiers))
    rows = [f'{variants[pair]}  {TONE_LABELS[pair[0]]} + {TONE_LABELS[pair[1]]}'
            for pair in pairs]
    index = rofi_select(rows, 'Mixed tones', 'Enter  Copy  ·  Esc  Cancel')
    if index is None:
        return None
    return variants[pairs[index]]


def choose_tone(emoji, variants, mixed_variants):
    rows = [f'{emoji}  Default']
    choices = [emoji]
    for tone in TONE_ORDER:
        if tone in variants:
            rows.append(f'{variants[tone]}  {TONE_LABELS[tone]}')
            choices.append(variants[tone])
    if mixed_variants:
        rows.append('🎨  Mixed tones…')
        choices.append(None)
    index = rofi_select(rows, 'Skin tone', 'Enter  Copy  ·  Esc  Cancel')
    if index is None:
        return None
    if choices[index] is not None:
        return choices[index]
    return choose_mixed(mixed_variants)


def main():
    # Works both from the repository and after installation into ~/.scripts.
    root = Path(__file__).resolve().parent.parent
    data = root / '.local/share/emoji/emoji-test.txt'
    main_entries, by_emoji, uniform, mixed = load_catalog(data)

    recent = []
    for emoji in load_recent(history_path()):
        if emoji in by_emoji and emoji not in recent:
            recent.append(emoji)
        if len(recent) >= HISTORY_LIMIT:
            break
    recent_set = set(recent)
    menu = []
    rows = []
    for emoji in recent:
        menu.append(emoji)
        rows.append(f'{emoji}  {by_emoji[emoji][0]}  · Recent')
    for emoji, name, group in main_entries:
        if emoji in recent_set:
            continue
        menu.append(emoji)
        suffix = '  · skin tone' if emoji in uniform or emoji in mixed else ''
        rows.append(f'{emoji}  {name}  · {group}{suffix}')

    index = rofi_select(rows, 'Emoji', 'Enter  Choose  ·  Esc  Cancel')
    if index is None:
        return 0
    emoji = menu[index]
    if emoji in uniform or emoji in mixed:
        emoji = choose_tone(emoji, uniform.get(emoji, {}), mixed.get(emoji, {}))
        if emoji is None:
            return 0
    subprocess.run(['wl-copy', '--type', 'text/plain;charset=utf-8'],
                   input=emoji.encode('utf-8'), check=True)
    path = history_path()
    previous = load_recent(path)
    save_recent(path, [emoji] + [item for item in previous if item != emoji][:HISTORY_LIMIT - 1])
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Emoji picker: {error}', file=sys.stderr)
        sys.exit(1)
