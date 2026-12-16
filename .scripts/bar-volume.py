#!/usr/bin/env python3
"""Waybar volume popup: default-device sliders with a device picker.

Invoked from the pulseaudio module's on-click. Run without arguments it
toggles: if the popup is already open it closes, otherwise it opens.
Sliders and mute buttons control the current default sink/source. Below
each slider, every sink/source is listed as a button that makes it the
default device. When the default device offers several ports (e.g.
speakers vs headphones on one card, which PipeWire reports as a single
device), its ports are listed between the slider and the device list so one
can be selected explicitly instead of relying on jack detection.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-volume.pid"
WEATHER_PIDFILE = RUNTIME / "violet-weather.pid"
WIFI_PIDFILE = RUNTIME / "violet-wifi.pid"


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

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    content.set_name("volume-content")
    content.set_size_request(360, -1)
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

    def section_title(text):
        label = Gtk.Label(xalign=0)
        label.set_text(text)
        label.set_name("volume-section")
        return label

    def make_row(kind):
        """Default-device slider row for one kind ('sink' or 'source')."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        name_label = Gtk.Label(xalign=0)
        name_label.set_name("volume-device")
        name_label.set_line_wrap(True)
        mute_button = Gtk.Button()
        mute_button.set_name("volume-mute")
        slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        slider.set_draw_value(False)
        slider.set_size_request(220, -1)
        percent_label = Gtk.Label(xalign=1)
        percent_label.set_name("volume-percent")
        percent_label.set_size_request(48, -1)

        master = "@DEFAULT_SINK@" if kind == "sink" else "@DEFAULT_SOURCE@"
        set_volume = "set-sink-volume" if kind == "sink" else "set-source-volume"
        toggle_mute = "set-sink-mute" if kind == "sink" else "set-source-mute"

        def on_mute(_button):
            pactl(toggle_mute, master, "toggle")
            refresh()

        def on_value_changed(scale):
            if guard["updating"]:
                return
            pactl(set_volume, master, f"{int(scale.get_value())}%")

        mute_button.connect("clicked", on_mute)
        slider.connect("value-changed", on_value_changed)
        slider.connect(
            "button-press-event",
            lambda _w, _e: guard.update(dragging=True) or False,
        )
        slider.connect(
            "button-release-event",
            lambda _w, _e: guard.update(dragging=False) or False,
        )

        ports_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        ports_box.set_no_show_all(True)  # visibility managed by rebuild_ports
        devices_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        devices_box.set_no_show_all(True)  # visibility managed by rebuild_devices
        devices_box.set_margin_top(4)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.pack_start(mute_button, False, False, 0)
        row.pack_start(slider, True, True, 0)
        row.pack_start(percent_label, False, False, 0)
        box.pack_start(name_label, False, False, 0)
        box.pack_start(row, False, False, 0)
        box.pack_start(ports_box, False, False, 0)
        box.pack_start(devices_box, False, False, 0)
        return (
            box, name_label, mute_button, slider, percent_label,
            ports_box, devices_box,
        )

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

    content.pack_start(section_title("OUTPUT"), False, False, 0)
    sink_box, sink_name, sink_mute, sink_slider, sink_percent, sink_ports_box, sink_devices_box = make_row("sink")
    content.pack_start(sink_box, False, False, 0)

    content.pack_start(section_title("INPUT"), False, False, 0)
    source_box, source_name, source_mute, source_slider, source_percent, source_ports_box, source_devices_box = make_row("source")
    content.pack_start(source_box, False, False, 0)

    def sink_mute_icon(volume, muted):
        # Same level glyphs as hypr-osd.py.
        if muted:
            return "󰝟"
        return "󰕿" if volume <= 33 else "󰖀" if volume <= 66 else "󰕾"

    def current_port(devices, current):
        for device_name, _desc, port, _ports in devices:
            if device_name == current:
                return port
        return ""

    # Port buttons are rebuilt only when the device, its ports, their
    # availability, or the active port changes (jack events show up here);
    # rebuilding on every poll would flicker under the pointer.
    port_signatures = {"sink": None, "source": None}
    ports_boxes = {"sink": sink_ports_box, "source": source_ports_box}

    def rebuild_ports(kind, device_name, ports, active_port):
        box = ports_boxes[kind]
        box.set_visible(len(ports) > 1)
        signature = (device_name, active_port, tuple(ports))
        if port_signatures[kind] == signature:
            return
        port_signatures[kind] = signature
        for child in box.get_children():
            box.remove(child)
        if len(ports) < 2 or not device_name:
            return
        for port_name, port_description, available in ports:
            button = Gtk.Button()
            button.set_name("volume-port")
            context = button.get_style_context()
            if port_name == active_port:
                context.add_class("active")
            if available is False:
                context.add_class("unavailable")
            button.set_tooltip_text(
                port_name + (" (not available)" if available is False else "")
            )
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
        # box has no_show_all set, so show_all on it would not recurse to the
        # buttons; show each button (and its label) explicitly.
        for child in box.get_children():
            child.show_all()

    # Every sink/source at once, each row setting it as the default device
    # (instead of cycling with a toggle button). Rebuilt only on changes,
    # like the port rows above.
    device_signatures = {"sink": None, "source": None}
    devices_boxes = {"sink": sink_devices_box, "source": source_devices_box}

    def rebuild_devices(kind, devices, default_name):
        box = devices_boxes[kind]
        box.set_visible(bool(devices))
        signature = (
            default_name,
            tuple((name, desc, port, tuple(ports)) for name, desc, port, ports in devices),
        )
        if device_signatures[kind] == signature:
            return
        device_signatures[kind] = signature
        for child in box.get_children():
            box.remove(child)
        for device_name, description, active_port, ports in devices:
            is_default = device_name == default_name
            button = Gtk.Button()
            button.set_name("volume-device-row")
            if is_default:
                button.get_style_context().add_class("active")
            active_description = next(
                (desc for pname, desc, _avail in ports if pname == active_port),
                active_port,
            )
            button.set_tooltip_text(
                " · ".join(
                    part
                    for part in (
                        "Default" if is_default else "Set as default",
                        active_description,
                    )
                    if part
                )
            )
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            icon_label = Gtk.Label(xalign=0.5)
            icon_label.set_text(device_icon(kind, device_name, description, active_port))
            icon_label.set_name("volume-device-icon")
            icon_label.set_size_request(24, -1)
            name_label = Gtk.Label(xalign=0)
            name_label.set_text(description)
            name_label.set_name("volume-device-name")
            name_label.set_ellipsize(Pango.EllipsizeMode.END)
            meta_label = Gtk.Label(xalign=1)
            meta_label.set_text("Default" if is_default else "Set default")
            meta_label.set_name("volume-device-meta")
            inner.pack_start(icon_label, False, False, 0)
            inner.pack_start(name_label, True, True, 0)
            inner.pack_start(meta_label, False, False, 0)
            button.add(inner)

            def on_set_default(_button, dev=device_name, was_default=is_default):
                if not was_default:
                    set_default(kind, dev)
                    refresh()

            button.connect("clicked", on_set_default)
            box.pack_start(button, False, False, 0)
        for child in box.get_children():
            child.show_all()

    def apply_state(new_state):
        guard["updating"] = True
        try:
            sink_name.set_text(
                f"{device_icon('sink', new_state['sink'], new_state['sink_description'], current_port(new_state['sinks'], new_state['sink']))}"
                f"  {new_state['sink_description']} · default"
            )
            source_name.set_text(
                f"{device_icon('source', new_state['source'], new_state['source_description'], current_port(new_state['sources'], new_state['source']))}"
                f"  {new_state['source_description']} · default"
            )
            sink_slider.set_value(new_state["sink_volume"])
            source_slider.set_value(new_state["source_volume"])
            sink_percent.set_text(f"{new_state['sink_volume']}%")
            source_percent.set_text(f"{new_state['source_volume']}%")
            sink_mute.set_label(
                sink_mute_icon(new_state["sink_volume"], new_state["sink_muted"])
            )
            source_mute.set_label("󰍭" if new_state["source_muted"] else "󰍬")
            for button, muted in (
                (sink_mute, new_state["sink_muted"]),
                (source_mute, new_state["source_muted"]),
            ):
                context = button.get_style_context()
                if muted:
                    context.add_class("muted")
                else:
                    context.remove_class("muted")
            rebuild_ports(
                "sink",
                new_state["sink"],
                new_state["sink_ports"],
                current_port(new_state["sinks"], new_state["sink"]),
            )
            rebuild_ports(
                "source",
                new_state["source"],
                new_state["source_ports"],
                current_port(new_state["sources"], new_state["source"]),
            )
            rebuild_devices("sink", new_state["sinks"], new_state["sink"])
            rebuild_devices("source", new_state["sources"], new_state["source"])
        finally:
            guard["updating"] = False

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
            background: rgb(36, 26, 48);
            border: 1px solid #493455;
            border-radius: 14px;
            padding: 16px 18px;
        }
        #volume-title { color: #ede3f5; font-size: 16px; font-weight: 700; }
        #volume-section { color: #776387; font-size: 11px; font-weight: 700; margin-top: 4px; }
        #volume-device { color: #ede3f5; font-size: 13px; }
        #volume-percent { color: #d2c1f3; font-size: 13px; }
        #volume-nav, #volume-mute {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; min-width: 28px; min-height: 28px; padding: 0;
            font-family: "Symbols Nerd Font"; font-size: 15px;
        }
        #volume-nav:hover, #volume-mute:hover { background: #362442; color: #ede3f5; }
        #volume-mute.muted { color: #ff799d; background: #36202c; }
        #volume-device-row {
            background: transparent; color: #ede3f5; border: 1px solid transparent;
            border-radius: 8px; min-height: 34px; padding: 2px 8px;
        }
        #volume-device-row:hover { background: #362442; }
        #volume-device-row.active { background: #362442; border-color: #cf5aff; }
        #volume-device-icon { color: #d2c1f3; font-size: 15px; font-family: "Symbols Nerd Font"; }
        #volume-device-name { color: #ede3f5; font-size: 13px; }
        #volume-device-meta { color: #776387; font-size: 12px; }
        #volume-device-row:hover #volume-device-meta { color: #ede3f5; }
        #volume-device-row.active #volume-device-icon { color: #cf5aff; }
        #volume-device-row.active #volume-device-name { color: #cf5aff; font-weight: 700; }
        #volume-device-row.active #volume-device-meta { color: #cf5aff; }
        #volume-port {
            background: transparent; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; padding: 4px 8px; font-size: 12px;
        }
        #volume-port:hover { background: #362442; }
        #volume-port.unavailable { color: #776387; }
        #volume-port.active { color: #cf5aff; border-color: #cf5aff; background: #362442; }
        #volume-port-label { color: #b4a3c4; font-family: Inter, "Symbols Nerd Font"; font-size: 12px; }
        #volume-port:hover #volume-port-label { color: #ede3f5; }
        #volume-port.unavailable #volume-port-label { color: #776387; }
        #volume-port.active #volume-port-label { color: #cf5aff; }
        #volume-port.unavailable:hover #volume-port-label { color: #ede3f5; }
        #violet-volume scale trough { background: #241a30; border: 1px solid #493455; border-radius: 8px; min-height: 6px; }
        #violet-volume scale highlight { background: #cf5aff; border-radius: 8px; }
        #violet-volume scale slider { background: #ede3f5; border: none; border-radius: 8px; min-width: 14px; min-height: 14px; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    window.show_all()
    apply_state(state)  # after show_all so visibility choices (ports) stick
    GLib.timeout_add(1000, poll)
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
