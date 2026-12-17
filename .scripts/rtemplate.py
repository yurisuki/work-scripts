#!/usr/bin/env python3
"""Select, preview, and copy text templates using the Violet Night Rofi theme."""

from datetime import datetime
import fcntl
import html
import json
import os
from pathlib import Path
import re
import subprocess

VARIABLE = re.compile(
    r"\$\{(DATETIME|DATE|TIME|CLIPBOARD)\}|\$(DATETIME|DATE|TIME|CLIPBOARD)\b"
)
ICONS = Path.home() / ".local/share/device-notifications/icons"
DEFAULT_TEMPLATES_DIR = Path.home() / "Nextcloud/Work/My Folders/rtemplate list"
SETTINGS_FILE = (
    Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    / "rtemplate"
    / "settings.json"
)


def templates_directory():
    """Configured templates folder, falling back to the default one."""
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    directory = data.get("directory") if isinstance(data, dict) else None
    if isinstance(directory, str) and directory.strip():
        return Path(directory).expanduser()
    return DEFAULT_TEMPLATES_DIR


def render_template(content, clipboard, now=None):
    now = now or datetime.now()
    values = {
        "DATE": now.strftime("%Y-%m-%d"),
        "TIME": now.strftime("%H:%M"),
        "DATETIME": now.strftime("%Y-%m-%d %H:%M"),
        "CLIPBOARD": clipboard,
    }
    # Expand each token once; clipboard text is never evaluated or re-expanded.
    return VARIABLE.sub(lambda match: values[match[1] or match[2]], content)


def read_template(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return stream.read()


def list_templates(directory):
    templates = []
    for path in sorted(
        directory.rglob("*"),
        key=lambda path: str(path.relative_to(directory)).casefold(),
    ):
        if not path.is_file() or any(
            part.startswith(".") for part in path.relative_to(directory).parts
        ):
            continue
        try:
            content = read_template(path)
        except (OSError, UnicodeError):
            continue
        if "\0" not in content:
            templates.append((path, content))
    return templates


def menu_rows(templates, directory):
    rows = []
    for path, content in templates:
        name = str(path.relative_to(directory)).replace("\n", " ")
        preview = " ".join(content.split())[:120] or "Empty template"
        label = (
            html.escape(name)
            + '  <span size="10000" foreground="#b4a3c4">'
            + html.escape(preview)
            + "</span>"
        )
        rows.append(label.encode())
    return b"\n".join(rows)


def notify(summary, body, icon="template-copied.svg"):
    subprocess.run(
        [
            "notify-send",
            "--app-name=rtemplate",
            "--icon=" + str(ICONS / icon),
            "--expire-time=2500",
            summary,
            body,
        ],
        check=False,
    )


def ask_clipboard_text():
    """Ask for the $CLIPBOARD value instead of reading the X clipboard."""
    result = subprocess.run(
        [
            "rofi",
            "-no-config",
            "-theme",
            str(Path.home() / ".config/rofi/violet-night-prompt.rasi"),
            "-dmenu",
            "-i",
            "-p",
            "Clipboard text",
            "-mesg",
            "Type text for $CLIPBOARD    ·    Esc  leave empty",
        ],
        stdout=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        return ""
    return result.stdout.decode("utf-8", errors="replace").rstrip("\n")


def main():
    runtime = Path(os.environ["XDG_RUNTIME_DIR"])
    with (runtime / "violet-rtemplate.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        directory = templates_directory()
        directory.mkdir(parents=True, exist_ok=True)
        templates = list_templates(directory)
        # Snapshot text before Rofi takes focus; binary clipboard data stays untouched.
        clipboard = subprocess.run(
            ["wl-paste", "--type", "text", "--no-newline"],
            capture_output=True,
            timeout=3,
            check=False,
        )
        snapshot = (
            clipboard.stdout.decode("utf-8", errors="replace")
            if clipboard.returncode == 0
            else ""
        )
        hints = "Enter  Copy    ·    Alt+Enter  Edit $CLIPBOARD    ·    Shift+Enter  Empty    ·    Alt+M  Manager    ·    Esc  Close"
        mesg = (
            "No templates found — add a file to the templates folder\n" + hints
            if not templates
            else hints
        )
        result = subprocess.run(
            [
                "rofi",
                "-no-config",
                "-theme",
                str(Path.home() / ".config/rofi/templates.rasi"),
                "-dmenu",
                "-i",
                "-markup-rows",
                "-format",
                "i",
                *(["-no-custom"] if templates else []),
                "-p",
                "Templates",
                "-selected-row",
                "0",
                "-kb-cancel",
                "Escape,Control+g",
                # Rofi binds Shift+Return / Alt+Return to accept-alts (both exit as Enter).
                "-kb-accept-alt",
                "",
                "-kb-accept-custom",
                "",
                "-kb-custom-1",
                "Shift+Return,Shift+KP_Enter",
                "-kb-custom-2",
                "Alt+Return,Alt+KP_Enter",
                "-kb-custom-3",
                "Alt+m",
                "-mesg",
                mesg,
            ],
            input=menu_rows(templates, directory),
            stdout=subprocess.PIPE,
            check=False,
        )
        if result.returncode not in (0, 10, 11, 12):
            return
        if result.returncode == 12:
            subprocess.Popen(
                [
                    "kitty",
                    "--class",
                    "rtemplate-manager",
                    "--title",
                    "rtemplate manager",
                    "-e",
                    str(Path.home() / ".scripts/rtemplate-tui.sh"),
                ]
            )
            return
        try:
            index = int(result.stdout.strip())
        except ValueError:
            return
        if not 0 <= index < len(templates):
            return
        path = templates[index][0]
        content = read_template(path)
        # Enter uses the system clipboard, Alt+Enter asks manually, Shift+Enter is empty.
        if result.returncode == 11 and "$CLIPBOARD" in content:
            clipboard = ask_clipboard_text()
            source = "via typed $CLIPBOARD" if clipboard else "with empty $CLIPBOARD"
        elif result.returncode == 10:
            clipboard = ""
            source = "with empty $CLIPBOARD"
        else:
            clipboard = snapshot
            source = "via system clipboard"
        processed = render_template(content, clipboard)
        subprocess.run(
            ["wl-copy", "--type", "text/plain;charset=utf-8"],
            input=processed.encode(),
            check=True,
            timeout=5,
        )
        label = str(path.relative_to(directory))
        body = f"{label} · {source}" if "$CLIPBOARD" in content else label
        notify("Template copied", body)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        notify("Templates unavailable", str(error), "warning.svg")
        raise SystemExit(1)
