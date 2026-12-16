#!/usr/bin/env python3
"""Waybar weather popup: current conditions and forecast, bar-integrated.

Invoked from the weather module's on-click. Opens instantly from the
wttr.in cache used by bar-weather.py, then refreshes from wttr.in in a
background thread. Run without arguments it toggles.
"""
import html
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from weather_common import error_message, read_settings, weather_icon

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-weather.pid"
VOLUME_PIDFILE = RUNTIME / "violet-volume.pid"
WIFI_PIDFILE = RUNTIME / "violet-wifi.pid"
CACHE = Path.home() / ".cache/waybar/weather.json"

# Month abbreviations in the clock's cs_CZ locale (e.g. "pro" in "16 pro").
MONTHS_SHORT = ["led", "úno", "bře", "dub", "kvě", "čer", "čvc", "srp", "zář", "říj", "lis", "pro"]
WEEKDAYS_EN = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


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
    old = _popup_pid(PIDFILE, b"bar-weather-popup")
    if old is not None:
        _kill(old)
        return 0
    volume = _popup_pid(VOLUME_PIDFILE, b"bar-volume")
    if volume is not None:
        _kill(volume)
    wifi = _popup_pid(WIFI_PIDFILE, b"bar-wifi")
    if wifi is not None:
        _kill(wifi)
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "popup"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return 0


def cached_current():
    """(location, icon, temp, description, stats dict, fetched) from cache."""
    try:
        saved = json.loads(CACHE.read_text(encoding="utf-8"))
        result = saved["result"]
        text = result.get("text", "")
        parts = text.split(None, 1)
        icon = parts[0] if parts else "☁"
        temp = parts[1] if len(parts) > 1 else "—"
        tooltip = html.unescape(result.get("tooltip", ""))
        lines = tooltip.splitlines()
        description = ""
        stats = {"Feels like": "—", "Humidity": "—", "Wind": "—", "Precipitation": "—"}
        if lines:
            first = lines[0]
            description = first.split(": ", 1)[1] if ": " in first else first
        for line in lines[1:]:
            for key in stats:
                if line.startswith(key + ":"):
                    stats[key] = line.split(":", 1)[1].strip()
        return (
            saved.get("location") or "Weather",
            icon,
            temp,
            description,
            stats,
            saved.get("fetched", 0),
        )
    except (OSError, ValueError, KeyError):
        return "Weather", "☁", "—", "No cached data yet", {}, 0


def fetch_forecast(units):
    """Structured wttr.in j1 data (current + 3 days of hourly values)."""
    settings = read_settings()
    url = "https://wttr.in/" + quote(settings["query"], safe="") + "?" + urlencode(
        {"format": "j1", "lang": "en", units: ""}
    )
    with urlopen(Request(url, headers={"User-Agent": "VioletNight-Waybar/1.0"}), timeout=12) as response:
        return json.load(response)


# Nerd Font glyphs (Material Design) labelling each stat, so the rows read
# at a glance. Verified present in JetBrainsMono Nerd Font.
STAT_ICONS = {
    "Feels like": "\U000f050f",  # md-thermometer
    "Humidity": "\U000f058c",  # md-water
    "Wind": "\U000f059d",  # md-weather-windy
    "Precipitation": "\U000f0597",  # md-weather-rainy
}
PRECIP_ICON = "\U000f058c"  # md-water, used inline in hourly/day rows


def day_precip_mm(day):
    """Total precipitation (mm) over a forecast day, or None if unknown."""
    total = 0.0
    seen = False
    for entry in day.get("hourly") or []:
        try:
            total += float(entry.get("precipMM"))
            seen = True
        except (TypeError, ValueError):
            continue
    return total if seen else None


def save_location(city, units):
    """Persist the chosen city to ~/.config/waybar/weather.json."""
    path = Path.home() / ".config/waybar/weather.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data["location"] = city
    data.setdefault("units", units)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def hour_label(raw_time):
    digits = str(raw_time).zfill(4)
    return f"{int(digits[:2]):02d}:00"


def popup():
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, Gdk, GLib, GtkLayerShell

    try:
        PIDFILE.write_text(str(os.getpid()))
    except OSError:
        pass

    try:
        settings = read_settings()
        units = settings.get("units", "m")
        settings_location = settings.get("location", "")
    except Exception:
        units = "m"
        settings_location = ""
    unit_suffix = "°F" if units == "u" else "°C"
    if settings_location:
        location, icon, temp, description, stats, fetched = cached_current()
    else:
        # No city configured: ignore any stale cache and never query wttr.in
        # with an empty location (it would answer with IP-based weather).
        # The input box below lets the user set the city instead.
        location, icon, temp, description, stats, fetched = (
            "Weather", "☁", "—", "No city set", {}, 0,
        )
    fetch_state = {"generation": 0}

    window = Gtk.Window()
    window.set_name("violet-weather")
    window.set_app_paintable(True)
    window.set_visual(window.get_screen().get_rgba_visual())
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "violet-weather")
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
    content.set_name("weather-content")
    content.set_size_request(640, -1)
    wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    wrapper.set_halign(Gtk.Align.END)
    wrapper.set_valign(Gtk.Align.START)
    wrapper.set_margin_top(62)
    wrapper.set_margin_end(12)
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

    def label(text="", name=None, css_class=None, wrap=True):
        widget = Gtk.Label(xalign=0)
        widget.set_text(text)
        widget.set_line_wrap(wrap)
        if name:
            widget.set_name(name)
        if css_class:
            widget.get_style_context().add_class(css_class)
        return widget

    def section(text):
        widget = label(text, css_class="weather-section")
        return widget

    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    title_label = label(f"\U000f034e  {location}", "weather-location")  # md-map-marker
    close_button = Gtk.Button(label="✕")
    close_button.set_name("weather-nav")
    close_button.set_valign(Gtk.Align.CENTER)
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(title_label, True, True, 0)
    header.pack_start(close_button, False, False, 0)
    content.pack_start(header, False, False, 0)

    location_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    location_box.set_no_show_all(True)  # shown only while no city is set
    location_pin = label("\U000f034e", css_class="weather-stat-icon")
    location_entry = Gtk.Entry()
    location_entry.set_name("weather-entry")
    location_entry.set_placeholder_text("Enter city (e.g. Prague)…")
    location_set = Gtk.Button(label="Set")
    location_set.set_name("weather-setloc")
    location_box.pack_start(location_pin, False, False, 0)
    location_box.pack_start(location_entry, True, True, 0)
    location_box.pack_start(location_set, False, False, 0)
    location_box.set_visible(False)
    content.pack_start(location_box, False, False, 0)

    def show_location_input():
        location_box.set_visible(True)
        # location_box has no_show_all set, so show its children explicitly.
        for child in location_box.get_children():
            child.show_all()
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        location_entry.grab_focus()

    def hide_location_input():
        location_box.set_visible(False)
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)

    body_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=22)
    left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    left_box.set_size_request(235, -1)
    right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    right_box.set_size_request(335, -1)

    current_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
    icon_label = label(icon, "weather-icon")
    icon_label.set_valign(Gtk.Align.CENTER)
    current_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    temp_label = label(temp, "weather-temp")
    description_label = label(description, "weather-description")
    current_text.pack_start(temp_label, False, False, 0)
    current_text.pack_start(description_label, False, False, 0)
    current_row.pack_start(icon_label, False, False, 0)
    current_row.pack_start(current_text, True, True, 0)
    left_box.pack_start(current_row, False, False, 0)

    stats_grid = Gtk.Grid()
    stats_grid.set_column_spacing(10)
    stats_grid.set_row_spacing(2)
    stat_labels = {}
    for row, key in enumerate(("Feels like", "Humidity", "Wind", "Precipitation")):
        icon_label = label(STAT_ICONS[key], css_class="weather-stat-icon")
        icon_label.set_size_request(20, -1)
        icon_label.set_halign(Gtk.Align.CENTER)
        key_label = label(key, css_class="weather-stat-key")
        value_label = label(stats.get(key, "—"), css_class="weather-stat-value")
        stats_grid.attach(icon_label, 0, row, 1, 1)
        stats_grid.attach(key_label, 1, row, 1, 1)
        stats_grid.attach(value_label, 2, row, 1, 1)
        stat_labels[key] = value_label
    left_box.pack_start(stats_grid, False, False, 0)
    body_box.pack_start(left_box, False, False, 0)

    right_box.pack_start(section("TODAY"), False, False, 0)
    hourly_grid = Gtk.Grid()
    hourly_grid.set_column_spacing(14)
    hourly_grid.set_row_spacing(8)
    hourly_labels = []
    for index in range(8):
        row_label = label("", css_class="weather-row", wrap=False)
        row_label.set_size_request(78, -1)
        row_label.set_visible(False)
        hourly_labels.append(row_label)
        hourly_grid.attach(row_label, index % 4, index // 4, 1, 1)
    right_box.pack_start(hourly_grid, False, False, 0)
    body_box.pack_start(right_box, True, True, 0)
    content.pack_start(body_box, False, False, 0)

    content.pack_start(section("NEXT DAYS"), False, False, 0)
    days_grid = Gtk.Grid()
    days_grid.set_column_spacing(24)
    days_grid.set_row_spacing(4)
    day_labels = []
    for index in range(3):
        row_label = label("", css_class="weather-row", wrap=False)
        row_label.set_size_request(265, -1)
        row_label.set_visible(False)
        day_labels.append(row_label)
        days_grid.attach(row_label, index % 2, index // 2, 1, 1)
    content.pack_start(days_grid, False, False, 0)

    footer_label = label("", "weather-footer")
    content.pack_start(footer_label, False, False, 0)

    def set_footer(fetched_ts, note=""):
        text = "\U000f0150  wttr.in"  # md-clock-outline
        if fetched_ts:
            text += f" · updated {time.strftime('%H:%M', time.localtime(fetched_ts))}"
        if note:
            text += f" · {note}"
        footer_label.set_text(text)

    set_footer(fetched)

    def submit_location():
        city = location_entry.get_text().strip()
        if not city:
            set_footer(fetched, "Enter a city name first")
            return
        try:
            save_location(city, units)
        except OSError as error:
            set_footer(fetched, f"Could not save the city: {error}")
            return
        title_label.set_text(f"\U000f034e  {city}")
        hide_location_input()
        fetch_state["generation"] += 1
        generation = fetch_state["generation"]
        set_footer(0, f"Loading {city}…")
        threading.Thread(
            target=fetch_in_background, args=(generation,), daemon=True
        ).start()

    def on_location_key(_widget, event):
        if event.keyval == Gdk.KEY_Escape:
            hide_location_input()
            return True
        return False

    location_set.connect("clicked", lambda button: submit_location())
    location_entry.connect("activate", lambda entry: submit_location())
    location_entry.connect("key-press-event", on_location_key)

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #violet-weather { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #weather-content {
            background: rgb(36, 26, 48);
            border: 1px solid #493455;
            border-radius: 14px;
            padding: 16px 18px;
        }
        #weather-location { color: #ede3f5; font-size: 16px; font-weight: 700; }
        #weather-nav {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; min-width: 28px; min-height: 28px; padding: 0;
        }
        #weather-nav:hover { background: #362442; color: #ede3f5; }
        #weather-icon { font-size: 36px; }
        #weather-temp { color: #ede3f5; font-size: 28px; font-weight: 700; }
        #weather-description { color: #d2c1f3; font-size: 13px; }
        .weather-section { color: #776387; font-size: 11px; font-weight: 700; margin-top: 4px; }
        .weather-stat-icon { color: #cf5aff; font-size: 15px; font-family: "Symbols Nerd Font"; }
        #weather-entry {
            background: #241a30; color: #ede3f5; border: 1px solid #493455;
            border-radius: 8px; padding: 6px 8px; font-size: 13px;
        }
        #weather-entry:focus { border-color: #cf5aff; }
        #weather-entry placeholder, #weather-entry > placeholder { color: #776387; }
        #weather-setloc {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; min-width: 28px; min-height: 28px; padding: 0 10px;
            font-size: 12px; font-weight: 700;
        }
        #weather-setloc:hover { background: #362442; color: #ede3f5; }
        .weather-stat-key { color: #776387; font-size: 12px; }
        .weather-stat-value { color: #ede3f5; font-size: 12px; }
        .weather-row { color: #ede3f5; font-size: 13px; }
        #weather-footer { color: #776387; font-size: 11px; margin-top: 4px; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    def temp_of(entry, current=False):
        # wttr.in j1 uses temp_C/temp_F for the current block but
        # tempC/tempF in the hourly blocks.
        keys = ("temp_F", "tempF") if units == "u" else ("temp_C", "tempC")
        if not current:
            keys = keys[::-1]
        for key in keys:
            if entry.get(key) is not None:
                return entry[key]
        return "—"

    def apply_forecast(data):
        try:
            current = data["current_condition"][0]
            icon_label.set_text(weather_icon(current.get("weatherCode")))
            temp_label.set_text(f"{temp_of(current, current=True)}{unit_suffix}")
            description_label.set_text(current["weatherDesc"][0]["value"])
            stat_labels["Feels like"].set_text(
                f"{current.get('FeelsLikeF' if units == 'u' else 'FeelsLikeC', '—')}{unit_suffix}"
            )
            stat_labels["Humidity"].set_text(f"{current.get('humidity', '—')}%")
            stat_labels["Wind"].set_text(
                f"{current.get('windspeedMiles' if units == 'u' else 'windspeedKmph', '—')} "
                f"{'mph' if units == 'u' else 'km/h'} {current.get('winddir16Point', '')}".strip()
            )
            stat_labels["Precipitation"].set_text(f"{current.get('precipMM', '—')} mm")

            days = data.get("weather", [])
            if days:
                for label_widget, entry in zip(hourly_labels, days[0].get("hourly", [])):
                    label_widget.set_text(
                        f"{hour_label(entry.get('time', '0'))}\n"
                        f"{weather_icon(entry.get('weatherCode'))} "
                        f"{temp_of(entry)}{unit_suffix} · "
                        f"{PRECIP_ICON}{entry.get('precipMM', '—')} mm"
                    )
                    label_widget.set_visible(True)
            for label_widget, day in zip(day_labels, days[1:]):
                stamp = time.strptime(day.get("date", ""), "%Y-%m-%d")
                weekday = WEEKDAYS_EN[stamp.tm_wday]
                precip_total = day_precip_mm(day)
                precip_text = f"{precip_total:.1f}" if precip_total is not None else "—"
                label_widget.set_text(
                    f"{weekday} {stamp.tm_mday}. {MONTHS_SHORT[stamp.tm_mon - 1]}  "
                    f"{weather_icon((day.get('hourly') or [{}])[0].get('weatherCode'))}  "
                    f"{day.get('mintempC' if units == 'm' else 'mintempF', '—')}°–"
                    f"{day.get('maxtempC' if units == 'm' else 'maxtempF', '—')}°{unit_suffix[-1]}"
                    f"  {PRECIP_ICON}{precip_text}mm"
                )
                label_widget.set_visible(True)
            set_footer(time.time())
        except (KeyError, IndexError, TypeError, ValueError):
            pass
        return False

    def fetch_in_background(generation=0):
        def fail(error):
            if generation != fetch_state["generation"]:
                return False
            set_footer(fetched, error_message(error))
            if generation > 0:
                show_location_input()  # let them correct the city
            return False

        def apply_if_current(data):
            if generation != fetch_state["generation"]:
                return False
            return apply_forecast(data)

        try:
            data = fetch_forecast(units)
        except Exception as error:
            GLib.idle_add(fail, error)
            return
        GLib.idle_add(apply_if_current, data)

    if settings_location:
        threading.Thread(target=fetch_in_background, daemon=True).start()
    window.show_all()
    if not settings_location:
        show_location_input()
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
