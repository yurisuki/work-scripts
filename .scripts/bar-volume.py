#!/usr/bin/env python3
"""Waybar volume popup with device and per-application controls.

Invoked from the pulseaudio module's on-click. Run without arguments it
toggles: if the popup is already open it closes, otherwise it opens.

The card keeps the common actions close together: the default output at the
top, every application that is currently playing or recording below it, and
the default microphone at the bottom. Device buttons open a compact menu for
choosing another sink/source; ports of the selected device (for example
speakers and headphones on one card) stay as small pills under the slider.
"""
import array
import os
import re
import subprocess
import sys
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-volume.pid"
WEATHER_PIDFILE = RUNTIME / "violet-weather.pid"
WIFI_PIDFILE = RUNTIME / "violet-wifi.pid"
TICKTICK_PIDFILE = RUNTIME / "violet-ticktick.pid"

# Client name of the popup's own microphone level meter, filtered from the
# application list (it is the popup listening, not an app).
METER_NAME = 'violet-volume-meter'

STREAMS = {
    "sink-input": {
        "list": "sink-inputs",
        "prefix": "Sink Input",
        "volume": "set-sink-input-volume",
        "mute": "set-sink-input-mute",
        "device": "Sink",
        "move": "move-sink-input",
        "devices": "sinks",
    },
    "source-output": {
        "list": "source-outputs",
        "prefix": "Source Output",
        "volume": "set-source-output-volume",
        "mute": "set-source-output-mute",
        "device": "Source",
        "move": "move-source-output",
        "devices": "sources",
    },
}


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
    old = _popup_pid(PIDFILE, b"bar-volume")
    if old is not None:
        _kill(old)
        return 0
    weather = _popup_pid(WEATHER_PIDFILE, b"bar-weather-popup")
    if weather is not None:
        _kill(weather)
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


def pactl(*args):
    try:
        return subprocess.run(
            ["pactl", *args], capture_output=True, text=True, timeout=3, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def parse_percent(text):
    match = re.search(r"(\d+)%", text)
    return int(match.group(1)) if match else 0


def device_icon(kind, name, description="", port=""):
    """Same device glyphs as hypr-osd.py --output (0 speaker, 1 headphones,
    2 bluetooth); microphones use the OSD microphone glyph."""
    lowered_name = name.lower()
    lowered = f"{name} {description} {port}".lower()
    if lowered_name.startswith("bluez"):
        return "󰂯"
    if "headphone" in lowered:
        return "󰋋"
    return "󰓃" if kind == "sink" else "󰍬"


def _parse_port_line(stripped):
    """(name, description, available) from a pactl Ports: entry, or None.

    Entries look like ``analog-output-headphones: Sluchátka (type: Headphones,
    priority: 9900, availability group: Legacy 5, available)``. ``available``
    is True/False, or None when PipeWire reports it as unknown.
    """
    name, sep, rest = stripped.partition(":")
    if not sep or not name.strip():
        return None
    description = rest.strip()
    available = None
    if "(" in description:
        description, _, tail = description.partition("(")
        description = description.strip()
        if "not available" in tail:
            available = False
        elif "availability unknown" in tail:
            available = None
        elif "available" in tail:
            available = True
    return name.strip(), description, available


def list_devices(kind):
    """[(name, description, active_port, ports)] for sinks/sources.

    ``ports`` is [(port_name, description, available_or_None)]; monitors
    (``*.monitor`` sources) are excluded.
    """
    devices = []
    current = None
    ports_indent = None

    def flush():
        nonlocal current, ports_indent
        if current and current.get("name"):
            name = current["name"]
            if not (kind == "sources" and name.endswith(".monitor")):
                devices.append(
                    (
                        name,
                        current.get("description") or name,
                        current.get("port", ""),
                        current.get("ports", []),
                    )
                )
        current = None
        ports_indent = None

    for line in pactl("list", kind).splitlines():
        stripped = line.strip()
        if stripped.startswith(("Sink #", "Source #")):
            flush()
            current = {}
            continue
        if current is None:
            continue
        indent = len(line) - len(line.lstrip("\t "))
        if ports_indent is not None and indent > ports_indent and stripped:
            port = _parse_port_line(stripped)
            if port is not None:
                current.setdefault("ports", []).append(port)
            continue
        ports_indent = None
        if stripped.startswith("Ports:"):
            current.setdefault("ports", [])
            ports_indent = indent
        elif stripped.startswith("Name:") and "name" not in current:
            current["name"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Description:"):
            current["description"] = stripped.split(":", 1)[1].strip()
        elif stripped.startswith("Active Port:"):
            current["port"] = stripped.split(":", 1)[1].strip()
    flush()
    return devices


def device_names_by_index(table):
    """{index: name} for sinks/sources, e.g. 74 -> alsa_output...."""
    names = {}
    for line in pactl("list", "short", table).splitlines():
        fields = line.split("\t")
        if len(fields) >= 2 and fields[0].strip().isdigit():
            names[int(fields[0])] = fields[1].strip()
    return names


def _property_value(raw):
    value = raw.strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return value


def list_streams(kind):
    """Active playback/recording streams with their application details."""
    spec = STREAMS[kind]
    streams = []
    current = None
    in_properties = False

    def flush():
        nonlocal current, in_properties
        if current is not None and current.get("id") is not None:
            properties = current.get("properties", {})
            name = (
                properties.get("application.name")
                or properties.get("node.name")
                or properties.get("application.process.binary")
                or "Unknown application"
            )
            media = properties.get("media.name") or ""
            media_key = media.strip().lower()
            if (
                media_key in ("", "playback", "audio stream", name.strip().lower())
                or media_key.startswith("miniaudio")
            ):
                media = ""
            process_id = properties.get("application.process.id") or ""
            streams.append(
                {
                    "key": f"{kind}:{current['id']}",
                    "id": current["id"],
                    "kind": kind,
                    "name": name.strip() or "Unknown application",
                    "media": media.strip(),
                    "icon": (properties.get("application.icon_name") or "").strip(),
                    "binary": (properties.get("application.process.binary") or "").strip(),
                    "pid": int(process_id) if process_id.isdigit() else 0,
                    "volume": current.get("volume", 0),
                    "muted": current.get("muted", False),
                    "device_index": current.get("device_index"),
                }
            )
        current = None
        in_properties = False

    for line in pactl("list", spec["list"]).splitlines():
        stripped = line.strip()
        if stripped.startswith(spec["prefix"] + " #"):
            flush()
            try:
                stream_id = int(stripped.split("#", 1)[1].split()[0])
            except (IndexError, ValueError):
                stream_id = None
            current = {"id": stream_id, "properties": {}}
            continue
        if current is None:
            continue
        if stripped.startswith("Properties:"):
            in_properties = True
            continue
        if in_properties:
            if " = " in stripped:
                key, value = stripped.split(" = ", 1)
                current["properties"][key.strip()] = _property_value(value)
            continue
        if stripped.startswith(spec["device"] + ":"):
            value = stripped.split(":", 1)[1].strip()
            current["device_index"] = int(value) if value.isdigit() else None
            continue
        if stripped.startswith("Mute:"):
            current["muted"] = stripped.split(":", 1)[1].strip() == "yes"
        elif stripped.startswith("Volume:") and "volume" not in current:
            current["volume"] = parse_percent(stripped.split(":", 1)[1])
    flush()
    streams = [item for item in streams if item["name"] != METER_NAME]
    return sorted(streams, key=lambda item: (item["kind"] != "sink-input", item["name"].lower(), item["id"]))


def set_port(kind, name, port):
    """Set the active port of a sink/source (e.g. speakers vs headphones)."""
    pactl("set-sink-port" if kind == "sink" else "set-source-port", name, port)


def set_default(kind, name):
    """Set the default sink/source and move running streams to it."""
    if kind == "sink":
        pactl("set-default-sink", name)
        for line in pactl("list", "short", "sink-inputs").splitlines():
            stream_id = line.split()[0] if line.split() else ""
            if stream_id.isdigit():
                pactl("move-sink-input", stream_id, name)
    else:
        pactl("set-default-source", name)
        for line in pactl("list", "short", "source-outputs").splitlines():
            stream_id = line.split()[0] if line.split() else ""
            if stream_id.isdigit():
                pactl("move-source-output", stream_id, name)


def _normalize_text(value):
    return " ".join(
        (value or "").replace("\u200e", "").replace("\u200f", "").split()
    )


def _ancestor_pids(pid):
    seen = set()
    while pid and pid > 1 and pid not in seen:
        seen.add(pid)
        yield pid
        try:
            data = Path(f"/proc/{pid}/stat").read_text()
            pid = int(data.rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break


def mpris_now_playing():
    """Map process ids and player names to the track shown by MPRIS players."""
    by_pid = {}
    by_name = {}
    try:
        import gi

        gi.require_version("Playerctl", "2.0")
        from gi.repository import Playerctl
    except Exception:
        return {}, {}

    def keep(table, key, rank, track):
        if key not in table or rank < table[key][0]:
            table[key] = (rank, track)

    try:
        player_names = list(Playerctl.PlayerManager().props.player_names)
    except Exception:
        return {}, {}

    for name in player_names:
        try:
            player = Playerctl.Player.new_from_name(name)
            title = _normalize_text(player.get_title())
            artist = _normalize_text(player.get_artist())
        except Exception:
            continue
        if not title and not artist:
            continue
        player_name = player.props.player_name or ""
        instance = player.props.player_instance or ""
        try:
            playing = (
                player.props.playback_status == Playerctl.PlaybackStatus.PLAYING
            )
        except Exception:
            playing = False
        instance_pid = 0
        if ".instance" in instance:
            tail = instance.rsplit(".instance", 1)[1]
            if tail.isdigit():
                instance_pid = int(tail)
        kde_pid = 0
        try:
            metadata = player.props.metadata.unpack()
            if isinstance(metadata, dict):
                raw_pid = metadata.get("kde:pid")
                if isinstance(raw_pid, int):
                    kde_pid = raw_pid
                elif isinstance(raw_pid, str) and raw_pid.isdigit():
                    kde_pid = int(raw_pid)
        except Exception:
            pass
        track = f"{artist} · {title}" if artist and title else (title or artist)
        generic = not title or (
            not artist
            and title.casefold()
            in (
                "apple music - web player",
                "apple music – web player",
                "spotify - web player",
                "spotify – web player",
            )
        )
        rank = (
            0 if playing else 1,
            generic,
            not bool(artist),
            player_name == "plasma-browser-integration",
        )
        for pid in {instance_pid, kde_pid}:
            if pid > 1:
                keep(by_pid, pid, rank, track)
        if player_name and player_name != "plasma-browser-integration":
            keep(by_name, player_name.lower(), rank, track)
    return (
        {pid: item[1] for pid, item in by_pid.items()},
        {name: item[1] for name, item in by_name.items()},
    )


def now_playing_for(app, by_pid, by_name):
    for pid in _ancestor_pids(int(app.get("pid") or 0)):
        if pid in by_pid:
            return by_pid[pid]
    for key in (
        (app.get("binary") or "").lower(),
        (app.get("name") or "").lower(),
    ):
        if key and key in by_name:
            return by_name[key]
    return ""


def attach_now_playing(apps):
    by_pid, by_name = mpris_now_playing()
    counts = {}
    for app in apps:
        app["now_playing"] = now_playing_for(app, by_pid, by_name)
    for app in apps:
        if app["now_playing"]:
            key = (app["name"].strip().casefold(), app["now_playing"])
            counts[key] = counts.get(key, 0) + 1
    # Several streams often share one browser audio process (and one MPRIS
    # player), so there is no safe one-to-one track match. Do not repeat the
    # same title on every row.
    for app in apps:
        if app["now_playing"]:
            key = (app["name"].strip().casefold(), app["now_playing"])
            if counts[key] > 1:
                app["now_playing"] = ""
    return apps


def get_state():
    info = pactl("info")
    sink_name = ""
    source_name = ""
    for line in info.splitlines():
        if line.startswith("Default Sink:"):
            sink_name = line.split(":", 1)[1].strip()
        elif line.startswith("Default Source:"):
            source_name = line.split(":", 1)[1].strip()

    def description(devices, name):
        for device_name, device_description, _port, _ports in devices:
            if device_name == name:
                return device_description
        return name or "Unknown device"

    def ports_of(devices, name):
        for device_name, _desc, _port, ports in devices:
            if device_name == name:
                return ports
        return []

    sinks = list_devices("sinks")
    sources = list_devices("sources")
    apps = attach_now_playing(
        list_streams("sink-input") + list_streams("source-output")
    )
    sink_names = device_names_by_index("sinks")
    source_names = device_names_by_index("sources")
    for app in apps:
        playback = app["kind"] == "sink-input"
        devices = sinks if playback else sources
        names = sink_names if playback else source_names
        app["device_name"] = names.get(app.get("device_index") or -1, "")
        app["device_description"] = next(
            (
                desc
                for name, desc, _port, _ports in devices
                if name == app["device_name"]
            ),
            app["device_name"],
        )
    return {
        "sink": sink_name,
        "source": source_name,
        "sink_description": description(sinks, sink_name),
        "source_description": description(sources, source_name),
        "sinks": sinks,
        "sources": sources,
        "sink_ports": ports_of(sinks, sink_name),
        "source_ports": ports_of(sources, source_name),
        "sink_volume": parse_percent(pactl("get-sink-volume", "@DEFAULT_SINK@")),
        "source_volume": parse_percent(pactl("get-source-volume", "@DEFAULT_SOURCE@")),
        "sink_muted": pactl("get-sink-mute", "@DEFAULT_SINK@").strip().endswith("yes"),
        "source_muted": pactl("get-source-mute", "@DEFAULT_SOURCE@").strip().endswith("yes"),
        "apps": apps,
    }


def popup():
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, Gdk, GLib, GtkLayerShell, Pango

    try:
        PIDFILE.write_text(str(os.getpid()))
    except OSError:
        pass

    state = get_state()
    guard = {"updating": False, "dragging": False}

    window = Gtk.Window()
    window.set_name("violet-volume")
    window.set_app_paintable(True)
    window.set_visual(window.get_screen().get_rgba_visual())
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "violet-volume")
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
    content.set_name("volume-content")
    content.set_size_request(372, -1)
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

    def section_title(text):
        label = Gtk.Label(xalign=0)
        label.set_text(text)
        label.set_name("volume-section")
        return label

    def mute_icon(volume, muted, source=False):
        if source:
            return "󰍭" if muted else "󰍬"
        if muted:
            return "󰝟"
        return "󰕿" if volume <= 33 else "󰖀" if volume <= 66 else "󰕾"

    def current_port(devices, current):
        for device_name, _desc, port, _ports in devices:
            if device_name == current:
                return port
        return ""

    def make_section(kind):
        """Compact default-device card with a volume slider and device menu."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.set_name("volume-card")

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mute_button = Gtk.Button()
        mute_button.set_name("volume-mute")
        mute_button.set_valign(Gtk.Align.CENTER)
        slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        slider.set_draw_value(False)
        slider.set_hexpand(True)
        percent_label = Gtk.Label(xalign=1)
        percent_label.set_name("volume-percent")
        percent_label.set_size_request(42, -1)
        controls.pack_start(mute_button, False, False, 0)
        controls.pack_start(slider, True, True, 0)
        controls.pack_start(percent_label, False, False, 0)

        selector = Gtk.MenuButton()
        selector.set_name("volume-device-button")
        selector.set_hexpand(True)
        selector.set_tooltip_text(
            "Change output device" if kind == "sink" else "Change input device"
        )
        selector_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        selector_icon = Gtk.Label(xalign=0.5)
        selector_icon.set_name("volume-device-icon")
        selector_icon.set_size_request(22, -1)
        selector_name = Gtk.Label(xalign=0)
        selector_name.set_name("volume-device-name")
        selector_name.set_ellipsize(Pango.EllipsizeMode.END)
        selector_name.set_hexpand(True)
        chevron = Gtk.Label()
        chevron.set_text("󰅀")
        chevron.set_name("volume-device-chevron")
        selector_box.pack_start(selector_icon, False, False, 0)
        selector_box.pack_start(selector_name, True, True, 0)
        selector_box.pack_start(chevron, False, False, 0)
        selector.add(selector_box)

        popover = Gtk.Popover()
        popover.set_position(Gtk.PositionType.BOTTOM)
        popover.get_style_context().add_class("volume-popover")
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        menu.set_name("volume-menu")
        popover.add(menu)
        selector.set_popover(popover)

        ports_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        ports_box.set_halign(Gtk.Align.START)
        ports_box.set_no_show_all(True)

        level = Gtk.ProgressBar()
        level.set_name("volume-level")
        level.set_fraction(0)

        card.pack_start(controls, False, False, 0)
        if kind == "source":
            card.pack_start(level, False, False, 0)
        card.pack_start(selector, False, False, 0)
        card.pack_start(ports_box, False, False, 0)

        master = "@DEFAULT_SINK@" if kind == "sink" else "@DEFAULT_SOURCE@"
        set_volume = "set-sink-volume" if kind == "sink" else "set-source-volume"
        toggle_mute = "set-sink-mute" if kind == "sink" else "set-source-mute"

        def on_mute(_button):
            pactl(toggle_mute, master, "toggle")
            refresh()

        def on_value_changed(scale):
            if guard["updating"]:
                return
            value = int(scale.get_value())
            percent_label.set_text(f"{value}%")
            pactl(set_volume, master, f"{value}%")

        def on_release(_widget, _event):
            guard["dragging"] = False
            refresh()
            return False

        mute_button.connect("clicked", on_mute)
        slider.connect("value-changed", on_value_changed)
        slider.connect(
            "button-press-event",
            lambda _w, _e: guard.update(dragging=True) or False,
        )
        slider.connect("button-release-event", on_release)

        return {
            "card": card,
            "mute": mute_button,
            "slider": slider,
            "percent": percent_label,
            "selector": selector,
            "selector_icon": selector_icon,
            "selector_name": selector_name,
            "popover": popover,
            "menu": menu,
            "ports": ports_box,
            "level": level,
            "menu_signature": None,
        }

    sections = {"sink": make_section("sink"), "source": make_section("source")}

    def rebuild_device_menu(kind, devices, default_name):
        section = sections[kind]
        signature = (
            default_name,
            tuple((name, desc, port) for name, desc, port, _ports in devices),
        )
        if section["menu_signature"] == signature:
            return
        section["menu_signature"] = signature
        menu = section["menu"]
        for child in menu.get_children():
            menu.remove(child)

        heading = Gtk.Label(xalign=0)
        heading.set_text("OUTPUT DEVICES" if kind == "sink" else "INPUT DEVICES")
        heading.set_name("volume-menu-heading")
        menu.pack_start(heading, False, False, 0)

        for device_name, description, active_port, _ports in devices:
            is_default = device_name == default_name
            button = Gtk.Button()
            button.set_name("volume-menu-row")
            if is_default:
                button.get_style_context().add_class("active")
            active_description = next(
                (desc for pname, desc, _avail in _ports if pname == active_port),
                active_port,
            )
            button.set_tooltip_text(
                " · ".join(
                    part
                    for part in (
                        "Default" if is_default else "",
                        active_description,
                    )
                    if part
                )
            )
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            icon_label = Gtk.Label(xalign=0.5)
            icon_label.set_text(device_icon(kind, device_name, description, active_port))
            icon_label.set_name("volume-menu-icon")
            icon_label.set_size_request(22, -1)
            name_label = Gtk.Label(xalign=0)
            name_label.set_text(description)
            name_label.set_name("volume-menu-name")
            name_label.set_ellipsize(Pango.EllipsizeMode.END)
            check_label = Gtk.Label(xalign=1)
            check_label.set_text("✓" if is_default else "")
            check_label.set_name("volume-menu-check")
            inner.pack_start(icon_label, False, False, 0)
            inner.pack_start(name_label, True, True, 0)
            inner.pack_start(check_label, False, False, 0)
            button.add(inner)

            def on_choose(_button, dev=device_name, was_default=is_default):
                if not was_default:
                    set_default(kind, dev)
                    refresh()
                section["popover"].popdown()

            button.connect("clicked", on_choose)
            menu.pack_start(button, False, False, 0)
        menu.show_all()

    port_signatures = {"sink": None, "source": None}

    def rebuild_ports(kind, device_name, ports, active_port):
        box = sections[kind]["ports"]
        ports = [port for port in ports if port[2] is not False]
        box.set_visible(len(ports) > 1)
        signature = (device_name, active_port, tuple(ports))
        if port_signatures[kind] == signature:
            return
        port_signatures[kind] = signature
        for child in box.get_children():
            box.remove(child)
        if len(ports) < 2 or not device_name:
            return
        for port_name, port_description, _available in ports:
            button = Gtk.Button()
            button.set_name("volume-port")
            context = button.get_style_context()
            if port_name == active_port:
                context.add_class("active")
            button.set_tooltip_text(port_name)
            label = Gtk.Label(xalign=0)
            label.set_name("volume-port-label")
            label.set_text(
                f"{device_icon(kind, port_name, port_description)}"
                f"  {port_description or port_name}"
            )
            button.add(label)

            def on_port(_button, p=port_name, a=active_port, dev=device_name, k=kind):
                if p != a:
                    set_port(k, dev, p)
                    refresh()

            button.connect("clicked", on_port)
            box.pack_start(button, False, False, 0)
        # box has no_show_all set, so show each button (and its label) explicitly.
        for child in box.get_children():
            child.show_all()

    def desktop_icon_name(candidates):
        try:
            try:
                from gi.repository import GioUnix as GioDesktop
            except ImportError:
                from gi.repository import Gio as GioDesktop
            desktop_class = GioDesktop.DesktopAppInfo
        except (ImportError, AttributeError):
            return ""
        for candidate in candidates:
            if not candidate:
                continue
            desktop_id = candidate if candidate.endswith(".desktop") else candidate + ".desktop"
            try:
                info = desktop_class.new(desktop_id)
                if info is not None:
                    icon = info.get_icon()
                    name = icon.to_string() if icon is not None else ""
                    if name:
                        return name
            except Exception:
                continue
        return ""

    def themed_app_icon(app):
        theme = Gtk.IconTheme.get_default()
        normalized = re.sub(r"[^a-z0-9]+", "-", app["name"].lower()).strip("-")
        candidates = []
        if app["icon"]:
            candidates.append(app["icon"])
        if app["binary"]:
            candidates.extend((app["binary"], app["binary"].lower()))
        if normalized:
            candidates.extend((normalized, f"{normalized}-browser"))
        desktop_icon = desktop_icon_name(candidates)
        if desktop_icon:
            candidates.insert(0, desktop_icon)
        for candidate in candidates:
            if candidate and theme.has_icon(candidate):
                image = Gtk.Image.new_from_icon_name(candidate, Gtk.IconSize.BUTTON)
                image.set_pixel_size(18)
                image.set_name("volume-app-image")
                image.set_size_request(24, -1)
                image.set_halign(Gtk.Align.CENTER)
                return image
        label = Gtk.Label(xalign=0.5)
        label.set_text("󰍬" if app["kind"] == "source-output" else "󰝚")
        label.set_name("volume-app-icon")
        label.set_size_request(24, -1)
        return label

    def make_app_row(app):
        row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        row.set_name("volume-app")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = themed_app_icon(app)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        name_label = Gtk.Label(xalign=0)
        name_label.set_text(app["name"])
        name_label.set_name("volume-app-name")
        name_label.set_ellipsize(Pango.EllipsizeMode.END)
        text.pack_start(name_label, False, False, 0)
        subtitle = app["now_playing"] or app["media"]
        if subtitle:
            media_label = Gtk.Label(xalign=0)
            media_label.set_text(subtitle)
            media_label.set_name("volume-app-media")
            media_label.set_ellipsize(Pango.EllipsizeMode.END)
            text.pack_start(media_label, False, False, 0)
        if app["now_playing"]:
            row.set_tooltip_text(f"{app['name']}\n{app['now_playing']}")
        percent_label = Gtk.Label(xalign=1)
        percent_label.set_name("volume-app-percent")
        percent_label.set_size_request(42, -1)
        mute_button = Gtk.Button()
        mute_button.set_name("volume-mute")
        mute_button.set_valign(Gtk.Align.CENTER)
        top.pack_start(icon, False, False, 0)
        top.pack_start(text, True, True, 0)
        top.pack_start(percent_label, False, False, 0)
        top.pack_start(mute_button, False, False, 0)

        slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        slider.set_draw_value(False)
        slider.set_hexpand(True)
        slider.set_margin_start(32)
        row.pack_start(top, False, False, 0)
        row.pack_start(slider, False, False, 0)

        spec = STREAMS[app["kind"]]
        stream_id = str(app["id"])

        device_button = Gtk.MenuButton()
        device_button.set_name("volume-app-device")
        device_button.set_halign(Gtk.Align.START)
        device_button.set_margin_start(32)
        device_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        device_icon_label = Gtk.Label(xalign=0.5)
        device_icon_label.set_name("volume-app-device-icon")
        device_name_label = Gtk.Label(xalign=0)
        device_name_label.set_name("volume-app-device-name")
        device_name_label.set_ellipsize(Pango.EllipsizeMode.END)
        device_name_label.set_max_width_chars(24)
        device_chevron = Gtk.Label()
        device_chevron.set_text("󰅀")
        device_chevron.set_name("volume-app-device-chevron")
        device_box.pack_start(device_icon_label, False, False, 0)
        device_box.pack_start(device_name_label, True, True, 0)
        device_box.pack_start(device_chevron, False, False, 0)
        device_button.add(device_box)
        device_popover = Gtk.Popover()
        device_popover.set_position(Gtk.PositionType.BOTTOM)
        device_popover.get_style_context().add_class("volume-popover")
        device_menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        device_menu.set_name("volume-menu")
        device_popover.add(device_menu)
        device_button.set_popover(device_popover)
        row.pack_start(device_button, False, False, 0)

        def fill_device_menu(*_args):
            for child in device_menu.get_children():
                device_menu.remove(child)
            stream_kind = "sink" if app["kind"] == "sink-input" else "source"
            current_name = ""
            for item in state["apps"]:
                if item["key"] == app["key"]:
                    current_name = item.get("device_name") or ""
                    break
            heading = Gtk.Label(xalign=0)
            heading.set_text("OUTPUT DEVICES" if stream_kind == "sink" else "INPUT DEVICES")
            heading.set_name("volume-menu-heading")
            device_menu.pack_start(heading, False, False, 0)
            for dev_name, description, active_port, _ports in state[f"{stream_kind}s"]:
                is_current = dev_name == current_name
                button = Gtk.Button()
                button.set_name("volume-menu-row")
                if is_current:
                    button.get_style_context().add_class("active")
                inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                icon_label = Gtk.Label(xalign=0.5)
                icon_label.set_text(device_icon(stream_kind, dev_name, description, active_port))
                icon_label.set_name("volume-menu-icon")
                icon_label.set_size_request(22, -1)
                name_label = Gtk.Label(xalign=0)
                name_label.set_text(description)
                name_label.set_name("volume-menu-name")
                name_label.set_ellipsize(Pango.EllipsizeMode.END)
                check_label = Gtk.Label(xalign=1)
                check_label.set_text("✓" if is_current else "")
                check_label.set_name("volume-menu-check")
                inner.pack_start(icon_label, False, False, 0)
                inner.pack_start(name_label, True, True, 0)
                inner.pack_start(check_label, False, False, 0)
                button.add(inner)

                def on_choose(_button, dev=dev_name, was_current=is_current):
                    if not was_current:
                        pactl(spec["move"], stream_id, dev)
                        refresh()
                    device_popover.popdown()

                button.connect("clicked", on_choose)
                device_menu.pack_start(button, False, False, 0)
            device_menu.show_all()

        device_popover.connect("show", fill_device_menu)

        def on_mute(_button):
            pactl(spec["mute"], stream_id, "toggle")
            refresh()

        def on_value_changed(scale):
            if guard["updating"]:
                return
            value = int(scale.get_value())
            percent_label.set_text(f"{value}%")
            pactl(spec["volume"], stream_id, f"{value}%")

        def on_release(_widget, _event):
            guard["dragging"] = False
            refresh()
            return False

        mute_button.connect("clicked", on_mute)
        slider.connect("value-changed", on_value_changed)
        slider.connect(
            "button-press-event",
            lambda _w, _e: guard.update(dragging=True) or False,
        )
        slider.connect("button-release-event", on_release)

        return {
            "row": row,
            "mute": mute_button,
            "slider": slider,
            "percent": percent_label,
            "device": device_button,
            "device_icon": device_icon_label,
            "device_name": device_name_label,
        }

    meter = {"proc": None, "watch": None, "decay": None, "level": 0.0}

    def set_level(percent):
        meter["level"] = percent
        sections["source"]["level"].set_fraction(max(0.0, min(1.0, percent / 100)))

    def meter_decay():
        if meter["proc"] is None:
            return False
        set_level(meter["level"] * 0.85)
        return True

    def meter_readable(fd, condition):
        if hasattr(fd, "fileno"):
            fd = fd.fileno()
        if condition & (GLib.IO_HUP | GLib.IO_ERR):
            meter["watch"] = None
            return False
        try:
            chunk = os.read(fd, 3200)
        except OSError:
            meter["watch"] = None
            return False
        if not chunk:
            meter["watch"] = None
            return False
        samples = array.array("h")
        samples.frombytes(chunk[: len(chunk) // 2 * 2])
        peak = max((abs(value) for value in samples), default=0) * 100 / 32768
        if peak > meter["level"]:
            set_level(peak)
        return True

    def stop_meter():
        if meter["watch"] is not None:
            GLib.source_remove(meter["watch"])
            meter["watch"] = None
        if meter["decay"] is not None:
            GLib.source_remove(meter["decay"])
            meter["decay"] = None
        proc, meter["proc"] = meter["proc"], None
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()
            try:
                proc.stdout.close()
            except OSError:
                pass
        set_level(0)

    def start_meter():
        if meter["proc"] is not None:
            return
        try:
            proc = subprocess.Popen(
                [
                    "parec", "-n", METER_NAME,
                    "--device=@DEFAULT_SOURCE@",
                    "--format=s16le", "--rate=8000", "--channels=1",
                    "--latency-msec=50",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return
        meter["proc"] = proc
        meter["watch"] = GLib.io_add_watch(
            proc.stdout,
            GLib.PRIORITY_DEFAULT,
            GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
            meter_readable,
        )
        meter["decay"] = GLib.timeout_add(100, meter_decay)

    app_widgets = {}
    app_signature = None

    def rebuild_apps(apps):
        nonlocal app_signature
        signature = tuple(
            (
                app["key"],
                app["name"],
                app["media"],
                app["icon"],
                app["binary"],
                app["now_playing"],
            )
            for app in apps
        )
        if signature == app_signature:
            return
        app_signature = signature
        for child in apps_list.get_children():
            apps_list.remove(child)
        app_widgets.clear()
        for app in apps:
            widgets = make_app_row(app)
            app_widgets[app["key"]] = widgets
            apps_list.pack_start(widgets["row"], False, False, 0)
        apps_list.show_all()
        apps_scroll.set_visible(bool(apps))
        apps_empty.set_visible(not apps)

    def apply_state(new_state):
        guard["updating"] = True
        try:
            for kind, prefix in (("sink", "sink"), ("source", "source")):
                section = sections[kind]
                devices = new_state[f"{prefix}s"]
                default_name = new_state[prefix]
                description = new_state[f"{prefix}_description"]
                active_port = current_port(devices, default_name)
                section["selector_icon"].set_text(
                    device_icon(kind, default_name, description, active_port)
                )
                section["selector_name"].set_text(description)
                section["slider"].set_value(new_state[f"{prefix}_volume"])
                section["percent"].set_text(f"{new_state[f'{prefix}_volume']}%")
                section["mute"].set_label(
                    mute_icon(
                        new_state[f"{prefix}_volume"],
                        new_state[f"{prefix}_muted"],
                        source=(kind == "source"),
                    )
                )
                context = section["mute"].get_style_context()
                if new_state[f"{prefix}_muted"]:
                    context.add_class("muted")
                else:
                    context.remove_class("muted")
                rebuild_ports(
                    kind,
                    default_name,
                    new_state[f"{prefix}_ports"],
                    active_port,
                )
                rebuild_device_menu(kind, devices, default_name)

            rebuild_apps(new_state["apps"])
            for app in new_state["apps"]:
                widgets = app_widgets.get(app["key"])
                if widgets is None:
                    continue
                widgets["slider"].set_value(app["volume"])
                widgets["percent"].set_text(f"{app['volume']}%")
                widgets["mute"].set_label(
                    mute_icon(app["volume"], app["muted"], source=(app["kind"] == "source-output"))
                )
                stream_kind = "sink" if app["kind"] == "sink-input" else "source"
                widgets["device"].set_visible(bool(app.get("device_name")))
                widgets["device_icon"].set_text(
                    device_icon(
                        stream_kind,
                        app.get("device_name", ""),
                        app.get("device_description", ""),
                    )
                )
                widgets["device_name"].set_text(
                    app.get("device_description") or app.get("device_name") or ""
                )
                context = widgets["mute"].get_style_context()
                if app["muted"]:
                    context.add_class("muted")
                else:
                    context.remove_class("muted")
        finally:
            guard["updating"] = False

    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    title_label = Gtk.Label(xalign=0)
    title_label.set_text("Volume")
    title_label.set_name("volume-title")
    close_button = Gtk.Button(label="✕")
    close_button.set_name("volume-nav")
    close_button.set_valign(Gtk.Align.CENTER)
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(title_label, True, True, 0)
    header.pack_start(close_button, False, False, 0)
    content.pack_start(header, False, False, 0)

    def section_block(label_text, widget):
        block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        block.pack_start(section_title(label_text), False, False, 0)
        block.pack_start(widget, False, False, 0)
        return block

    content.pack_start(section_block("OUTPUT", sections["sink"]["card"]), False, False, 0)

    apps_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    apps_scroll = Gtk.ScrolledWindow()
    apps_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    apps_scroll.set_propagate_natural_height(True)
    apps_scroll.set_max_content_height(260)
    apps_scroll.set_shadow_type(Gtk.ShadowType.NONE)
    apps_scroll.set_overlay_scrolling(True)
    apps_scroll.add(apps_list)
    apps_empty = Gtk.Label(xalign=0)
    apps_empty.set_text("No applications playing audio")
    apps_empty.set_name("volume-empty")
    apps_empty.set_visible(False)
    apps_block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    apps_block.pack_start(section_title("APPLICATIONS"), False, False, 0)
    apps_block.pack_start(apps_scroll, False, False, 0)
    apps_block.pack_start(apps_empty, False, False, 0)
    content.pack_start(apps_block, False, False, 0)

    content.pack_start(section_block("INPUT", sections["source"]["card"]), False, False, 0)

    def refresh():
        nonlocal state
        state = get_state()
        apply_state(state)

    def poll():
        if not guard["dragging"]:
            refresh()
        return True

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #violet-volume { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #volume-content {
            background-image: linear-gradient(160deg, #2b1e3c, #191021);
            border: 1px solid #493455;
            border-radius: 16px;
            padding: 16px;
        }
        #volume-title { color: #ede3f5; font-size: 16px; font-weight: 700; }
        #volume-section { color: #776387; font-size: 10px; font-weight: 700; letter-spacing: 1px; }
        #volume-card {
            background: #241a30; border: 1px solid #3b2c47;
            border-radius: 12px; padding: 10px 12px;
        }
        #volume-percent, #volume-app-percent { color: #d2c1f3; font-size: 12px; }
        #volume-nav, #volume-mute {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; min-width: 28px; min-height: 28px; padding: 0;
            font-family: "Symbols Nerd Font"; font-size: 15px;
        }
        #volume-nav:hover, #volume-mute:hover { background: #362442; color: #ede3f5; }
        #volume-mute.muted { color: #ff799d; background: #36202c; }
        #volume-device-button {
            background: #1d1427; border: 1px solid #3b2c47;
            border-radius: 8px; padding: 5px 8px; min-height: 0;
        }
        #volume-device-button:hover { background: #362442; border-color: #493455; }
        #volume-device-icon, #volume-device-chevron { color: #b4a3c4; font-family: "Symbols Nerd Font"; font-size: 14px; }
        #volume-device-name { color: #d2c1f3; font-size: 12px; }
        #volume-device-button:hover #volume-device-icon,
        #volume-device-button:hover #volume-device-name,
        #volume-device-button:hover #volume-device-chevron { color: #ede3f5; }
        #volume-app {
            background: #241a30; border: 1px solid #3b2c47;
            border-radius: 10px; padding: 8px 10px;
        }
        #volume-app:hover { border-color: #493455; }
        #volume-app-icon { color: #d2c1f3; font-family: "Symbols Nerd Font"; font-size: 17px; }
        #volume-app-name { color: #ede3f5; font-size: 12px; font-weight: 600; }
        #volume-app-media { color: #776387; font-size: 11px; }
        #volume-empty { color: #776387; font-size: 12px; padding: 2px 2px 0; }
        #volume-app-device {
            background: #1d1427; border: 1px solid #3b2c47;
            border-radius: 8px; padding: 2px 8px; min-height: 0;
        }
        #volume-app-device:hover { background: #362442; border-color: #493455; }
        #volume-app-device-icon, #volume-app-device-chevron {
            color: #b4a3c4; font-family: "Symbols Nerd Font"; font-size: 12px;
        }
        #volume-app-device-name { color: #b4a3c4; font-size: 11px; }
        #volume-app-device:hover #volume-app-device-icon,
        #volume-app-device:hover #volume-app-device-name,
        #volume-app-device:hover #volume-app-device-chevron { color: #ede3f5; }
        #volume-level trough {
            background: #1d1427; border: 1px solid #3b2c47;
            border-radius: 4px; min-height: 6px;
        }
        #volume-level progress {
            background-image: linear-gradient(90deg, #cf5aff, #ff799d);
            border-radius: 4px; min-height: 6px;
        }
        #volume-port {
            background: transparent; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 999px; padding: 2px 9px; min-height: 0; font-size: 11px;
        }
        #volume-port:hover { background: #362442; }
        #volume-port.active { color: #cf5aff; border-color: #cf5aff; background: #362442; }
        #volume-port-label { color: #b4a3c4; font-family: Inter, "Symbols Nerd Font"; font-size: 11px; }
        #volume-port:hover #volume-port-label { color: #ede3f5; }
        #volume-port.active #volume-port-label { color: #cf5aff; }
        #volume-menu { padding: 4px; }
        #volume-menu-heading { color: #776387; font-size: 10px; font-weight: 700; padding: 2px 8px 4px; letter-spacing: 1px; }
        #volume-menu-row {
            background: transparent; color: #ede3f5; border: 1px solid transparent;
            border-radius: 8px; min-height: 30px; padding: 2px 8px;
        }
        #volume-menu-row:hover { background: #362442; }
        #volume-menu-row.active { background: #362442; }
        #volume-menu-icon { color: #d2c1f3; font-family: "Symbols Nerd Font"; font-size: 14px; }
        #volume-menu-name { color: #ede3f5; font-size: 12px; }
        #volume-menu-check { color: #cf5aff; font-size: 12px; }
        #volume-menu-row.active #volume-menu-icon,
        #volume-menu-row.active #volume-menu-name { color: #cf5aff; }
        popover.volume-popover {
            background-color: #241a30; border: 1px solid #493455;
            border-radius: 10px;
        }
        #violet-volume scale trough { background: #1d1427; border: 1px solid #3b2c47; border-radius: 8px; min-height: 6px; }
        #violet-volume scale highlight { background: #cf5aff; border-radius: 8px; }
        #violet-volume scale slider { background: #ede3f5; border: none; border-radius: 8px; min-width: 14px; min-height: 14px; }
        #violet-volume scrolledwindow, #violet-volume viewport { background: transparent; border: none; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    window.show_all()
    apply_state(state)  # after show_all so visibility choices (ports, apps) stick
    start_meter()
    GLib.timeout_add(1000, poll)
    Gtk.main()
    stop_meter()
    try:
        if PIDFILE.read_text().strip() == str(os.getpid()):
            PIDFILE.unlink(missing_ok=True)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["popup"]:
        raise SystemExit(popup())
    raise SystemExit(toggle())
