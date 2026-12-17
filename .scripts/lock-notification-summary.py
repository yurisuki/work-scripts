#!/usr/bin/env python3
"""Summarise notifications received while the screen was locked.

Usage:
  lock-notification-summary.py begin   # start recording notifications
  lock-notification-summary.py live    # compact live summary for hyprlock
  lock-notification-summary.py end     # stop recording and show a summary

Recording watches org.freedesktop.Notifications Notify calls on the session
bus with dbus-monitor, because SwayNC only exposes a total count. Entries
are kept as JSON lines in the runtime directory and deleted after the
summary is shown. The summary itself is sent only after recording stops,
so it never counts itself. Set LOCK_NOTIF_SUMMARY_DRY_RUN=1 to print the
summary instead of sending a notification.
"""
import html
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
LOG = RUNTIME / "lock-notifications.jsonl"
PIDFILE = RUNTIME / "lock-notifications.pid"
STARTFILE = RUNTIME / "lock-notifications.start"
READYFILE = RUNTIME / "lock-notifications.ready"
MAX_APPS = 8
MAX_EXAMPLES = 3
EXAMPLE_CHARS = 100
EXPIRE_MS = 15000
ICON_PATH = (
    Path.home() / ".local/share/device-notifications/icons/lock-summary.svg"
)
SWAYNC_CONFIG = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    / "swaync"
    / "config.json"
)


def unescape(value):
    def repl(match):
        return {"n": " ", "t": " ", '"': '"', "\\": "\\"}.get(match.group(1), match.group(1))

    return re.sub(r"\\(.)", repl, value)


def collapse(value):
    return " ".join(str(value).split())


def truncate(value, limit):
    value = collapse(value)
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def stop_watcher():
    try:
        pid = int(PIDFILE.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        cmdline = b""
    if b"lock-notification-summary" in cmdline:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        for _ in range(20):
            if not Path(f"/proc/{pid}").exists():
                break
            time.sleep(0.05)
    PIDFILE.unlink(missing_ok=True)


def cmd_begin():
    if not shutil.which("dbus-monitor"):
        print("lock-notification-summary: dbus-monitor not found", file=sys.stderr)
        return 1
    stop_watcher()
    LOG.write_text("")
    STARTFILE.write_text(str(time.time()))
    READYFILE.unlink(missing_ok=True)
    watcher = Path(__file__).resolve()
    proc = subprocess.Popen(
        [sys.executable, str(watcher), "watch"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    PIDFILE.write_text(str(proc.pid))
    # Wait briefly so notifications arriving right after lock are not missed.
    for _ in range(40):
        if READYFILE.exists() or proc.poll() is not None:
            break
        time.sleep(0.05)
    return 0


def cmd_watch():
    def _term(signum, frame):
        raise SystemExit

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    monitor = subprocess.Popen(
        [
            # dbus-monitor block-buffers stdout when piped; force line
            # buffering so entries are recorded as they arrive.
            "stdbuf",
            "-oL",
            "-eL",
            "dbus-monitor",
            "--session",
            "interface='org.freedesktop.Notifications',member='Notify'",
        ],
        stdout=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    READYFILE.touch(exist_ok=True)
    collecting = False
    fields = []
    pending = None
    want_hint = None
    # Hint keys whose string values we keep, mapped to entry fields. The
    # image-path/app icon hints are the exact icons the notification was
    # shown with, so the popup reuses them instead of guessing by app name.
    hint_keys = {
        "desktop-entry": "desktop_entry",
        "image-path": "image_path",
        "app-icon": "app_icon",
    }

    in_string_parts = None

    def flush_pending(log):
        nonlocal pending, want_hint, in_string_parts
        if pending is not None:
            log.write(json.dumps(pending, ensure_ascii=False) + "\n")
            log.flush()
            pending = None
            want_hint = None
        in_string_parts = None

    def ends_with_unescaped_quote(text):
        if not text.endswith('"'):
            return False
        backslashes = 0
        index = len(text) - 2
        while index >= 0 and text[index] == "\\":
            backslashes += 1
            index -= 1
        return backslashes % 2 == 0

    def handle_string(value):
        nonlocal pending, want_hint
        if pending is not None:
            # Actions/hints strings: capture the icon-related hints so the
            # popup can reuse the exact icon this notification carried.
            if want_hint:
                pending[want_hint] = value
                want_hint = None
            elif value in hint_keys:
                want_hint = hint_keys[value]
            return
        fields.append(value)
        # Notify arguments: app_name, replaces_id (uint32), icon, summary,
        # body. The first four string values are those.
        if len(fields) == 4:
            pending = {
                "t": time.time(),
                "app": fields[0] or "Unknown app",
                "icon": fields[1],
                "summary": fields[2],
                "body": fields[3],
            }

    try:
        with LOG.open("a", encoding="utf-8") as log:
            try:
                while True:
                    line = monitor.stdout.readline()
                    if not line:
                        break
                    if "member=Notify" in line:
                        flush_pending(log)
                        collecting = True
                        fields = []
                        continue
                    if not collecting:
                        continue
                    # Multi-line strings (e.g. a body with newlines) are
                    # printed across lines until the closing quote.
                    if in_string_parts is not None:
                        raw = line.rstrip("\n")
                        if ends_with_unescaped_quote(raw):
                            in_string_parts.append(raw[:-1])
                            handle_string(unescape("\n".join(in_string_parts)))
                            in_string_parts = None
                        else:
                            in_string_parts.append(raw)
                        continue
                    stripped = line.strip()
                    # The final Notify argument (timeout, int32) ends the
                    # hints dict; flush then so desktop-entry is captured.
                    if pending is not None and stripped.startswith("int32 "):
                        flush_pending(log)
                        collecting = False
                        continue
                    if pending is not None and want_hint:
                        # Hint values print as: variant  string "value"
                        match = re.search(r'string "((?:\\.|[^"])*)"', stripped)
                        if match:
                            pending[want_hint] = unescape(match.group(1))
                            want_hint = None
                            continue
                    if not stripped.startswith('string "'):
                        continue
                    rest = stripped[len('string "') :]
                    if ends_with_unescaped_quote(rest):
                        handle_string(unescape(rest[:-1]))
                    else:
                        in_string_parts = [rest]
            except SystemExit:
                flush_pending(log)
                raise
    finally:
        monitor.terminate()
    return 0


def format_duration(seconds):
    if seconds < 60:
        return "under a minute"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, mins = divmod(minutes, 60)
    return f"{hours} h {mins} min" if mins else f"{hours} h"


def load_entries(started):
    entries = []
    try:
        lines = LOG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return entries
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if started is not None and entry.get("t", 0) < started:
            continue
        entries.append(entry)
    return entries


def visible_in_centre(entry):
    """Follow SwayNC notification-visibility rules from config.json.

    Only notifications that end up in the notification centre count towards
    the summary: no rule matches, or the first matching rule is enabled or
    muted. Transient and ignored notifications are hidden from the centre
    by the user's own rules, so they are left out here too.
    """
    try:
        config = json.loads(SWAYNC_CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    rules = config.get("notification-visibility") or {}
    fields = {
        "app-name": entry.get("app") or "",
        "summary": entry.get("summary") or "",
        "body": entry.get("body") or "",
    }
    for rule in rules.values():
        if not isinstance(rule, dict):
            continue
        # Rules using properties we do not capture cannot be evaluated.
        if any(key in rule for key in ("desktop-entry", "category", "urgency")):
            continue
        matched = True
        for key, value in fields.items():
            pattern = rule.get(key)
            if pattern is None:
                continue
            try:
                if not re.search(pattern, value):
                    matched = False
                    break
            except re.error:
                matched = False
                break
        if matched:
            return rule.get("state", "enabled") in ("enabled", "muted")
    return True


def display_app(entry):
    """Human-readable app name for a captured entry.

    Browsers often send only a generic app_name such as "Brave" while the
    notification's own desktop-entry hint identifies the exact web app
    (e.g. WhatsApp Web). Prefer that desktop entry's Name in that case.
    """
    app = entry.get("app") or "Unknown app"
    desktop_id = entry.get("desktop_entry") or ""
    if not desktop_id:
        return app
    generic = {"", "brave", "chromium", "google chrome", "google-chrome"}
    looks_generic = app.casefold() in generic or "." in app
    if not looks_generic and not desktop_id.startswith("brave-"):
        return app
    for directory in _desktop_dirs():
        desktop_file = directory / f"{desktop_id}.desktop"
        if desktop_file.is_file():
            name = _parse_desktop(desktop_file).get("Name") or ""
            if name:
                return name
    return app


def build_summary(entries, started):
    total = len(entries)
    duration = format_duration(max(0, time.time() - started)) if started else "the lock"
    noun = "notification" if total == 1 else "notifications"
    counts = Counter(display_app(entry) for entry in entries)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0].lower()))

    lines = [f"{total} new {noun} · {duration}", "", "BY APP"]
    for app, count in ranked[:MAX_APPS]:
        lines.append(f"• {truncate(app, 40)} ×{count}")
    if len(ranked) > MAX_APPS:
        lines.append(f"…and {len(ranked) - MAX_APPS} more apps")

    lines += ["", "MOST RECENT"]
    for entry in entries[-MAX_EXAMPLES:]:
        app = truncate(display_app(entry), 30)
        text = collapse(entry.get("summary") or "")
        body = collapse(entry.get("body") or "")
        if body and body != text:
            text = f"{text} — {body}" if text else body
        text = text or "(no summary)"
        lines.append(truncate(f"• {app}: {text}", EXAMPLE_CHARS))

    title = "While you were locked"
    return title, "\n".join(lines)


def notify_args():
    args = [
        "notify-send",
        "--app-name=Lock Summary",
        f"--expire-time={EXPIRE_MS}",
    ]
    if ICON_PATH.is_file():
        args.append(f"--icon={ICON_PATH}")
    return args


POPUPFILE = RUNTIME / "lock-summary-popup.json"
POPUP_PIDFILE = RUNTIME / "lock-summary-popup.pid"


def _desktop_dirs():
    dirs = []
    data_home = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    dirs.append(data_home / "applications")
    for item in os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share").split(":"):
        if item:
            dirs.append(Path(item) / "applications")
    return dirs


def _parse_desktop(path):
    data = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return data
    in_entry = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            in_entry = stripped == "[Desktop Entry]"
            continue
        if in_entry and "=" in stripped and not stripped.startswith("#"):
            key, _, value = stripped.partition("=")
            data[key.strip()] = value.strip()
    return data


def resolve_icon_theme_name():
    try:
        settings = Path.home() / ".config/gtk-3.0/settings.ini"
        for line in settings.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.strip().startswith("gtk-icon-theme-name="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def icon_file_for_name(name, theme_name=""):
    if not name:
        return None
    candidate = Path(name).expanduser()
    if candidate.is_file():
        return candidate
    themes = []
    for theme in (theme_name, "Papirus", "hicolor", "Adwaita", "breeze"):
        if theme and theme not in themes:
            themes.append(theme)
    roots = [
        Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "icons",
        Path("/usr/share/icons"),
        Path("/usr/local/share/icons"),
    ]
    stems = [name]
    squashed = re.sub(r"[^a-z0-9]", "", name.lower())
    if squashed and squashed not in stems:
        stems.append(squashed)
    for theme in themes:
        for root in roots:
            base = root / theme
            for size in ("48x48", "32x32", "24x24", "16x16", "scalable", "256x256", "128x128", "64x64"):
                for context in ("apps", "status", "categories", "devices", "places", "mimetypes"):
                    for stem in stems:
                        for ext in ("svg", "png", "xpm"):
                            path = base / size / context / f"{stem}.{ext}"
                            if path.is_file():
                                return path
            for stem in stems:
                for ext in ("svg", "png", "xpm"):
                    path = base / f"{stem}.{ext}"
                    if path.is_file():
                        return path
    return None


def app_icon_path(entry, theme_name=""):
    """Resolve the icon file for a captured notification entry.

    Preference: the exact icon the notification itself carried (image-path
    or app-icon hint, as shown by SwayNC), then its explicit icon name,
    and only then the desktop-entry/app fallback SwayNC would use.
    """
    for explicit in (
        entry.get("image_path") or "",
        entry.get("app_icon") or "",
        entry.get("icon") or "",
    ):
        path = Path(explicit).expanduser()
        if explicit and path.is_file():
            return path
    app = entry.get("app") or ""
    icon_name = None
    desktop_id = entry.get("desktop_entry") or ""
    wanted_files = []
    if desktop_id:
        wanted_files.append(f"{desktop_id}.desktop")
    dirs = _desktop_dirs()
    desktop_data = []
    for directory in dirs:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.desktop")):
            if wanted_files and path.name in wanted_files:
                data = _parse_desktop(path)
                if data.get("Icon"):
                    icon_name = data["Icon"]
                    break
            desktop_data.append((path, _parse_desktop(path)))
        if icon_name:
            break
    if not icon_name and desktop_data:
        app_fold = app.casefold()
        app_squashed = re.sub(r"[^a-z0-9]", "", app_fold)
        for path, data in desktop_data:
            name = (data.get("Name") or "").casefold()
            exec_token = (data.get("Exec") or "").split()
            exec_base = Path(exec_token[0]).name.casefold() if exec_token else ""
            if (
                name == app_fold
                or path.stem.casefold() == app_fold
                or exec_base == app_fold
                or re.sub(r"[^a-z0-9]", "", name) == app_squashed
            ):
                icon_name = data.get("Icon") or ""
                break
    for candidate in (icon_name, entry.get("icon") or "", app):
        found = icon_file_for_name(candidate, theme_name)
        if found is not None:
            return found
    return None


def cmd_popup(data_path):
    """Rich summary popup (per-app icons) shown instead of SwayNC preview.

    SwayNC strips inline <img> tags from notification bodies, so per-app
    icons cannot be embedded in its text popup. This GTK layer-shell card
    mirrors the SwayNC theme while the plain notification goes to the
    notification centre only (see the Lock Summary muted rule).
    """
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, Gdk, GdkPixbuf, GLib, GtkLayerShell, Pango

    try:
        data = json.loads(Path(data_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    Path(data_path).unlink(missing_ok=True)
    entries = data.get("entries") or []
    started = data.get("started")
    if not entries:
        return 0
    if started is None:
        started = entries[0].get("t", time.time())

    duration = format_duration(max(0, time.time() - float(started)))
    total = len(entries)
    noun = "notification" if total == 1 else "notifications"
    counts = Counter(display_app(entry) for entry in entries)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0].lower()))
    recent = list(reversed(entries[-MAX_EXAMPLES:]))

    theme_name = ""
    try:
        theme_name = Gtk.Settings.get_default().get_property("icon-theme-name") or ""
    except Exception:
        theme_name = resolve_icon_theme_name()
    if not theme_name:
        theme_name = resolve_icon_theme_name()
    icon_cache = {}

    def scaled_image(path, size):
        image = Gtk.Image()
        image.set_size_request(size, size)
        image.set_pixel_size(size)
        try:
            image.set_from_pixbuf(
                GdkPixbuf.Pixbuf.new_from_file_at_size(str(path), size, size)
            )
        except Exception:
            image.set_from_file(str(path))
        image.set_valign(Gtk.Align.CENTER)
        return image

    def icon_image(entry, size):
        key = (
            entry.get("app") or "",
            entry.get("image_path") or "",
            entry.get("app_icon") or "",
            entry.get("icon") or "",
            entry.get("desktop_entry") or "",
        )
        if key not in icon_cache:
            icon_cache[key] = app_icon_path(entry, theme_name)
        path = icon_cache[key]
        if path is not None:
            return scaled_image(path, size)
        image = Gtk.Image()
        image.set_size_request(size, size)
        image.set_from_icon_name("application-x-executable", Gtk.IconSize.DIALOG)
        image.set_pixel_size(size)
        image.set_valign(Gtk.Align.CENTER)
        return image

    def label(text, name=None, css_class=None):
        widget = Gtk.Label(xalign=0)
        widget.set_text(text)
        widget.set_line_wrap(True)
        widget.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if name:
            widget.set_name(name)
        if css_class:
            widget.get_style_context().add_class(css_class)
        return widget

    def icon_for_app(app):
        for entry in entries:
            if display_app(entry) == app:
                return icon_image(entry, 20)
        return Gtk.Image()

    window = Gtk.Window()
    window.set_name("lock-summary")
    window.set_app_paintable(True)
    window.set_visual(window.get_screen().get_rgba_visual())
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "lock-summary")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    # Full-screen transparent surface so clicks outside the card can be
    # caught and dismiss the popup; the card itself sits top-right.
    for edge in (
        GtkLayerShell.Edge.TOP,
        GtkLayerShell.Edge.BOTTOM,
        GtkLayerShell.Edge.LEFT,
        GtkLayerShell.Edge.RIGHT,
    ):
        GtkLayerShell.set_anchor(window, edge, True)
    GtkLayerShell.set_exclusive_zone(window, -1)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.set_name("summary-content")
    content.set_size_request(390, -1)

    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    if ICON_PATH.is_file():
        header_image = scaled_image(ICON_PATH, 40)
    else:
        header_image = Gtk.Image()
        header_image.set_pixel_size(40)
        header_image.set_valign(Gtk.Align.CENTER)
    header_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    header_text.set_valign(Gtk.Align.CENTER)
    title_label = label("While you were locked", "summary-title")
    subtitle_label = label(f"{total} new {noun} · {duration}", "summary-subtitle")
    header_text.pack_start(title_label, False, False, 0)
    header_text.pack_start(subtitle_label, False, False, 0)
    close_button = Gtk.Button(label="✕")
    close_button.set_name("summary-close")
    close_button.set_valign(Gtk.Align.START)
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(header_image, False, False, 0)
    header.pack_start(header_text, True, True, 0)
    header.pack_start(close_button, False, False, 0)
    content.pack_start(header, False, False, 0)

    content.pack_start(label("BY APP", css_class="summary-section"), False, False, 0)
    for app, count in ranked[:MAX_APPS]:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.pack_start(icon_for_app(app), False, False, 0)
        row.pack_start(label(truncate(app, 40), css_class="summary-row-label"), True, True, 0)
        count_label = label(f"×{count}", css_class="summary-count")
        count_label.set_xalign(1)
        row.pack_end(count_label, False, False, 0)
        content.pack_start(row, False, False, 0)
    if len(ranked) > MAX_APPS:
        content.pack_start(
            label(f"…and {len(ranked) - MAX_APPS} more apps", css_class="summary-dim"),
            False, False, 0,
        )

    content.pack_start(label("MOST RECENT", css_class="summary-section"), False, False, 0)
    for entry in recent:
        app = display_app(entry)
        text = collapse(html.unescape(entry.get("summary") or ""))
        body = collapse(html.unescape(entry.get("body") or ""))
        if body and body != text:
            text = f"{text} — {body}" if text else body
        text = text or "(no summary)"
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = icon_image(entry, 16)
        row.pack_start(icon, False, False, 0)
        row.pack_start(
            label(truncate(f"{app}: {text}", EXAMPLE_CHARS + 20), css_class="summary-row-label"),
            True, True, 0,
        )
        content.pack_start(row, False, False, 0)

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #lock-summary { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #summary-content {
            background: rgb(36, 26, 48);
            border: 1px solid #493455;
            border-radius: 14px;
            padding: 14px 16px;
        }
        #summary-title { color: #ede3f5; font-size: 15px; font-weight: 700; }
        #summary-subtitle { color: #ede3f5; font-size: 13px; }
        .summary-section { color: #b4a3c4; font-size: 11px; font-weight: 700; margin-top: 4px; }
        .summary-row-label { color: #ede3f5; font-size: 13px; }
        .summary-count { color: #ede3f5; font-size: 13px; font-weight: 700; }
        .summary-dim { color: #b4a3c4; font-size: 13px; }
        #summary-close {
            background: #493055; color: #ede3f5; border: none;
            border-radius: 8px; min-width: 24px; min-height: 24px; padding: 0;
        }
        #summary-close:hover { background: #71358f; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    # Auto-dismiss after the SwayNC preview timeout, paused while hovered.
    state = {"timer": None, "deadline": None}

    def dismiss():
        Gtk.main_quit()
        return False

    def arm(seconds):
        if state["timer"] is not None:
            GLib.source_remove(state["timer"])
        state["deadline"] = time.monotonic() + seconds
        state["timer"] = GLib.timeout_add(int(seconds * 1000), dismiss)

    def on_enter(widget, event):
        if state["timer"] is not None:
            GLib.source_remove(state["timer"])
            state["timer"] = None

    def on_leave(widget, event):
        remaining = 5.0
        if state["deadline"] is not None:
            remaining = max(1.0, state["deadline"] - time.monotonic())
        arm(remaining)

    hover = Gtk.EventBox()
    hover.set_visible_window(False)
    hover.add(content)
    hover.connect("enter-notify-event", on_enter)
    hover.connect("leave-notify-event", on_leave)
    wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    wrapper.set_halign(Gtk.Align.END)
    wrapper.set_valign(Gtk.Align.START)
    wrapper.set_margin_top(62)
    wrapper.set_margin_end(12)
    wrapper.pack_start(hover, False, False, 0)
    window.add(wrapper)

    def on_outside_click(_widget, event):
        allocation = content.get_allocation()
        translated = content.translate_coordinates(
            window, allocation.x, allocation.y
        )
        if not translated:
            origin_x, origin_y = allocation.x, allocation.y
        elif len(translated) == 3:
            _ok, origin_x, origin_y = translated
        else:
            origin_x, origin_y = translated
        if (
            origin_x <= event.x < origin_x + allocation.width
            and origin_y <= event.y < origin_y + allocation.height
        ):
            return False
        Gtk.main_quit()
        return True

    window.connect("button-press-event", on_outside_click)
    arm(EXPIRE_MS / 1000)
    try:
        POPUP_PIDFILE.write_text(str(os.getpid()))
    except OSError:
        pass
    window.show_all()
    Gtk.main()
    try:
        if POPUP_PIDFILE.read_text().strip() == str(os.getpid()):
            POPUP_PIDFILE.unlink(missing_ok=True)
    except OSError:
        pass
    return 0


def cmd_live():
    """Compact text for the bottom-right lock screen label.

    Prints nothing until a visible notification arrives, so the label is
    hidden completely when there is nothing to report.
    """
    try:
        started = float(STARTFILE.read_text().strip())
    except (OSError, ValueError):
        started = None
    visible = [entry for entry in load_entries(started) if visible_in_centre(entry)]
    if not visible:
        return 0
    total = len(visible)
    noun = "notification" if total == 1 else "notifications"
    latest = max(float(entry.get("t", 0)) for entry in visible)
    latest_time = time.strftime("%H:%M", time.localtime(latest)) if latest > 0 else ""
    summary = f"{total} new {noun}"
    if latest_time:
        summary += f" · last {latest_time}"
    print("While you were locked")
    print(f"󰂚  {summary}")
    return 0


def cmd_end():
    stop_watcher()
    try:
        started = float(STARTFILE.read_text().strip())
    except (OSError, ValueError):
        started = None
    entries = load_entries(started)
    for path in (LOG, STARTFILE, READYFILE):
        path.unlink(missing_ok=True)
    visible = [entry for entry in entries if visible_in_centre(entry)]
    if not visible:
        return 0
    title, body = build_summary(visible, started)
    if os.environ.get("LOCK_NOTIF_SUMMARY_DRY_RUN"):
        print(title)
        print(body)
        return 0
    subprocess.run(
        notify_args() + [title, body],
        check=False,
    )
    # The SwayNC copy is muted (centre only); show the rich popup instead.
    try:
        try:
            old_pid = int(POPUP_PIDFILE.read_text().strip())
            old_cmdline = Path(f"/proc/{old_pid}/cmdline").read_bytes()
            if b"lock-notification-summary" in old_cmdline and b"popup" in old_cmdline:
                os.kill(old_pid, signal.SIGTERM)
        except (OSError, ValueError, ProcessLookupError):
            pass
        POPUPFILE.write_text(
            json.dumps({"entries": visible, "started": started}, ensure_ascii=False)
        )
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "popup", str(POPUPFILE)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        POPUP_PIDFILE.write_text(str(proc.pid))
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "popup":
        sys.exit(cmd_popup(sys.argv[2]))
    if len(sys.argv) != 2 or sys.argv[1] not in ("begin", "watch", "live", "end"):
        print(__doc__, file=sys.stderr)
        sys.exit(2)
    sys.exit(
        {"begin": cmd_begin, "watch": cmd_watch, "live": cmd_live, "end": cmd_end}[
            sys.argv[1]
        ]()
    )
