#!/usr/bin/env python3
"""Waybar clock calendar popup: month grid with TickTick due-day markers.

Invoked from the clock module's on-click. Run without arguments it toggles:
if the popup is already open it closes, otherwise it opens detached.
"""
import calendar
import json
import os
import subprocess
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-calendar.pid"
SNAPSHOT = Path.home() / ".cache/ttui/snapshot.json"

MONTHS = [
    "Leden", "Únor", "Březen", "Duben", "Květen", "Červen",
    "Červenec", "Srpen", "Září", "Říjen", "Listopad", "Prosinec",
]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
WEEKDAYS_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _wrap_label_text(text, max_chars=60):
    """Split a label text into lines of at most max_chars characters."""
    words = text.split()
    lines = []
    current = ""
    for word in words:
        if current and len(current) + 1 + len(word) > max_chars:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return "\n".join(lines)
def popup_pid():
    try:
        pid = int(PIDFILE.read_text().strip())
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        return None
    if b"bar-calendar" in cmdline and b"popup" in cmdline:
        return pid
    return None


def toggle():
    old = popup_pid()
    if old is not None:
        try:
            os.kill(old, 15)
        except ProcessLookupError:
            pass
        return 0
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "popup"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return 0


def fetch_api_tasks():
    """Incomplete tasks straight from the TickTick API (same as ttui)."""
    import tomllib
    from urllib.error import URLError
    from urllib.request import Request, urlopen

    config_path = Path.home() / ".config/ttui/auth.toml"
    auth = tomllib.loads(config_path.read_text(encoding="utf-8"))
    server = auth.get("server", "ticktick.com")
    if server not in ("ticktick.com", "dida365.com") or not auth.get("access_token"):
        raise ValueError("TickTick sign-in unavailable")

    def api(path, payload=None):
        request = Request(
            "https://api." + server + "/open/v1" + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={
                "Authorization": "Bearer " + auth["access_token"],
                "Content-Type": "application/json",
            },
        )
        with urlopen(request, timeout=4) as response:
            return json.load(response)

    try:
        tasks = api("/task/filter", {"status": [0]})
        if not isinstance(tasks, list):
            raise ValueError("Unexpected task response")
        if len(tasks) >= 200:
            projects = api("/project")
            ids = ["inbox"] + [p["id"] for p in projects if not p.get("closed")]
            tasks = []
            for project in ids:
                tasks.extend(api("/project/" + project + "/data")["tasks"])
        return tasks
    except (OSError, ValueError, KeyError, TypeError, URLError) as error:
        raise RuntimeError(str(error)) from error


def process_tasks(tasks):
    """(tasks_by_due_date, open_count, undated_titles) from raw task dicts."""
    by_date = {}
    undated = []
    open_count = 0
    seen = set()
    for task in tasks:
        if task.get("status", 0) != 0:
            continue
        identity = task.get("id")
        if identity and identity in seen:
            continue
        seen.add(identity)
        open_count += 1
        title = str(task.get("title") or "Untitled")
        due = task.get("dueDate") or task.get("startDate") or ""
        day = due[:10]
        try:
            date.fromisoformat(day)
        except ValueError:
            undated.append(title)
            continue
        by_date.setdefault(day, []).append(title)
    return by_date, open_count, undated


def load_tasks_cached():
    """Instant local data from the ttui snapshot cache."""
    try:
        tasks = json.loads(SNAPSHOT.read_text(encoding="utf-8")).get("Tasks", [])
    except (OSError, ValueError):
        return {}, 0, []
    return process_tasks(tasks)


def load_tasks_api():
    """Live TickTick tasks via the API, with cache fallback."""
    try:
        return process_tasks(fetch_api_tasks())
    except Exception:
        return load_tasks_cached()


def popup():
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, Gdk, GLib, GtkLayerShell

    try:
        PIDFILE.write_text(str(os.getpid()))
    except OSError:
        pass

    # Start from the local cache so the window opens instantly; the live
    # API refresh happens in a background thread further below.
    tasks_by_date, open_count, undated_titles = load_tasks_cached()
    today = date.today()
    state = {"year": today.year, "month": today.month, "selected": today}

    window = Gtk.Window()
    window.set_name("violet-calendar")
    window.set_app_paintable(True)
    window.set_visual(window.get_screen().get_rgba_visual())
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "violet-calendar")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    display = Gdk.Display.get_default()
    monitor = None
    try:
        monitor = display.get_monitor(0)
    except Exception:
        monitor = Gdk.Screen.get_default().get_monitor(0)
    # Anchor on the focused Hyprland monitor (the one whose bar was clicked),
    # not necessarily monitor 0.
    try:
        hypr = json.loads(
            subprocess.run(
                ["hyprctl", "monitors", "-j"],
                capture_output=True, text=True, timeout=3, check=False,
            ).stdout
        )
        focused = next((item for item in hypr if item.get("focused")), None)
        if focused is not None:
            for index in range(display.get_n_monitors()):
                candidate = display.get_monitor(index)
                geometry = candidate.get_geometry()
                if geometry.x == focused.get("x") and geometry.y == focused.get("y"):
                    monitor = candidate
                    break
    except Exception:
        pass
    if monitor is not None:
        try:
            GtkLayerShell.set_monitor(window, monitor)
        except Exception:
            pass
    # Full-screen transparent surface so clicks outside the card can be
    # caught and dismiss the popup; the card itself sits top-center.
    for edge in (
        GtkLayerShell.Edge.TOP,
        GtkLayerShell.Edge.BOTTOM,
        GtkLayerShell.Edge.LEFT,
        GtkLayerShell.Edge.RIGHT,
    ):
        GtkLayerShell.set_anchor(window, edge, True)
    GtkLayerShell.set_exclusive_zone(window, -1)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    content.set_name("calendar-content")
    content.set_size_request(360, -1)
    wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    wrapper.set_halign(Gtk.Align.CENTER)
    wrapper.set_valign(Gtk.Align.START)
    wrapper.set_margin_top(62)
    wrapper.pack_start(content, False, False, 0)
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

    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    month_label = Gtk.Label(xalign=0)
    month_label.set_name("calendar-month")
    prev_button = Gtk.Button(label="‹")
    next_button = Gtk.Button(label="›")
    close_button = Gtk.Button(label="✕")
    for button in (prev_button, next_button, close_button):
        button.set_name("calendar-nav")
        button.set_valign(Gtk.Align.CENTER)
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(month_label, True, True, 0)
    header.pack_start(prev_button, False, False, 0)
    header.pack_start(next_button, False, False, 0)
    header.pack_start(close_button, False, False, 0)
    content.pack_start(header, False, False, 0)

    weekday_row = Gtk.Grid()
    weekday_row.set_column_spacing(2)
    for index, name in enumerate(WEEKDAYS_SHORT):
        cell = Gtk.Label(label=name)
        cell.set_name("calendar-weekday")
        cell.set_size_request(44, -1)
        weekday_row.attach(cell, index, 0, 1, 1)
    content.pack_start(weekday_row, False, False, 0)

    grid = Gtk.Grid()
    grid.set_column_spacing(2)
    grid.set_row_spacing(2)
    content.pack_start(grid, False, False, 0)

    selected_label = Gtk.Label(xalign=0)
    selected_label.set_name("calendar-selected")
    selected_label.set_line_wrap(True)
    content.pack_start(selected_label, False, False, 0)

    tasks_label = Gtk.Label(xalign=0)
    tasks_label.set_name("calendar-tasks")
    tasks_label.set_line_wrap(True)
    content.pack_start(tasks_label, False, False, 0)

    footer = Gtk.Label(xalign=0)
    footer.set_name("calendar-footer")
    footer.set_line_wrap(True)
    footer.set_size_request(360, -1)
    content.pack_start(footer, False, False, 0)

    def update_footer():
        if not open_count:
            footer.set_text("")
            footer.set_visible(False)
            return
        footer.set_visible(True)
        count_text = (
            f"{open_count} open task" if open_count == 1
            else f"{open_count} open tasks"
        )
        if undated_titles:
            shown = ", ".join(undated_titles[:3])
            suffix = " …" if len(undated_titles) > 3 else ""
            footer.set_text(_wrap_label_text(f"Undated ({count_text}): {shown}{suffix}"))
        else:
            footer.set_text(_wrap_label_text(count_text))

    update_footer()

    def refresh_selected():
        selected = state["selected"]
        when = ""
        if selected == today:
            when = " · today"
        # Month names follow the clock locale (cs_CZ); the rest is English.
        selected_label.set_text(
            f"{WEEKDAYS[selected.weekday()]} {selected.day}. {MONTHS[selected.month - 1]}{when}"
        )
        titles = tasks_by_date.get(selected.isoformat(), [])
        tasks_label.set_text(
            "\n".join(f"• {title}" for title in titles) if titles else "No tasks due this day."
        )

    # Day buttons are created once and only relabelled/restyled afterwards.
    # Removing and re-attaching them on every click collapsed the grid (and
    # with it the layer-shell surface) to empty.
    day_buttons = []
    for index in range(42):
        button = Gtk.Button()
        button.set_size_request(44, 36)
        button.get_style_context().add_class("cal-day")
        button.connect(
            "clicked",
            lambda _button, i=index: (
                state.update(selected=state["start"] + timedelta(days=i)),
                rebuild_grid(),
                refresh_selected(),
            ),
        )
        grid.attach(button, index % 7, index // 7, 1, 1)
        day_buttons.append(button)

    dynamic_classes = ["other-month", "weekend", "today", "selected", "has-task"]

    def rebuild_grid():
        year, month = state["year"], state["month"]
        month_label.set_text(f"{MONTHS[month - 1]} {year}")
        first = date(year, month, 1)
        start = first - timedelta(days=first.weekday())
        state["start"] = start
        for index, button in enumerate(day_buttons):
            day = start + timedelta(days=index)
            button.set_label(str(day.day))
            context = button.get_style_context()
            for css_class in dynamic_classes:
                context.remove_class(css_class)
            if day.month != month:
                context.add_class("other-month")
            if day.weekday() >= 5:
                context.add_class("weekend")
            if day == today:
                context.add_class("today")
            if day == state["selected"]:
                context.add_class("selected")
            if day.isoformat() in tasks_by_date:
                context.add_class("has-task")

    def shift_month(delta):
        total = state["year"] * 12 + (state["month"] - 1) + delta
        state["year"], state["month"] = total // 12, total % 12 + 1
        if (state["year"], state["month"]) == (today.year, today.month):
            state["selected"] = today
        else:
            state["selected"] = date(state["year"], state["month"], 1)
        rebuild_grid()
        refresh_selected()

    prev_button.connect("clicked", lambda button: shift_month(-1))
    next_button.connect("clicked", lambda button: shift_month(1))

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #violet-calendar { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #calendar-content {
            background-image: linear-gradient(160deg, #2b1e3c, #191021);
            border: 1px solid #493455;
            border-radius: 16px;
            padding: 16px;
        }
        #calendar-month { color: #ede3f5; font-size: 16px; font-weight: 700; }
        #calendar-nav {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; min-width: 28px; min-height: 28px; padding: 0;
        }
        #calendar-nav:hover { background: #362442; color: #ede3f5; }
        #calendar-weekday { color: #776387; font-size: 11px; font-weight: 700; }
        .cal-day {
            background: transparent; color: #ede3f5; border: none;
            border-radius: 8px; font-size: 13px; padding: 0;
        }
        .cal-day:hover { background: #362442; }
        .cal-day.weekend { color: #b4a3c4; }
        .cal-day.other-month { color: #776387; }
        .cal-day.has-task { box-shadow: inset 0 -3px #cf5aff; font-weight: 700; }
        .cal-day.selected { box-shadow: inset 0 0 0 2px #cf5aff; }
        .cal-day.today { background: #cf5aff; color: #171020; font-weight: 700; }
        .cal-day.today.has-task { box-shadow: inset 0 -3px #171020; }
        #calendar-selected { color: #ede3f5; font-size: 13px; font-weight: 700; margin-top: 4px; }
        #calendar-tasks { color: #d2c1f3; font-size: 13px; }
        #calendar-footer { color: #776387; font-size: 12px; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    rebuild_grid()
    refresh_selected()

    def apply_api_tasks(data):
        nonlocal tasks_by_date, open_count, undated_titles
        tasks_by_date, open_count, undated_titles = data
        rebuild_grid()
        refresh_selected()
        update_footer()
        return False

    def fetch_in_background():
        GLib.idle_add(apply_api_tasks, load_tasks_api())

    threading.Thread(target=fetch_in_background, daemon=True).start()
    window.show_all()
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
