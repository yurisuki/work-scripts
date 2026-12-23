#!/usr/bin/env python3
"""Waybar Wi-Fi popup: current connection, nearby networks, connect/disconnect.

Invoked from the network module's on-click. Run without arguments it toggles:
if the popup is already open it closes, otherwise it opens detached. Opens
instantly from NetworkManager's cached scan, then rescans in a background
thread (same pattern as the weather popup). Saved and open networks connect
on click; a new secured network asks for its password inline. The bookmark
button in the header opens a separate saved-networks view listing every
saved connection (also out of range ones) with actions to connect, show
its QR code, or remove it.
"""
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
PIDFILE = RUNTIME / "violet-wifi.pid"
WEATHER_PIDFILE = RUNTIME / "violet-weather.pid"
VOLUME_PIDFILE = RUNTIME / "violet-volume.pid"

SIGNAL_ICONS = ["󰤟", "󰤢", "󰤥", "󰤨"]  # same tiers as Waybar's network module
_SAVED_CACHE = None  # (timestamp, {ssid: {"name": ..., "uuid": ...}})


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
    old = _popup_pid(PIDFILE, b"bar-wifi")
    if old is not None:
        _kill(old)
        return 0
    for pidfile, marker in (
        (VOLUME_PIDFILE, b"bar-volume"),
        (WEATHER_PIDFILE, b"bar-weather-popup"),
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


def _run_nmcli(*args, timeout=5):
    """CompletedProcess for nmcli (LC_ALL=C), or None when it cannot run."""
    try:
        return subprocess.run(
            ["nmcli", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "LC_ALL": "C"},
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def nmcli(*args, timeout=5):
    proc = _run_nmcli(*args, timeout=timeout)
    return proc.stdout if proc is not None else ""


def op_result(proc):
    """(ok, one-line error) from an nmcli result, for the status label."""
    if proc is None:
        return False, "nmcli unavailable"
    if proc.returncode == 0:
        return True, ""
    lines = (proc.stderr or proc.stdout or "nmcli failed").strip().splitlines()
    message = lines[0] if lines else "nmcli failed"
    if message.startswith("Error: "):
        message = message[len("Error: "):]
    return False, message[:140]


def split_terse(line):
    """Split one nmcli -t line on unescaped colons, unescaping \\: and \\\\."""
    fields = []
    current = []
    escaped = False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields


def parse_rows(text, fields):
    """[dict] from nmcli -t tabular output with the given field names."""
    rows = []
    for line in text.splitlines():
        if not line:
            continue
        values = split_terse(line)
        values += [""] * (len(fields) - len(values))
        rows.append(dict(zip(fields, values)))
    return rows


def parse_kv(text):
    """{key: value} from nmcli -t 'device show' style output."""
    result = {}
    for line in text.splitlines():
        parts = split_terse(line)
        if len(parts) >= 2:
            result[parts[0]] = ":".join(parts[1:])
    return result


def signal_icon(signal):
    if signal is None:
        return "󰖩"
    if signal >= 75:
        return SIGNAL_ICONS[3]
    if signal >= 50:
        return SIGNAL_ICONS[2]
    if signal >= 25:
        return SIGNAL_ICONS[1]
    return SIGNAL_ICONS[0]


def _freq_mhz(freq):
    try:
        return int(str(freq).split()[0])
    except (ValueError, IndexError):
        return 0


def band_of(freq):
    """'2.4 GHz' / '5 GHz' / '6 GHz' from an nmcli FREQ value like '5220 MHz'."""
    mhz = _freq_mhz(freq)
    if mhz >= 5925:
        return "6 GHz"
    if mhz >= 4900:
        return "5 GHz"
    if mhz > 0:
        return "2.4 GHz"
    return ""


def security_label(security):
    return "Open" if security in ("", "--") else security


def dedupe_networks(rows):
    """Strongest AP per SSID (the in-use AP wins), weakest last; hidden skipped."""
    best = {}
    for row in rows:
        ssid = row["SSID"]
        if not ssid:
            continue
        try:
            signal = int(row["SIGNAL"])
        except ValueError:
            signal = 0
        network = {
            "ssid": ssid,
            "bssid": row["BSSID"],
            "signal": signal,
            "security": row["SECURITY"],
            "freq": row["FREQ"],
            "in_use": row["IN-USE"] == "*",
            "saved_name": None,
            "saved_uuid": None,
            "saved_has_secret": True,
        }
        current = best.get(ssid)
        if current is None:
            best[ssid] = network
        elif network["in_use"] and not current["in_use"]:
            best[ssid] = network
        elif not network["in_use"] and not current["in_use"]:
            if (network["signal"], _freq_mhz(network["freq"])) > (
                current["signal"], _freq_mhz(current["freq"])
            ):
                best[ssid] = network
    return sorted(best.values(), key=lambda n: (-n["signal"], n["ssid"].casefold()))


def saved_connections():
    """{ssid: {"name": ..., "uuid": ...}} for stored Wi-Fi connections (cached)."""
    global _SAVED_CACHE
    now = time.monotonic()
    if _SAVED_CACHE is not None and now - _SAVED_CACHE[0] < 10:
        return _SAVED_CACHE[1]
    saved = {}
    for connection in parse_rows(
        nmcli("-t", "-f", "NAME,UUID,TYPE", "connection", "show"),
        ["NAME", "UUID", "TYPE"],
    ):
        if connection["TYPE"] != "802-11-wireless":
            continue
        details = parse_kv(
            nmcli(
                "-t", "-f",
                "connection.uuid,802-11-wireless.ssid,"
                "802-11-wireless-security.key-mgmt,802-11-wireless-security.wep-key0,"
                "802-11-wireless-security.psk-flags,802-11-wireless-security.wep-key-flags",
                "connection", "show", connection["UUID"],
            )
        )
        ssid = details.get("802-11-wireless.ssid") or connection["NAME"]
        key_mgmt = details.get("802-11-wireless-security.key-mgmt", "")
        if key_mgmt == "wpa-psk":
            security = "WPA2"
        elif key_mgmt and key_mgmt != "none":
            security = key_mgmt.upper()
        elif details.get("802-11-wireless-security.wep-key0"):
            security = "WEP"
        else:
            security = ""
        # Secret flags: 0 = stored in the profile, 1 = agent-owned (no
        # password remembered), 2 = not required. Profiles without a stored
        # secret need a password prompt like any unsaved network.
        flags_key = (
            "802-11-wireless-security.wep-key-flags"
            if security == "WEP"
            else "802-11-wireless-security.psk-flags"
        )
        flags = details.get(flags_key, "0").split()
        has_secret = (not security) or not flags or flags[0] == "0"
        saved[ssid] = {
            "name": connection["NAME"],
            "uuid": connection["UUID"],
            "security": security,
            "has_secret": has_secret,
        }
    _SAVED_CACHE = (now, saved)
    return saved


def _qr_escape(value):
    """Escape a field value for the WIFI: QR payload format."""
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace('"', '\\"')
        .replace(":", "\\:")
    )


def wifi_qr_payload(ssid, security, password=None):
    """ZXing WIFI: payload, e.g. 'WIFI:T:WPA2;S:Home;P:secret;;'."""
    sec = (security or "").upper()
    if "WPA3" in sec:
        auth = "WPA3"
    elif "WPA2" in sec:
        auth = "WPA2"
    elif "WPA" in sec:
        auth = "WPA"
    elif "WEP" in sec:
        auth = "WEP"
    else:
        auth = "nopass"
    payload = f"WIFI:T:{auth};S:{_qr_escape(ssid)};"
    if password:
        payload += f"P:{_qr_escape(password)};"
    return payload + ";"


def _secret_args(field, uuid, privileged):
    args = ["nmcli", "-s", "-t", "-f", field, "connection", "show", uuid]
    return ["pkexec", *args] if privileged else args


def _read_secret(field, uuid, privileged):
    """(password_or_None, error) for one secret field of a connection.

    Unprivileged reads work for keyring-held secrets when a secret agent is
    running. System connections keep secrets in root-only profile files and
    NetworkManager refuses to disclose them to unprivileged callers, hence
    the pkexec fallback (polkit dialog) for those.
    """
    try:
        proc = subprocess.run(
            _secret_args(field, uuid, privileged),
            capture_output=True,
            text=True,
            timeout=120 if privileged else 10,
            env={**os.environ, "LC_ALL": "C"},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, "Timed out waiting for authentication"
    except (OSError, subprocess.SubprocessError):
        return None, "nmcli unavailable"
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        message = lines[0] if lines else "Could not read the saved password"
        if message.startswith("Error: "):
            message = message[len("Error: "):]
        return None, message[:140]
    return parse_kv(proc.stdout).get(field, "") or None, ""


def saved_password(uuid, security):
    """(ok, password_or_error) for a saved connection.

    Open networks need no password. Secured ones read the stored PSK (or
    WEP key); that may prompt to unlock the keyring or authenticate via
    polkit, so callers run this off the UI thread.
    """
    sec = (security or "").upper()
    if not sec or sec == "--":
        return True, None
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", uuid or ""):
        return False, "Invalid saved connection"
    field = (
        "802-11-wireless-security.wep-key0"
        if "WEP" in sec and "WPA" not in sec
        else "802-11-wireless-security.psk"
    )
    password, _error = _read_secret(field, uuid, privileged=False)
    if password:
        return True, password
    password, error = _read_secret(field, uuid, privileged=True)
    if password:
        return True, password
    return False, error or "Saved password not available"


def qr_png(payload):
    """PNG bytes for a QR payload from qrencode(1), or None if unavailable."""
    try:
        proc = subprocess.run(
            ["qrencode", "-o", "-", "-s", "6", "-m", "2", payload],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.startswith(b"\x89PNG"):
        return None
    return proc.stdout


def wifi_connect_args(ssid, device="", bssid="", password=None):
    args = ["device", "wifi", "connect", ssid]
    if password:
        args += ["password", password]
    if bssid:
        args += ["bssid", bssid]
    if device:
        args += ["ifname", device]
    return args


def get_state():
    radio_rows = parse_rows(nmcli("-t", "-f", "WIFI,WIFI-HW", "radio"), ["WIFI", "WIFI-HW"])
    radio_on = bool(radio_rows) and radio_rows[0]["WIFI"] == "enabled"
    connectivity = nmcli("-g", "CONNECTIVITY", "general").strip()

    devices = parse_rows(
        nmcli("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"),
        ["DEVICE", "TYPE", "STATE", "CONNECTION"],
    )
    wifi_device = next((d["DEVICE"] for d in devices if d["TYPE"] == "wifi"), "")
    ethernet = next(
        (d for d in devices if d["TYPE"] == "ethernet" and d["STATE"].startswith("connected")),
        None,
    )

    def ip4_of(device):
        details = parse_kv(nmcli("-t", "-f", "GENERAL,IP4", "device", "show", device))
        address = details.get("IP4.ADDRESS[1]", "").split("/")[0]
        return details, address

    saved = saved_connections()
    wifi_details, wifi_ssid, wifi_connected = {}, "", False
    active = None
    networks = []
    if wifi_device:
        wifi_details, wifi_ip4 = ip4_of(wifi_device)
        state_text = wifi_details.get("GENERAL.STATE", "")
        wifi_connected = state_text.startswith("100")
        if wifi_connected:
            wifi_ssid = wifi_details.get("GENERAL.CONNECTION", "")
        if radio_on:
            rows = parse_rows(
                nmcli(
                    "-t", "-f", "IN-USE,BSSID,SSID,MODE,CHAN,FREQ,RATE,SIGNAL,SECURITY",
                    "device", "wifi", "list", "--rescan", "no", "ifname", wifi_device,
                ),
                ["IN-USE", "BSSID", "SSID", "MODE", "CHAN", "FREQ", "RATE", "SIGNAL", "SECURITY"],
            )
            networks = dedupe_networks(rows)
            active = next((n for n in networks if n["in_use"]), None)
            if active is not None:
                wifi_ssid = active["ssid"]
                wifi_connected = True
            for network in networks:
                entry = saved.get(network["ssid"])
                if entry is not None:
                    network["saved_name"] = entry["name"]
                    network["saved_uuid"] = entry["uuid"]
                    network["saved_has_secret"] = entry.get("has_secret", True)
    else:
        wifi_ip4 = ""

    ethernet_ip4 = ""
    if ethernet is not None:
        _details, ethernet_ip4 = ip4_of(ethernet["DEVICE"])

    # All saved Wi-Fi connections, also ones currently out of range; the
    # saved section manages these (connect / QR / remove) independently of
    # the scan list above.
    saved_networks = [
        {**entry, "ssid": ssid, "active": bool(wifi_connected and ssid == wifi_ssid)}
        for ssid, entry in saved.items()
    ]
    saved_networks.sort(key=lambda e: (not e["active"], e["ssid"].casefold()))

    return {
        "radio_on": radio_on,
        "connectivity": connectivity,
        "wifi_device": wifi_device,
        "wifi_connected": wifi_connected,
        "wifi_ssid": wifi_ssid,
        "signal": active["signal"] if active else None,
        "security": active["security"] if active else "",
        "freq": active["freq"] if active else "",
        "wifi_ip4": wifi_ip4 if wifi_connected else "",
        "ethernet_connected": ethernet is not None,
        "ethernet_device": ethernet["DEVICE"] if ethernet else "",
        "ethernet_connection": ethernet["CONNECTION"] if ethernet else "",
        "ethernet_ip4": ethernet_ip4,
        "networks": networks,
        "saved_networks": saved_networks,
    }


def popup():
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import Gtk, Gdk, GdkPixbuf, GLib, GtkLayerShell, Pango

    try:
        PIDFILE.write_text(str(os.getpid()))
    except OSError:
        pass

    state = get_state()
    guard = {"busy": False, "scanning": False, "pending": None}

    window = Gtk.Window()
    window.set_name("violet-wifi")
    window.set_app_paintable(True)
    window.set_visual(window.get_screen().get_rgba_visual())
    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_namespace(window, "violet-wifi")
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.OVERLAY)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    # Anchor on the focused Hyprland monitor (the one whose bar was clicked),
    # not necessarily monitor 0 (same as bar-calendar.py).
    import json

    display = Gdk.Display.get_default()
    monitor = None
    try:
        monitor = display.get_monitor(0)
    except Exception:
        monitor = Gdk.Screen.get_default().get_monitor(0)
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
    content.set_name("wifi-content")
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

    def nav_button(label, tooltip):
        button = Gtk.Button(label=label)
        button.set_name("wifi-nav")
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(tooltip)
        return button

    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    title_label = Gtk.Label(xalign=0)
    title_label.set_text("Wi-Fi")
    title_label.set_name("wifi-title")
    radio_button = nav_button("󰖩", "Turn Wi-Fi off")
    radio_button.get_style_context().add_class("wifi-radio")
    rescan_button = nav_button("↻", "Rescan networks")
    saved_button = nav_button("\U000f00c0", "Saved networks")
    close_button = nav_button("✕", "Close")
    close_button.connect("clicked", lambda button: Gtk.main_quit())
    header.pack_start(title_label, True, True, 0)
    header.pack_start(radio_button, False, False, 0)
    header.pack_start(rescan_button, False, False, 0)
    header.pack_start(saved_button, False, False, 0)
    header.pack_start(close_button, False, False, 0)
    content.pack_start(header, False, False, 0)

    def section_title(text):
        label = Gtk.Label(xalign=0)
        label.set_text(text)
        label.set_name("wifi-section")
        return label

    # Two views: the main current/available list, and a separate
    # saved-networks menu reached through the header bookmark button.
    main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    saved_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    saved_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    saved_back = nav_button("‹", "Back")
    saved_title = Gtk.Label(xalign=0)
    saved_title.set_text("Saved networks")
    saved_title.set_name("wifi-title")
    saved_header.pack_start(saved_back, False, False, 0)
    saved_header.pack_start(saved_title, True, True, 0)
    saved_view.pack_start(saved_header, False, False, 0)
    views = Gtk.Stack()
    views.set_transition_type(Gtk.StackTransitionType.NONE)
    views.add_named(main_box, "main")
    views.add_named(saved_view, "saved")
    views.set_visible_child(main_box)
    content.pack_start(views, False, False, 0)
    def show_saved():
        views.set_visible_child(saved_view)
        saved_button.get_style_context().add_class("active")

    def show_main():
        views.set_visible_child(main_box)
        saved_button.get_style_context().remove_class("active")

    saved_button.connect("clicked", lambda button: show_saved())
    saved_back.connect("clicked", lambda button: show_main())

    main_box.pack_start(section_title("CURRENT NETWORK"), False, False, 0)

    current_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    current_icon = Gtk.Label(xalign=0.5)
    current_icon.set_name("wifi-current-icon")
    current_icon.set_size_request(36, -1)
    current_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    current_name = Gtk.Label(xalign=0)
    current_name.set_name("wifi-device")
    current_name.set_line_wrap(True)
    current_detail = Gtk.Label(xalign=0)
    current_detail.set_name("wifi-detail")
    current_detail.set_line_wrap(True)
    current_text.pack_start(current_name, False, False, 0)
    current_text.pack_start(current_detail, False, False, 0)
    disconnect_button = Gtk.Button(label="Disconnect")
    disconnect_button.set_no_show_all(True)  # shown by apply_state; show_all must not override
    disconnect_button.set_name("wifi-disconnect")
    disconnect_button.set_valign(Gtk.Align.CENTER)
    current_row.pack_start(current_icon, False, False, 0)
    current_row.pack_start(current_text, True, True, 0)
    current_row.pack_start(disconnect_button, False, False, 0)
    main_box.pack_start(current_row, False, False, 0)

    main_box.pack_start(section_title("AVAILABLE NETWORKS"), False, False, 0)

    scroll = Gtk.ScrolledWindow()
    scroll.set_name("wifi-scroll")
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_size_request(-1, 36)
    network_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    scroll.add(network_list)
    main_box.pack_start(scroll, False, False, 0)

    saved_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    saved_box.set_no_show_all(True)  # visibility managed by rebuild_saved
    saved_view.pack_start(saved_box, False, False, 0)
    saved_empty = Gtk.Label(xalign=0)
    saved_empty.set_text("No saved networks.")
    saved_empty.set_name("wifi-detail")
    saved_view.pack_start(saved_empty, False, False, 0)

    password_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    password_box.set_no_show_all(True)  # shown only for a new secured network
    password_title = Gtk.Label(xalign=0)
    password_title.set_name("wifi-password-title")
    password_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    password_entry = Gtk.Entry()
    password_entry.set_name("wifi-entry")
    password_entry.set_visibility(False)
    password_entry.set_invisible_char("●")
    password_entry.set_placeholder_text("Password")
    password_connect = Gtk.Button(label="Connect")
    password_connect.set_name("wifi-disconnect")
    password_cancel = nav_button("✕", "Cancel")
    password_row.pack_start(password_entry, True, True, 0)
    password_row.pack_start(password_connect, False, False, 0)
    password_row.pack_start(password_cancel, False, False, 0)
    password_box.pack_start(password_title, False, False, 0)
    password_box.pack_start(password_row, False, False, 0)
    password_box.set_visible(False)
    content.pack_start(password_box, False, False, 0)

    qr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    qr_box.set_no_show_all(True)  # shown by the QR button of a saved network
    qr_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    qr_title = Gtk.Label(xalign=0)
    qr_title.set_name("wifi-qr-title")
    qr_close = nav_button("✕", "Hide QR code")
    qr_header.pack_start(qr_title, True, True, 0)
    qr_header.pack_start(qr_close, False, False, 0)
    qr_image = Gtk.Image()
    qr_image.set_halign(Gtk.Align.CENTER)
    qr_caption = Gtk.Label(xalign=0.5)
    qr_caption.set_name("wifi-detail")
    qr_box.pack_start(qr_header, False, False, 0)
    qr_box.pack_start(qr_image, False, False, 0)
    qr_box.pack_start(qr_caption, False, False, 0)
    qr_box.set_visible(False)
    content.pack_start(qr_box, False, False, 0)

    def hide_qr():
        qr_box.set_visible(False)

    qr_close.connect("clicked", lambda button: hide_qr())

    status_label = Gtk.Label(xalign=0)
    status_label.set_no_show_all(True)  # shown by set_status; show_all must not override
    status_label.set_name("wifi-status")
    status_label.set_line_wrap(True)
    status_label.set_visible(False)
    content.pack_start(status_label, False, False, 0)

    def set_status(text):
        status_label.set_text(text)
        status_label.set_visible(bool(text))

    def current_texts(new_state):
        no_internet = (
            "No internet"
            if new_state["connectivity"] not in ("full", "unknown", "")
            else ""
        )
        if new_state["ethernet_connected"] and not new_state["wifi_connected"]:
            parts = [
                "Ethernet",
                new_state["ethernet_device"],
                new_state["ethernet_ip4"],
                no_internet,
            ]
            if new_state["wifi_device"] and not new_state["radio_on"]:
                parts.append("Wi-Fi off")
            return (
                "󰈀",
                new_state["ethernet_connection"] or "Ethernet",
                " · ".join(part for part in parts if part),
            )
        if not new_state["wifi_device"]:
            return "󰖪", "No Wi-Fi device", no_internet
        if not new_state["radio_on"]:
            return "󰖪", "Wi-Fi is off", new_state["wifi_device"]
        if new_state["wifi_connected"]:
            parts = []
            if new_state["signal"] is not None:
                parts.append(f"{new_state['signal']}%")
            if new_state["security"]:
                parts.append(security_label(new_state["security"]))
            if band_of(new_state["freq"]):
                parts.append(band_of(new_state["freq"]))
            parts.append(new_state["wifi_ip4"])
            parts.append(no_internet)
            return (
                signal_icon(new_state["signal"]),
                new_state["wifi_ssid"] or "Wi-Fi",
                " · ".join(part for part in parts if part),
            )
        return "󰖩", "Not connected", new_state["wifi_device"]

    def apply_state(new_state):
        icon, name, detail = current_texts(new_state)
        current_icon.set_text(icon)
        current_name.set_text(name)
        current_detail.set_text(detail)
        disconnect_button.set_visible(new_state["wifi_connected"])
        on = new_state["radio_on"]
        # The md-wifi glyph's ink sits high in its em box, so shift it down
        # a touch to look centered in the button.
        radio_button.get_child().set_markup(
            f'<span rise="-4096">{"󰖩" if on else "󰖪"}</span>'
        )
        radio_button.set_tooltip_text("Turn Wi-Fi off" if on else "Turn Wi-Fi on")
        context = radio_button.get_style_context()
        if on:
            context.add_class("active")
        else:
            context.remove_class("active")
        rescan_button.set_sensitive(on and bool(new_state["wifi_device"]))
        rebuild_saved(new_state)

    def hide_password():
        guard["pending"] = None
        password_entry.set_text("")
        password_box.set_visible(False)
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)

    def refresh_now():
        nonlocal state
        global _SAVED_CACHE
        _SAVED_CACHE = None
        state = get_state()
        apply_state(state)
        rebuild_networks(state)
        return state

    def run_background(message, action):
        """Run an nmcli action off-thread; refresh and report on the UI thread."""
        if guard["busy"]:
            return
        guard["busy"] = True
        set_status(message)

        def worker():
            try:
                ok, error = action()
            except Exception as error:  # nmcli itself is reported via op_result
                ok, error = False, str(error)[:140]
            GLib.idle_add(finish, ok, error)

        def finish(ok, error):
            guard["busy"] = False
            refresh_now()
            set_status("" if ok else f"Error: {error}")
            return False

        threading.Thread(target=worker, daemon=True).start()

    def run_scan():
        """Background rescan; does not block clicking networks meanwhile."""
        device = state["wifi_device"]
        if guard["scanning"] or guard["busy"] or not device:
            return
        guard["scanning"] = True
        set_status("Scanning…")

        def worker():
            ok, error = op_result(
                _run_nmcli(
                    "device", "wifi", "list", "--rescan", "yes",
                    "ifname", device, timeout=20,
                )
            )
            GLib.idle_add(finish, ok, error)

        def finish(ok, error):
            guard["scanning"] = False
            if guard["busy"] or guard["pending"] is not None:
                return False
            refresh_now()
            set_status("" if ok else f"Error: {error}")
            return False

        threading.Thread(target=worker, daemon=True).start()

    def connect_saved(network):
        run_background(
            f"Connecting to {network['ssid']}…",
            lambda: op_result(_run_nmcli("connection", "up", network["saved_uuid"], timeout=30)),
        )

    def connect_new(network, password=None):
        args = wifi_connect_args(
            network["ssid"],
            device=state["wifi_device"],
            bssid=network["bssid"],
            password=password,
        )
        run_background(
            f"Connecting to {network['ssid']}…",
            lambda: op_result(_run_nmcli(*args, timeout=30)),
        )

    def connect_with_password(network, password):
        """Connect with a password; update the stored profile if one exists.

        Saved profiles without a stored secret (agent-owned) would otherwise
        fail with "Secrets were required" instead of asking for the password.
        """
        uuid = network.get("saved_uuid")
        if uuid is None:
            connect_new(network, password=password)
            return
        field = (
            "wifi-sec.wep-key0"
            if network["security"].upper().startswith("WEP")
            else "wifi-sec.psk"
        )

        def action():
            proc = _run_nmcli(
                "connection", "modify", uuid, field, password, timeout=10
            )
            if proc is None or proc.returncode != 0:
                return op_result(proc)
            return op_result(_run_nmcli("connection", "up", uuid, timeout=30))

        run_background(f"Connecting to {network['ssid']}…", action)

    def prompt_password(network):
        hide_qr()
        guard["pending"] = network
        password_title.set_text(f"Password for {network['ssid']}")
        password_entry.set_text("")
        password_box.set_visible(True)
        # password_box has no_show_all set; show_all on it would not
        # recurse to the entry row, so show its children explicitly.
        for child in password_box.get_children():
            child.show_all()
        set_status("")
        GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        password_entry.grab_focus()

    def on_network_clicked(network):
        if guard["busy"] or network["in_use"]:
            return
        saved = network["saved_uuid"] is not None
        if saved and network.get("saved_has_secret", True):
            connect_saved(network)
        elif network["security"] not in ("", "--"):
            prompt_password(network)
        elif saved:
            connect_saved(network)
        else:
            connect_new(network)

    def submit_password():
        network = guard["pending"]
        if network is None or guard["busy"]:
            return
        password = password_entry.get_text()
        if not password:
            set_status("Enter the Wi-Fi password.")
            return
        hide_password()
        connect_with_password(network, password)

    def on_qr_clicked(network):
        if guard["busy"]:
            return
        guard["busy"] = True
        set_status(f"Preparing QR code for {network['ssid']}…")

        def finish(ok, result):
            guard["busy"] = False
            if not ok:
                set_status(f"Error: {result}")
                return False
            loader = GdkPixbuf.PixbufLoader()
            loader.write(result)
            loader.close()
            qr_image.set_from_pixbuf(loader.get_pixbuf())
            qr_title.set_text(network["ssid"])
            qr_caption.set_text(
                f"{security_label(network['security'])} · scan with another device"
            )
            qr_box.set_visible(True)
            # qr_box has no_show_all set; show its children explicitly.
            for child in qr_box.get_children():
                child.show_all()
            set_status("")
            return False

        def worker():
            ok, password_or_error = saved_password(
                network["saved_uuid"], network["security"]
            )
            if not ok:
                GLib.idle_add(finish, False, password_or_error)
                return
            png = qr_png(
                wifi_qr_payload(network["ssid"], network["security"], password_or_error)
            )
            if png is None:
                GLib.idle_add(finish, False, "qrencode unavailable (pacman -S qrencode)")
            else:
                GLib.idle_add(finish, True, png)

        threading.Thread(target=worker, daemon=True).start()

    password_connect.connect("clicked", lambda button: submit_password())
    password_entry.connect("activate", lambda entry: submit_password())
    password_cancel.connect("clicked", lambda button: hide_password())

    def on_key(_widget, event):
        if guard["pending"] is not None and event.keyval == Gdk.KEY_Escape:
            hide_password()
            return True
        return False

    password_entry.connect("key-press-event", on_key)
    window.connect("key-press-event", on_key)

    def on_forget(network):
        if guard["busy"]:
            return
        run_background(
            f"Forgetting {network['ssid']}…",
            lambda: op_result(
                _run_nmcli("connection", "delete", network["saved_uuid"], timeout=10)
            ),
        )

    saved_signature = [None]

    def rebuild_saved(new_state):
        """All saved connections: connect on row click, QR glyph shows the
        QR code, ✕ removes the connection. Rebuilt only on changes."""
        entries = new_state["saved_networks"]
        saved_empty.set_visible(not entries)
        saved_box.set_visible(bool(entries))
        signature = tuple(
            (e["ssid"], e["uuid"], e["security"], e["active"]) for e in entries
        )
        if saved_signature[0] == signature:
            return
        saved_signature[0] = signature
        for child in saved_box.get_children():
            saved_box.remove(child)
        for entry in entries:
            ssid = entry["ssid"]
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            button = Gtk.Button()
            button.get_style_context().add_class("wifi-row")
            if entry["active"]:
                button.get_style_context().add_class("active")
            button.set_tooltip_text(
                "Connected" if entry["active"] else f"Connect to {ssid}"
            )
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            icon_label = Gtk.Label(xalign=0.5)
            icon_label.set_text(
                signal_icon(new_state["signal"]) if entry["active"] else "󰖩"
            )
            icon_label.set_name("wifi-row-icon")
            icon_label.set_size_request(28, -1)
            name_label = Gtk.Label(xalign=0)
            name_label.set_text(ssid)
            name_label.set_name("wifi-row-name")
            name_label.set_ellipsize(Pango.EllipsizeMode.END)
            meta_label = Gtk.Label(xalign=1)
            meta_label.set_text(
                "Active" if entry["active"] else security_label(entry["security"])
            )
            meta_label.set_name("wifi-row-meta")
            inner.pack_start(icon_label, False, False, 0)
            inner.pack_start(name_label, True, True, 0)
            inner.pack_start(meta_label, False, False, 0)
            button.add(inner)

            def on_connect_saved(_button, e=entry):
                if e["active"] or guard["busy"]:
                    return
                if not e.get("has_secret", True) and e["security"]:
                    prompt_password(
                        {
                            "ssid": e["ssid"],
                            "security": e["security"],
                            "saved_uuid": e["uuid"],
                        }
                    )
                    return
                run_background(
                    f"Connecting to {e['ssid']}…",
                    lambda: op_result(
                        _run_nmcli("connection", "up", e["uuid"], timeout=30)
                    ),
                )

            button.connect("clicked", on_connect_saved)
            row.pack_start(button, True, True, 0)
            if not entry["security"].upper().endswith("EAP"):
                # Same button and font size as the ✕ next to it; only the
                # glyph's optical centering (rise) differs, like the
                # header Wi-Fi glyph.
                qr_button = nav_button("󰐲", f"Show QR code for {ssid}")
                qr_button.get_child().set_markup('<span rise="-4096">󰐲</span>')
                qr_button.connect(
                    "clicked",
                    lambda _b, e=entry: on_qr_clicked(
                        {
                            "ssid": e["ssid"],
                            "security": e["security"],
                            "saved_uuid": e["uuid"],
                        }
                    ),
                )
                row.pack_start(qr_button, False, False, 0)
            remove_button = nav_button("✕", f"Remove saved network {ssid}")
            remove_button.get_style_context().add_class("forget")
            remove_button.connect(
                "clicked",
                lambda _b, e=entry: on_forget(
                    {"ssid": e["ssid"], "saved_uuid": e["uuid"]}
                ),
            )
            row.pack_start(remove_button, False, False, 0)
            saved_box.pack_start(row, False, False, 0)
        # saved_box has no_show_all set, so show each row explicitly.
        for child in saved_box.get_children():
            child.show_all()

    def rebuild_networks(new_state):
        for child in network_list.get_children():
            network_list.remove(child)
        networks = new_state["networks"]
        if not new_state["radio_on"]:
            placeholder = Gtk.Label(xalign=0)
            placeholder.set_text("Turn Wi-Fi on to see networks.")
            placeholder.set_name("wifi-detail")
            network_list.pack_start(placeholder, False, False, 0)
            scroll.set_size_request(-1, 36)
        elif not networks:
            placeholder = Gtk.Label(xalign=0)
            placeholder.set_text("No networks found.")
            placeholder.set_name("wifi-detail")
            network_list.pack_start(placeholder, False, False, 0)
            scroll.set_size_request(-1, 36)
        else:
            for network in networks:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                button = Gtk.Button()
                button.get_style_context().add_class("wifi-row")
                if network["in_use"]:
                    button.get_style_context().add_class("active")
                button.set_tooltip_text(
                    " · ".join(
                        part
                        for part in (
                            security_label(network["security"]),
                            band_of(network["freq"]),
                            "Saved network" if network["saved_uuid"] else "Connected"
                            if network["in_use"] else "",
                        )
                        if part
                    )
                )
                button.connect(
                    "clicked", lambda _b, n=network: on_network_clicked(n)
                )
                inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                icon_label = Gtk.Label(xalign=0.5)
                icon_label.set_text(signal_icon(network["signal"]))
                icon_label.set_name("wifi-row-icon")
                icon_label.set_size_request(28, -1)
                name_label = Gtk.Label(xalign=0)
                name_label.set_text(network["ssid"])
                name_label.set_name("wifi-row-name")
                name_label.set_ellipsize(Pango.EllipsizeMode.END)
                lock = "󰌾 " if network["security"] not in ("", "--") else ""
                meta_label = Gtk.Label(xalign=1)
                meta_label.set_text(f"{lock}{network['signal']}%")
                meta_label.set_name("wifi-row-meta")
                inner.pack_start(icon_label, False, False, 0)
                inner.pack_start(name_label, True, True, 0)
                inner.pack_start(meta_label, False, False, 0)
                button.add(inner)
                row.pack_start(button, True, True, 0)
                network_list.pack_start(row, False, False, 0)
            # Grow with the number of visible networks (up to near the
            # bottom of the screen) instead of scrolling after a few rows.
            max_height = 600
            if monitor is not None:
                max_height = max(240, min(600, monitor.get_geometry().height - 300))
            scroll.set_size_request(
                -1, min(max_height, max(36, len(networks) * 42))
            )
        network_list.show_all()

    def on_radio_toggle(_button):
        if guard["busy"]:
            return
        turning_on = not state["radio_on"]
        run_background(
            "Turning Wi-Fi on…" if turning_on else "Turning Wi-Fi off…",
            lambda: op_result(_run_nmcli("radio", "wifi", "on" if turning_on else "off", timeout=10)),
        )

    def on_rescan(_button):
        if guard["busy"]:
            return
        run_scan()

    def on_disconnect(_button):
        device = state["wifi_device"]
        if guard["busy"] or not device:
            return
        run_background(
            "Disconnecting…",
            lambda: op_result(_run_nmcli("device", "disconnect", device, timeout=15)),
        )

    radio_button.connect("clicked", on_radio_toggle)
    rescan_button.connect("clicked", on_rescan)
    disconnect_button.connect("clicked", on_disconnect)

    def signature(new_state):
        return (
            new_state["radio_on"],
            new_state["wifi_connected"],
            new_state["wifi_ssid"],
            new_state["connectivity"],
            new_state["ethernet_connected"],
            new_state["ethernet_connection"],
            tuple(
                (
                    n["ssid"],
                    signal_icon(n["signal"]),
                    n["security"],
                    n["in_use"],
                    n["saved_uuid"] is not None,
                )
                for n in new_state["networks"]
            ),
        )

    last_signature = [signature(state)]

    def poll():
        if guard["busy"] or guard["pending"] is not None:
            return True
        nonlocal state
        new_state = get_state()
        apply_state(new_state)
        sig = signature(new_state)
        if sig != last_signature[0]:
            last_signature[0] = sig
            rebuild_networks(new_state)
        state = new_state
        return True

    css = Gtk.CssProvider()
    css.load_from_data(
        b"""
        #violet-wifi { background: transparent; font-family: Inter, "JetBrainsMono Nerd Font"; }
        #wifi-content {
            background-image: linear-gradient(160deg, #2b1e3c, #191021);
            border: 1px solid #493455;
            border-radius: 16px;
            padding: 16px;
        }
        #wifi-title { color: #ede3f5; font-size: 16px; font-weight: 700; }
        #wifi-section { color: #776387; font-size: 11px; font-weight: 700; margin-top: 4px; }
        #wifi-current-icon { color: #cf5aff; font-size: 26px; font-family: "Symbols Nerd Font"; }
        #wifi-device { color: #ede3f5; font-size: 13px; }
        #wifi-detail { color: #d2c1f3; font-size: 12px; }
        #wifi-nav, #wifi-disconnect {
            background: #241a30; color: #b4a3c4; border: 1px solid #493455;
            border-radius: 8px; min-width: 28px; min-height: 28px; padding: 0 8px;
            font-family: "Symbols Nerd Font"; font-size: 14px;
        }
        #wifi-nav { padding: 0; }
        #wifi-nav:hover, #wifi-disconnect:hover { background: #362442; color: #ede3f5; }
        #wifi-nav.active { color: #cf5aff; border-color: #cf5aff; }
        #wifi-nav.forget:hover { color: #ff799d; background: #36202c; }
        #wifi-nav.wifi-radio > label { margin-top: -1px; margin-left: -3px; }
        #wifi-disconnect { font-family: Inter, "JetBrainsMono Nerd Font"; font-size: 13px; }
        .wifi-row {
            background: transparent; color: #ede3f5; border: none;
            border-radius: 8px; min-height: 36px; padding: 2px 8px;
        }
        .wifi-row:hover { background: #362442; }
        .wifi-row.active { background: #362442; }
        .wifi-row.active #wifi-row-name { color: #cf5aff; font-weight: 700; }
        #wifi-row-icon { color: #d2c1f3; font-size: 16px; font-family: "Symbols Nerd Font"; }
        .wifi-row.active #wifi-row-icon { color: #cf5aff; }
        #wifi-row-name { color: #ede3f5; font-size: 13px; }
        #wifi-row-meta { color: #776387; font-size: 12px; font-family: "Symbols Nerd Font"; }
        #wifi-scroll { background: transparent; border: none; }
        #wifi-scroll viewport { background: transparent; }
        #wifi-password-title { color: #ede3f5; font-size: 13px; font-weight: 700; }
        #wifi-qr-title { color: #ede3f5; font-size: 13px; font-weight: 700; }
        #wifi-entry {
            background: #241a30; color: #ede3f5; border: 1px solid #493455;
            border-radius: 8px; padding: 6px 8px; font-size: 13px;
        }
        #wifi-entry:focus { border-color: #cf5aff; }
        #wifi-status { color: #776387; font-size: 12px; }
        """
    )
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )

    window.show_all()
    apply_state(state)  # after show_all so visibility choices (Disconnect) stick
    rebuild_networks(state)
    # Fresh scan in the background, like the weather popup's forecast fetch;
    # unlike connecting it stays non-blocking so a network can be picked
    # while the scan is still running.
    if state["radio_on"] and state["wifi_device"]:
        run_scan()
    GLib.timeout_add(2000, poll)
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
