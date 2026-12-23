#!/usr/bin/env python3
"""Waybar TickTick popup: Inbox tasks with quick complete and add.

Invoked from the ticktick module's on-click. Opens instantly from the
ttui snapshot cache, then refreshes from the TickTick API in a background
thread. Run without arguments it toggles.
"""
import html
import json
import os
import subprocess
import sys
import threading
import time
import tomllib
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-ticktick.pid"
VOLUME_PIDFILE = RUNTIME / "violet-volume.pid"
WEATHER_PIDFILE = RUNTIME / "violet-weather.pid"
WIFI_PIDFILE = RUNTIME / "violet-wifi.pid"
SNAPSHOT = Path.home() / ".cache/ttui/snapshot.json"

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_auth = None
inbox_id = None


def _popup_pid(pidfile, marker):
    try:
        pid = int(pidfile.read_text().strip())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    return pid if marker in cmdline else None


def _kill(pid):
    try:
        os.kill(pid, 15)
    except (ProcessLookupError, PermissionError):
        pass


def toggle():
    old = _popup_pid(PIDFILE, b"bar-ticktick-popup")
    if old is not None:
        _kill(old)
        return 0
    for pidfile, marker in (
        (VOLUME_PIDFILE, b"bar-volume"),
        (WEATHER_PIDFILE, b"bar-weather-popup"),
        (WIFI_PIDFILE, b"bar-wifi"),
    ):
        other = _popup_pid(pidfile, marker)
        if other is not None:
            _kill(other)
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "popup"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return 0


def load_auth():
    global _auth
    if _auth is not None:
        return _auth
    config = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "ttui"
    auth = tomllib.loads((config / "auth.toml").read_text())
    server = auth.get("server", "ticktick.com")
    if server not in ("ticktick.com", "dida365.com"):
        raise ValueError("Unsupported TickTick server")
    token = auth["access_token"]
    if not token:
        raise ValueError("Not signed in to TickTick")
    _auth = (server, token)
    return _auth


def api(method, path, body=None):
    server, token = load_auth()
    data = json.dumps(body).encode() if body is not None else None
    request = Request(
        f"https://api.{server}/open/v1{path}",
        data=data,
        method=method,
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    with urlopen(request, timeout=12) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def note_inbox(project_id):
    global inbox_id
    if project_id and str(project_id).startswith("inbox"):
        inbox_id = str(project_id)


def fetch_inbox():
    """Open inbox tasks from the API (status 0 = pending)."""
    global inbox_id
    data = api("GET", "/project/inbox/data")
    tasks = [t for t in data.get("tasks", []) if t.get("status", 0) == 0]
    for task in tasks:
        note_inbox(task.get("projectId"))
    if inbox_id:
        for task in tasks:
            task.setdefault("projectId", inbox_id)
    return tasks


def cached_inbox():
    """Open inbox tasks from the ttui snapshot, for an instant first paint."""
    try:
        data = json.loads(SNAPSHOT.read_text())
        tasks = [
            t for t in data.get("Tasks", [])
            if t.get("status", 0) == 0
            and str(t.get("projectId", "")).startswith("inbox")
        ]
    except (OSError, ValueError, AttributeError):
        return []
    for task in tasks:
        note_inbox(task.get("projectId"))
    return tasks


def create_task(title):
    if not inbox_id:
        raise ValueError("Inbox id unknown — add a first task in TickTick TUI")
    return api("POST", "/task", {"title": title, "projectId": inbox_id})


def complete_task(project_id, task_id):
    return api(
        "POST",
        f"/project/{quote(str(project_id))}/task/{quote(str(task_id))}/complete",
    )


def parse_due(task):
    raw = task.get("dueDate") or task.get("startDate") or ""
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            parsed = datetime.strptime(raw, fmt)
            return parsed.astimezone().replace(tzinfo=None)
        except ValueError:
            continue
    return None


def due_label(task):
    """(text, css_class) for a task's due date, or ('', '') when unset."""
    due = parse_due(task)
    if due is None:
        return "", ""
    today = datetime.now().date()
    day = due.date()
    time_text = "" if task.get("isAllDay") else f" · {due:%H:%M}"
    if day < today:
        return f"Overdue{time_text}", "overdue"
    if day == today:
        return f"Today{time_text}", "today"
    if day == today + timedelta(days=1):
        return f"Tomorrow{time_text}", ""
    return f"{WEEKDAYS[day.weekday()]} {day.day}. {MONTHS[day.month - 1]}{time_text}", ""


def sort_key(task):
    due = parse_due(task)
    return (due is None, due or datetime.max, -(task.get("priority") or 0))


def open_tasks(tasks):
    return sorted((t for t in tasks if t.get("status", 0) == 0), key=sort_key)


def error_text(error):
    if isinstance(error, HTTPError):
        if error.code == 401:
            return "TickTick sign-in expired — open the TUI to sign in again"
        return f"TickTick API error (HTTP {error.code})"
    if isinstance(error, URLError):
        return "TickTick is not responding"
    return str(error)


def signal_bar():
    subprocess.run(["pkill", "-RTMIN+10", "-x", "waybar"], check=False)


def popup():
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, Gdk, GLib, GtkLayerShell

    try:
        PIDFILE.write_text(str(os.getpid()))
    except OSError:
        pass

    state = {"tasks": open_tasks(cached_inbox()), "generation": 0}

    window = Gtk.Window()
    window.set_name("violet-ticktick")
    window.set_app_paintable(True)
    window.set_visual(window.get_screen().get_rgba_visual())
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "violet-ticktick")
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

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    content.set_name("ticktick-content")
    content.set_size_request(400, -1)
    wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    wrapper.set_halign(Gtk.Align.END)
    wrapper.set_valign(Gtk.Align.START)
    wrapper.set_margin_top(62)
    wrapper.set_margin_end(12)
    wrapper.pack_start(content, False, False, 0)
    window.add(wrapper)

    def on_outside_click(_widget, event):
        allocation = content.get_allocation()
        translated = content.translate_coordinates(window, allocation.x, allocation.y)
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

    def label(text="", name=None, css_class=None, wrap=True):
        widget = Gtk.Label(xalign=0)
        widget.set_text(text)
        widget.set_line_wrap(wrap)
        if name:
            widget.set_name(name)
        if css_class:
            widget.get_style_context().add_class(css_class)
        return widget

    # ── Header ──────────────────────────────────────────────────────────
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    title_label = label("TickTick", "ticktick-title")
    title_label.set_markup('<span foreground="#cf5aff">✓</span>  TickTick')
    count_label = label("", css_class="ticktick-count", wrap=False)
    refresh_button = Gtk.Button(label="\U000F0450")  # md-refresh
    refresh_button.set_name("ticktick-nav")
    refresh_button.set_tooltip_text("Refresh")
    refresh_button.set_valign(Gtk.Align.CENTER)
    tui_button = Gtk.Button(label="↗")  # open TickTick TUI
    tui_button.set_name("ticktick-nav")
    tui_button.set_tooltip_text("Open TickTick TUI")
    tui_button.set_valign(Gtk.Align.CENTER)
    close_button = Gtk.Button(label="✕")
    close_button.set_name("ticktick-nav")
    close_button.set_valign(Gtk.Align.CENTER)
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(title_label, False, False, 0)
    header.pack_start(count_label, False, False, 0)
    header.pack_start(Gtk.Box(), True, True, 0)
    header.pack_start(refresh_button, False, False, 0)
    header.pack_start(tui_button, False, False, 0)
    header.pack_start(close_button, False, False, 0)
    content.pack_start(header, False, False, 0)

    # ── Quick add ───────────────────────────────────────────────────────
    add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    add_icon = label("＋", css_class="ticktick-add-icon")
    add_icon.set_valign(Gtk.Align.CENTER)
    add_entry = Gtk.Entry()
    add_entry.set_name("ticktick-entry")
    add_entry.set_placeholder_text("New task in Inbox…")
    add_box.pack_start(add_icon, False, False, 0)
    add_box.pack_start(add_entry, True, True, 0)
    content.pack_start(add_box, False, False, 0)

    def focus_entry():
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        add_entry.grab_focus()

    def on_entry_press(_widget, _event):
        focus_entry()
        return False

    def on_entry_unfocus(_widget, _event):
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)

    def on_entry_key(_widget, event):
        if event.keyval == Gdk.KEY_Escape:
            if add_entry.get_text():
                add_entry.set_text("")
            else:
                Gtk.main_quit()
            return True
        return False

    add_entry.connect("button-press-event", on_entry_press)
    add_entry.connect("focus-out-event", on_entry_unfocus)
    add_entry.connect("key-press-event", on_entry_key)

    # ── Task list ───────────────────────────────────────────────────────
    list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    list_scroll = Gtk.ScrolledWindow()
    list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    list_scroll.set_propagate_natural_height(True)
    list_scroll.set_max_content_height(360)
    list_scroll.set_shadow_type(Gtk.ShadowType.NONE)
    list_scroll.set_overlay_scrolling(True)
    list_scroll.add(list_box)
    content.pack_start(list_scroll, False, False, 0)

    empty_label = label("Inbox zero — all caught up.", css_class="ticktick-empty")
    empty_label.set_visible(False)
    content.pack_start(empty_label, False, False, 0)

    footer_label = label("", "ticktick-footer")
    content.pack_start(footer_label, False, False, 0)

    def set_footer(note=""):
        text = f"\U000F0150  TickTick · {len(state['tasks'])} open"  # md-clock-outline
        stamp = time.strftime("%H:%M")
        text += f" · {stamp}" if not note else f" · {note}"
        footer_label.set_text(text)

    def update_header():
        count = len(state["tasks"])
        count_label.set_text(f"{count} open" if count else "")
        empty_label.set_visible(count == 0)
        list_scroll.set_visible(count > 0)

    def make_row(task):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.get_style_context().add_class("ticktick-task")

        check = Gtk.CheckButton()
        check.set_name("ticktick-check")
        check.set_valign(Gtk.Align.START)
        check.set_margin_top(2)
        row.pack_start(check, False, False, 0)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_box.set_hexpand(True)
        title = label(str(task.get("title", "Untitled")), css_class="ticktick-task-title", wrap=False)
        title.set_ellipsize(3)  # Pango.EllipsizeMode.END
        text_box.pack_start(title, False, False, 0)
        content_text = str(task.get("content") or "").strip()
        if content_text:
            preview = label(content_text.splitlines()[0], css_class="ticktick-task-content", wrap=False)
            preview.set_ellipsize(2)
            text_box.pack_start(preview, False, False, 0)
        row.pack_start(text_box, True, True, 0)

        priority = task.get("priority") or 0
        if priority:
            dot = label("●", css_class="ticktick-priority", wrap=False)
            dot.get_style_context().add_class(
                "high" if priority >= 5 else "medium" if priority >= 3 else "low"
            )
            dot.set_valign(Gtk.Align.START)
            dot.set_margin_top(3)
            row.pack_start(dot, False, False, 0)

        due_text, due_class = due_label(task)
        if due_text:
            due = label(f"\U000F00ED {due_text}", css_class="ticktick-due", wrap=False)
            if due_class:
                due.get_style_context().add_class(due_class)
            due.set_valign(Gtk.Align.START)
            due.set_margin_top(3)
            row.pack_start(due, False, False, 0)

        def on_complete(button):
            if not button.get_active():
                return
            row.set_sensitive(False)
            task_id = str(task.get("id", ""))
            project_id = str(task.get("projectId") or inbox_id or "")

            def work():
                try:
                    complete_task(project_id, task_id)
                except Exception as error:  # noqa: BLE001 - shown in footer
                    GLib.idle_add(finish, error)
                else:
                    GLib.idle_add(finish, None)

            def finish(error):
                if error is not None:
                    check.set_active(False)
                    row.set_sensitive(True)
                    set_footer(error_text(error))
                    return False
                state["tasks"] = [
                    t for t in state["tasks"] if str(t.get("id")) != task_id
                ]
                rebuild()
                signal_bar()
                set_footer("Completed")
                return False

            threading.Thread(target=work, daemon=True).start()

        check.connect("toggled", on_complete)
        return row

    def rebuild():
        for child in list_box.get_children():
            list_box.remove(child)
        for task in state["tasks"][:50]:
            list_box.pack_start(make_row(task), False, False, 0)
        if len(state["tasks"]) > 50:
            more = label(
                f"… and {len(state['tasks']) - 50} more in TickTick TUI",
                css_class="ticktick-empty",
            )
            list_box.pack_start(more, False, False, 0)
        list_box.show_all()
        update_header()

    def refresh():
        state["generation"] += 1
        generation = state["generation"]
        set_footer("loading…")

        def work():
            try:
                tasks = fetch_inbox()
            except Exception as error:  # noqa: BLE001 - shown in footer
                GLib.idle_add(fail, error)
            else:
                GLib.idle_add(apply_fresh, tasks)

        def apply_fresh(tasks):
            if generation != state["generation"]:
                return False
            state["tasks"] = open_tasks(tasks)
            rebuild()
            signal_bar()
            set_footer()
            return False

        def fail(error):
            if generation != state["generation"]:
                return False
            set_footer(error_text(error))
            return False

        threading.Thread(target=work, daemon=True).start()

    def submit_add(_entry):
        title = add_entry.get_text().strip()
        if not title:
            return
        add_entry.set_text("")
        set_footer("adding…")

        def work():
            try:
                created = create_task(title)
            except Exception as error:  # noqa: BLE001 - shown in footer
                GLib.idle_add(fail_add, error)
            else:
                GLib.idle_add(finish_add, created)

        def finish_add(created):
            if isinstance(created, dict) and created.get("id"):
                note_inbox(created.get("projectId"))
                state["tasks"] = open_tasks(state["tasks"] + [created])
                rebuild()
            signal_bar()
            set_footer("Added")
            return False

        def fail_add(error):
            add_entry.set_text(title)
            set_footer(error_text(error))
            return False

        threading.Thread(target=work, daemon=True).start()

    add_entry.connect("activate", submit_add)
    refresh_button.connect("clicked", lambda button: refresh())

    def open_tui(_button):
        Gtk.main_quit()
        subprocess.Popen(
            ["kitty", "-e", str(Path.home() / ".local/bin/ttui")],
            start_new_session=True,
        )

    tui_button.connect("clicked", open_tui)

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #violet-ticktick { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #ticktick-content {
            background-image: linear-gradient(160deg, #2b1e3c, #191021);
            border: 1px solid #493455;
            border-radius: 16px;
            padding: 16px;
        }
        #ticktick-title { color: #ede3f5; font-size: 15px; font-weight: 700; }
        .ticktick-count {
            color: #cf5aff; background: #362442; border-radius: 999px;
            padding: 1px 9px; font-size: 11px; font-weight: 700;
        }
        #ticktick-nav {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 9px; min-width: 30px; min-height: 30px; padding: 0;
        }
        #ticktick-nav:hover { background: #362442; color: #ede3f5; }
        .ticktick-add-icon { color: #cf5aff; font-size: 15px; font-weight: 700; }
        #ticktick-entry {
            background: #241a30; color: #ede3f5; border: 1px solid #493455;
            border-radius: 8px; padding: 6px 10px; font-size: 13px;
        }
        #ticktick-entry:focus { border-color: #cf5aff; }
        #ticktick-entry placeholder, #ticktick-entry > placeholder { color: #776387; }
        .ticktick-task {
            background: #241a30; border: 1px solid #3b2c47;
            border-radius: 10px; padding: 8px 10px;
        }
        .ticktick-task:hover { border-color: #493455; background: #2a1d37; }
        #ticktick-check check {
            min-width: 17px; min-height: 17px; border-radius: 50%;
            border: 2px solid #776387; background: transparent;
        }
        #ticktick-check check:hover { border-color: #cf5aff; }
        #ticktick-check check:checked {
            background: #cf5aff; border-color: #cf5aff;
        }
        .ticktick-task-title { color: #ede3f5; font-size: 13px; font-weight: 600; }
        .ticktick-task-content { color: #776387; font-size: 11px; }
        .ticktick-priority { font-size: 10px; }
        .ticktick-priority.high { color: #ff799d; }
        .ticktick-priority.medium { color: #e0af68; }
        .ticktick-priority.low { color: #b4a3c4; }
        .ticktick-due { color: #b4a3c4; font-size: 11px; }
        .ticktick-due.today { color: #cf5aff; font-weight: 700; }
        .ticktick-due.overdue {
            color: #ff799d; background: #36202c; border-radius: 6px;
            padding: 1px 7px; font-weight: 700;
        }
        .ticktick-empty { color: #776387; font-size: 12px; padding: 4px 2px; }
        #ticktick-footer { color: #776387; font-size: 11px; margin-top: 2px; }
        #violet-ticktick scrolledwindow, #violet-ticktick viewport { background: transparent; border: none; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    rebuild()
    set_footer("cached · refreshing…" if state["tasks"] else "")
    window.show_all()
    refresh()
    focus_entry()
    Gtk.main()
    try:
        if PIDFILE.read_text().strip() == str(os.getpid()):
            PIDFILE.unlink(missing_ok=True)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "popup":
        sys.exit(popup())
    if len(sys.argv) == 1:
        sys.exit(toggle())
    print(__doc__, file=sys.stderr)
    sys.exit(2)
