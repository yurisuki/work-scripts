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
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from weather_common import error_message, read_settings

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-weather.pid"
VOLUME_PIDFILE = RUNTIME / "violet-volume.pid"
WIFI_PIDFILE = RUNTIME / "violet-wifi.pid"
TICKTICK_PIDFILE = RUNTIME / "violet-ticktick.pid"
CACHE = Path.home() / ".cache/waybar/weather.json"

MONTHS_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

# Material Design weather glyphs from Nerd Fonts: monochrome, so they can be
# tinted per condition with Pango markup.
GLYPHS = {
    "sun": "\U000f0599",      # weather-sunny
    "partly": "\U000f0595",   # weather-partly-cloudy
    "cloud": "\U000f0590",    # weather-cloudy
    "fog": "\U000f0591",      # weather-fog
    "thunder": "\U000f0593",  # weather-lightning
    "rain": "\U000f0597",     # weather-rainy
    "snow": "\U000f0598",     # weather-snowy
}
ACCENTS = {
    "sun": "#ffd166",
    "partly": "#e3c46a",
    "cloud": "#b4a3c4",
    "fog": "#b9a6d1",
    "thunder": "#ffd166",
    "rain": "#6fb3ff",
    "snow": "#d6ecff",
}
EMOJI_CONDITION = {
    "☀": "sun", "🌤": "partly", "🌫": "fog", "⛈": "thunder",
    "❄": "snow", "🌧": "rain", "☁": "cloud",
}


def condition(code):
    """Group wttr.in condition codes into the glyph/accent categories."""
    code = str(code)
    if code == "113":
        return "sun"
    if code == "116":
        return "partly"
    if code in {"143", "248", "260"}:
        return "fog"
    if code in {"200", "386", "389", "392", "395"}:
        return "thunder"
    if code in {"179", "182", "185", "227", "230", "281", "284", "311", "314",
                "317", "320", "323", "326", "329", "332", "335", "338", "350",
                "362", "365", "368", "371", "374", "377"}:
        return "snow"
    if code in {"176", "263", "266", "293", "296", "299", "302", "305", "308",
                "353", "356", "359"}:
        return "rain"
    return "cloud"


def glyph_markup(code):
    kind = condition(code)
    return f'<span foreground="{ACCENTS[kind]}">{GLYPHS[kind]}</span>'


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
    ticktick = _popup_pid(TICKTICK_PIDFILE, b"bar-ticktick-popup")
    if ticktick is not None:
        _kill(ticktick)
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


PRECIP_ICON = "\U000f058c"  # md-water, used inline in hourly/day rows


def precip_text(value):
    """Hourly precipitation, hidden while it is zero to keep the strip calm."""
    try:
        return f"{value} mm" if float(value) > 0 else ""
    except (TypeError, ValueError):
        return f"{value} mm" if value not in (None, "") else ""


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


def upcoming_hours(data, limit=7):
    """(datetime, hourly entry) for the next hours, earliest first."""
    now = datetime.now().replace(minute=0, second=0, microsecond=0)
    entries = []
    for day in data.get("weather", []):
        date = day.get("date")
        for entry in day.get("hourly") or []:
            raw = str(entry.get("time", "0")).zfill(4)
            try:
                stamp = datetime.strptime(f"{date} {raw[:2]}:{raw[2:]}", "%Y-%m-%d %H:%M")
            except (TypeError, ValueError):
                continue
            entries.append((stamp, entry))
    entries.sort(key=lambda item: item[0])
    return [item for item in entries if item[0] >= now][:limit]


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
        location, icon, temp, description, stats, fetched = (
            "Weather", "☁", "—", "No city set", {}, 0,
        )
    fetch_state = {"generation": 0}
    city_state = {"name": settings_location}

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

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    content.set_name("weather-content")
    content.set_size_request(680, -1)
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

    def set_precip(widget, text):
        widget.set_text(text)
        if text:
            widget.show()
        else:
            widget.hide()

    def section(text):
        return label(text, css_class="weather-section")

    # ── Header: location, refresh, close ─────────────────────────────────
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    title_label = label(f"\U000f034e  {location}", "weather-location")  # md-map-marker
    edit_button = Gtk.Button(label="\U000f03eb")  # md-pencil
    edit_button.set_name("weather-nav")
    edit_button.set_tooltip_text("Change city")
    edit_button.set_valign(Gtk.Align.CENTER)
    refresh_button = Gtk.Button(label="\U000f0450")  # md-refresh
    refresh_button.set_name("weather-nav")
    refresh_button.set_tooltip_text("Refresh now")
    refresh_button.set_valign(Gtk.Align.CENTER)
    close_button = Gtk.Button(label="✕")
    close_button.set_name("weather-nav")
    close_button.set_valign(Gtk.Align.CENTER)
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(title_label, True, True, 0)
    header.pack_start(edit_button, False, False, 0)
    header.pack_start(refresh_button, False, False, 0)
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

    def show_location_input(prefill=""):
        location_entry.set_text(prefill)
        location_box.set_visible(True)
        # location_box has no_show_all set, so show its children explicitly.
        for child in location_box.get_children():
            child.show_all()
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        location_entry.grab_focus()

    def hide_location_input():
        location_box.set_visible(False)
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)

    # ── Hero: big tinted glyph, temperature, description ────────────────
    hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
    hero_icon = label("", "weather-hero-icon")
    hero_icon.set_valign(Gtk.Align.CENTER)
    hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
    temp_label = label("", "weather-temp")
    description_label = label("", "weather-description")
    feels_label = label("", "weather-feels")
    hero_text.pack_start(temp_label, False, False, 0)
    hero_text.pack_start(description_label, False, False, 0)
    hero_text.pack_start(feels_label, False, False, 0)
    hero.pack_start(hero_icon, False, False, 0)
    hero.pack_start(hero_text, True, True, 0)
    content.pack_start(hero, False, False, 0)

    # ── Chips: humidity, wind, precipitation ────────────────────────────
    chips = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    chip_values = {}
    for key, glyph in (
        ("Humidity", "\U000f058c"),      # md-water
        ("Wind", "\U000f059d"),          # md-weather-windy
        ("Precipitation", "\U000f0597"), # md-weather-rainy
    ):
        chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chip.get_style_context().add_class("weather-chip")
        chip.set_tooltip_text(key)
        chip_icon = label(glyph, css_class="weather-chip-icon")
        chip_value = label("—", css_class="weather-chip-value", wrap=False)
        chip.pack_start(chip_icon, False, False, 0)
        chip.pack_start(chip_value, False, False, 0)
        chips.pack_start(chip, False, False, 0)
        chip_values[key] = chip_value
    content.pack_start(chips, False, False, 0)

    # ── Hourly strip ────────────────────────────────────────────────────
    content.pack_start(section("NEXT HOURS"), False, False, 0)
    hours_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    hours_box.set_homogeneous(True)
    hour_widgets = []
    for _index in range(8):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        box.get_style_context().add_class("weather-hour")
        hour_time = label("", css_class="weather-hour-time", wrap=False)
        hour_icon = label("", css_class="weather-hour-icon")
        hour_temp = label("", css_class="weather-hour-temp", wrap=False)
        hour_precip = label("", css_class="weather-hour-precip", wrap=False)
        hour_precip.set_no_show_all(True)
        hour_precip.hide()
        for widget in (hour_time, hour_icon, hour_temp, hour_precip):
            widget.set_halign(Gtk.Align.CENTER)
            box.pack_start(widget, False, False, 0)
        hours_box.pack_start(box, True, True, 0)
        hour_widgets.append((box, hour_time, hour_icon, hour_temp, hour_precip))
    content.pack_start(hours_box, True, True, 0)

    # ── Next days ───────────────────────────────────────────────────────
    content.pack_start(section("FORECAST"), False, False, 0)
    day_widgets = []
    for _index in range(3):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.get_style_context().add_class("weather-day")
        day_date = label("", css_class="weather-day-date", wrap=False)
        day_date.set_size_request(110, -1)
        day_icon = label("", css_class="weather-day-icon")
        day_icon.set_size_request(32, -1)
        day_temp = label("", css_class="weather-day-temp", wrap=False)
        day_precip = label("", css_class="weather-day-precip", wrap=False)
        row.pack_start(day_date, False, False, 0)
        row.pack_start(day_icon, False, False, 0)
        row.pack_start(day_temp, True, True, 0)
        row.pack_start(day_precip, False, False, 0)
        content.pack_start(row, False, False, 0)
        day_widgets.append((day_date, day_icon, day_temp, day_precip))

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

    def paint_current(cond, temp_text, description_text, feels_text, humidity, wind, precip):
        hero_icon.set_markup(f'<span foreground="{ACCENTS[cond]}">{GLYPHS[cond]}</span>')
        temp_label.set_text(temp_text)
        description_label.set_text(description_text)
        feels_label.set_text(f"Feels like {feels_text}")
        chip_values["Humidity"].set_text(humidity)
        chip_values["Wind"].set_text(wind)
        chip_values["Precipitation"].set_text(precip)

    cond = EMOJI_CONDITION.get(icon, "cloud")
    paint_current(
        cond,
        temp,
        description,
        stats.get("Feels like", "—"),
        stats.get("Humidity", "—"),
        stats.get("Wind", "—"),
        stats.get("Precipitation", "—"),
    )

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
        city_state["name"] = city
        title_label.set_text(f"\U000f034e  {city}")
        hide_location_input()
        # Nudge Waybar so the bar module reloads with the new city right away.
        try:
            subprocess.run(["pkill", "-RTMIN+14", "-x", "waybar"], check=False)
        except OSError:
            pass
        refresh()

    def on_location_key(_widget, event):
        if event.keyval == Gdk.KEY_Escape:
            hide_location_input()
            return True
        return False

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
            cond = condition(current.get("weatherCode"))
            paint_current(
                cond,
                f"{temp_of(current, current=True)}{unit_suffix}",
                current["weatherDesc"][0]["value"],
                f"{current.get('FeelsLikeF' if units == 'u' else 'FeelsLikeC', '—')}{unit_suffix}",
                f"{current.get('humidity', '—')} %",
                f"{current.get('windspeedMiles' if units == 'u' else 'windspeedKmph', '—')} "
                f"{'mph' if units == 'u' else 'km/h'} {current.get('winddir16Point', '')}".strip(),
                f"{current.get('precipMM', '—')} mm",
            )

            # First card is "now", the rest are the upcoming hours.
            box, hour_time, hour_icon, hour_temp, hour_precip = hour_widgets[0]
            hour_time.set_text("now")
            hour_icon.set_markup(f'<span foreground="{ACCENTS[cond]}">{GLYPHS[cond]}</span>')
            hour_temp.set_text(f"{temp_of(current, current=True)}{unit_suffix}")
            set_precip(hour_precip, precip_text(current.get("precipMM")))
            box.get_style_context().add_class("weather-hour-now")

            hours = upcoming_hours(data, limit=len(hour_widgets) - 1)
            for (box, hour_time, hour_icon, hour_temp, hour_precip), (stamp, entry) in zip(
                hour_widgets[1:], hours
            ):
                box.show_all()
                hour_time.set_text(hour_label(entry.get("time", "0")))
                hour_icon.set_markup(glyph_markup(entry.get("weatherCode")))
                hour_temp.set_text(f"{temp_of(entry)}{unit_suffix}")
                set_precip(hour_precip, precip_text(entry.get("precipMM")))
            for widgets in hour_widgets[1 + len(hours):]:
                widgets[0].hide()

            for (day_date, day_icon, day_temp, day_precip), day in zip(
                day_widgets, data.get("weather", [])
            ):
                stamp = time.strptime(day.get("date", ""), "%Y-%m-%d")
                weekday = WEEKDAYS_SHORT[stamp.tm_wday]
                code = ((day.get("hourly") or [{}])[0]).get("weatherCode")
                precip_total = day_precip_mm(day)
                day_date.set_text(f"{weekday} {stamp.tm_mday}. {MONTHS_SHORT[stamp.tm_mon - 1]}")
                day_icon.set_markup(glyph_markup(code))
                day_temp.set_text(
                    f"{day.get('mintempC' if units == 'm' else 'mintempF', '—')}°–"
                    f"{day.get('maxtempC' if units == 'm' else 'maxtempF', '—')}°{unit_suffix[-1]}"
                )
                day_precip.set_text(
                    f"{PRECIP_ICON} {precip_total:.1f} mm"
                    if precip_total else ""
                )
            set_footer(time.time())
        except (KeyError, IndexError, TypeError, ValueError):
            pass
        return False

    def fetch_in_background(generation=0):
        def fail(error):
            if generation != fetch_state["generation"]:
                return False
            set_footer(fetched, error_message(error))
            if not city_state["name"]:
                show_location_input()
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

    def refresh():
        fetch_state["generation"] += 1
        generation = fetch_state["generation"]
        set_footer(0, "loading…")
        threading.Thread(
            target=fetch_in_background, args=(generation,), daemon=True
        ).start()

    edit_button.connect("clicked", lambda button: show_location_input(city_state["name"]))
    refresh_button.connect("clicked", lambda button: refresh())
    location_set.connect("clicked", lambda button: submit_location())
    location_entry.connect("activate", lambda entry: submit_location())
    location_entry.connect("key-press-event", on_location_key)

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #violet-weather { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #weather-content {
            background-image: linear-gradient(160deg, #2b1e3c, #191021);
            border: 1px solid #493455;
            border-radius: 16px;
            padding: 18px 20px;
        }
        #weather-location { color: #ede3f5; font-size: 16px; font-weight: 700; }
        #weather-nav {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 9px; min-width: 30px; min-height: 30px; padding: 0;
        }
        #weather-nav:hover { background: #362442; color: #ede3f5; }
        #weather-hero-icon { font-size: 52px; }
        #weather-temp { color: #ffffff; font-size: 40px; font-weight: 800; }
        #weather-description { color: #d2c1f3; font-size: 14px; }
        #weather-feels { color: #a48bb8; font-size: 12px; }
        .weather-chip { background: #332241; border-radius: 999px; padding: 5px 12px; }
        .weather-chip-icon { color: #cf5aff; font-size: 14px; }
        .weather-chip-value { color: #ede3f5; font-size: 12px; font-weight: 600; }
        .weather-section { color: #9c86b3; font-size: 11px; font-weight: 700; margin-top: 6px; }
        .weather-hour { background: #2d2039; border-radius: 10px; padding: 10px 4px; border: 1px solid transparent; }
        .weather-hour-now { background: #3a2850; border-color: #cf5aff; }
        .weather-hour-time { color: #b4a3c4; font-size: 12px; }
        .weather-hour-now .weather-hour-time { color: #cf5aff; font-weight: 700; }
        .weather-hour-icon { font-size: 24px; }
        .weather-hour-temp { color: #ede3f5; font-size: 15px; font-weight: 700; }
        .weather-hour-precip { color: #6fb3ff; font-size: 11px; }
        .weather-day { background: #2a1d37; border-radius: 10px; padding: 8px 12px; }
        .weather-day-date { color: #d2c1f3; font-size: 13px; font-weight: 600; }
        .weather-day-icon { font-size: 24px; }
        .weather-day-temp { color: #ede3f5; font-size: 13px; }
        .weather-day-precip { color: #6fb3ff; font-size: 12px; }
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
        #weather-footer { color: #776387; font-size: 11px; margin-top: 2px; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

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
