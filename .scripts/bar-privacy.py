#!/usr/bin/env python3
"""Show iOS-style dots while microphone, camera or location are in use.

Microphone and camera capture streams come from a live PipeWire graph, so the
dots appear without polling. Direct V4L2 camera opens and GeoClue location use
are checked once a second. Each active resource gets its own coloured dot and
a tooltip naming the applications involved.
"""
import codecs
import html
import json
import os
import selectors
import signal
import subprocess
import sys
import time
from pathlib import Path

try:
    from bar_watch import Emitter, run
except ModuleNotFoundError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from bar_watch import Emitter, run

DOT_COLORS = {
    "microphone": "#ff9f0a",
    "camera": "#30d158",
    "location": "#5ab0ff",
}
TRACKED_TYPES = {
    "PipeWire:Interface:Node",
    "PipeWire:Interface:Link",
}
PW_DUMP = ["pw-dump", "--monitor", "--indent", "0", "--no-colors"]


def run_cmd(args, timeout=1.0):
    try:
        proc = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout


def dbus_bool(text):
    parts = text.strip().lower().split()
    return bool(parts) and parts[-1] == "true"


def location_in_use():
    # Check the owner first so querying InUse does not activate GeoClue every
    # second on machines where nothing is using location services.
    owned = run_cmd(
        [
            "busctl",
            "--system",
            "call",
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            "s",
            "org.freedesktop.GeoClue2",
        ]
    )
    if not dbus_bool(owned):
        return False
    return dbus_bool(
        run_cmd(
            [
                "busctl",
                "--system",
                "get-property",
                "org.freedesktop.GeoClue2",
                "/org/freedesktop/GeoClue2/Manager",
                "org.freedesktop.GeoClue2.Manager",
                "InUse",
            ]
        )
    )


def unique(values):
    result = []
    for value in values:
        value = (value or "").strip()
        if value and value not in result:
            result.append(value)
    return result


def app_label(props):
    for key in (
        "application.name",
        "node.description",
        "node.name",
        "application.process.binary",
        "media.name",
    ):
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Application"


def apply_batch(objects, batch):
    """Merge a pw-dump monitor batch into the stored node/link snapshots."""
    changed = False
    for item in batch:
        if not isinstance(item, dict):
            continue
        oid = item.get("id")
        if oid is None:
            continue
        info = item.get("info")
        if info is None:
            if oid in objects:
                del objects[oid]
                changed = True
            continue
        itype = item.get("type")
        existing = objects.get(oid)
        if itype is None and existing is not None:
            itype = existing["type"]
        if itype not in TRACKED_TYPES:
            continue
        if existing is None:
            existing = {"type": itype, "info": {}}
            objects[oid] = existing
        existing["type"] = itype
        if isinstance(info, dict):
            target = existing["info"]
            for key, value in info.items():
                if key == "props" and isinstance(value, dict):
                    props = target.setdefault("props", {})
                    if isinstance(props, dict):
                        props.update(value)
                    else:
                        target["props"] = dict(value)
                else:
                    target[key] = value
        changed = True
    return changed


def graph_snapshot(objects):
    nodes = {}
    links = []
    for oid, obj in objects.items():
        info = obj.get("info") or {}
        props = info.get("props") or {}
        if obj.get("type") == "PipeWire:Interface:Node":
            nodes[oid] = {
                "id": oid,
                "state": info.get("state", ""),
                "props": props,
            }
        elif obj.get("type") == "PipeWire:Interface:Link":
            output_id = info.get("output-node-id")
            input_id = info.get("input-node-id")
            if output_id is not None and input_id is not None:
                links.append((output_id, input_id, info.get("state", "active")))
    return nodes, links


def active_sources(nodes, links):
    sources = {}
    for output_id, input_id, state in links:
        if state == "active":
            sources.setdefault(input_id, set()).add(output_id)
    return sources


def microphone_users(nodes, links):
    sources_of = active_sources(nodes, links)
    names = []
    for oid, node in nodes.items():
        props = node["props"]
        if props.get("media.class") != "Stream/Input/Audio":
            continue
        if node["state"] != "running":
            continue
        if str(props.get("stream.monitor", "")).lower() == "true":
            continue
        if str(props.get("stream.capture.sink", "")).lower() == "true":
            continue
        target = str(props.get("target.object") or props.get("node.target") or "")
        if target.endswith(".monitor"):
            continue
        if target:
            target_nodes = [
                n
                for n in nodes.values()
                if str(n["props"].get("node.name", "")) == target
            ]
            if target_nodes and not any(
                str(n["props"].get("media.class", "")).startswith("Audio/Source")
                and not str(n["props"].get("node.name", "")).endswith(".monitor")
                for n in target_nodes
            ):
                continue
        srcs = [nodes[i] for i in sources_of.get(oid, ()) if i in nodes]
        if srcs:
            real_sources = [
                s
                for s in srcs
                if str(s["props"].get("media.class", "")).startswith("Audio/Source")
                and not str(s["props"].get("node.name", "")).endswith(".monitor")
            ]
            if not real_sources:
                continue
        names.append(app_label(props))
    return unique(names)


def camera_pipewire_users(nodes, links):
    adjacency = {}
    for output_id, input_id, state in links:
        if state != "active":
            continue
        adjacency.setdefault(output_id, set()).add(input_id)
        adjacency.setdefault(input_id, set()).add(output_id)

    names = []
    camera_sources = [
        oid
        for oid, node in nodes.items()
        if str(node["props"].get("media.class", "")).startswith("Video/Source")
    ]
    for source_id in camera_sources:
        seen = {source_id}
        stack = [source_id]
        while stack and len(seen) <= 64:
            current = stack.pop()
            for neighbor in adjacency.get(current, ()):
                if neighbor in seen or neighbor not in nodes:
                    continue
                seen.add(neighbor)
                stack.append(neighbor)
                props = nodes[neighbor]["props"]
                media_class = str(props.get("media.class", ""))
                if media_class in ("Stream/Input/Video", "Video/Sink"):
                    names.append(app_label(props))

    # Some portal implementations tag their capture stream as a camera
    # directly, even if the source node is exposed under another class.
    for node in nodes.values():
        props = node["props"]
        if (
            node["state"] == "running"
            and str(props.get("media.role", "")).lower() == "camera"
            and str(props.get("media.class", "")).startswith("Stream/")
        ):
            names.append(app_label(props))
    return unique(names)


def direct_camera_users():
    try:
        if not any(Path("/dev").glob("video*")):
            return []
        entries = list(os.scandir("/proc"))
    except OSError:
        return []

    own_pid = os.getpid()
    uid = os.getuid()
    names = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == own_pid:
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            comm = Path(entry.path, "comm").read_text().strip()
        except OSError:
            continue
        if comm in ("pipewire", "wireplumber"):
            continue
        try:
            fds = os.listdir(Path(entry.path, "fd"))
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(Path(entry.path, "fd", fd))
            except OSError:
                continue
            if target.startswith("/dev/video"):
                names.append(comm or f"pid {pid}")
                break
    return unique(names)


def render_state(mic_users, camera_users, location):
    active = []
    lines = []
    if mic_users:
        active.append(DOT_COLORS["microphone"])
        lines.append("Microphone: " + ", ".join(mic_users))
    if camera_users:
        active.append(DOT_COLORS["camera"])
        lines.append("Camera: " + ", ".join(camera_users))
    if location:
        active.append(DOT_COLORS["location"])
        lines.append("Location in use")

    # Always render three dots in one fixed-width slot so the clock and music
    # never shift. Inactive dots are plain text, coloured transparent by CSS;
    # active dots sit rightmost, directly beside the clock.
    colors = [None] * (3 - len(active)) + active
    text = " ".join(
        f'<span foreground="{color}">●</span>' if color else "●"
        for color in colors
    )
    return {
        "text": text,
        "tooltip": html.escape("\n".join(lines)),
        "class": "active" if active else "idle",
    }

def main():
    objects = {}
    emitter = Emitter(heartbeat=2)
    selector = selectors.DefaultSelector()
    decoder = json.JSONDecoder()
    utf8 = codecs.getincrementaldecoder("utf-8")("replace")
    buffer = ""
    pw_proc = None
    graph_changed = True
    next_slow = 0.0
    next_restart = 0.0
    mic_users = []
    camera_pw = []
    camera_direct = []
    location = False

    def decode_buffer():
        nonlocal buffer
        changed = False
        while True:
            stripped = buffer.lstrip()
            if not stripped:
                buffer = ""
                return changed
            try:
                batch, end = decoder.raw_decode(stripped)
            except json.JSONDecodeError:
                buffer = stripped
                return changed
            buffer = stripped[end:]
            if isinstance(batch, list) and apply_batch(objects, batch):
                changed = True

    def start_pw():
        nonlocal pw_proc, utf8, buffer, graph_changed
        try:
            pw_proc = subprocess.Popen(
                PW_DUMP,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
            selector.register(pw_proc.stdout, selectors.EVENT_READ)
            utf8 = codecs.getincrementaldecoder("utf-8")("replace")
            buffer = ""
            graph_changed = True
        except OSError:
            pw_proc = None

    def close_pw():
        nonlocal pw_proc, utf8, buffer
        if pw_proc is not None:
            try:
                selector.unregister(pw_proc.stdout)
            except Exception:
                pass
            try:
                pw_proc.terminate()
            except OSError:
                pass
            try:
                pw_proc.wait(timeout=0.5)
            except Exception:
                try:
                    pw_proc.kill()
                except OSError:
                    pass
            try:
                pw_proc.stdout.close()
            except Exception:
                pass
            pw_proc = None
        utf8 = codecs.getincrementaldecoder("utf-8")("replace")
        buffer = ""

    def stop_handler(_signum, _frame):
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, stop_handler)
        except (ValueError, OSError):
            pass

    try:
        while True:
            now = time.monotonic()
            if pw_proc is None and now >= next_restart:
                start_pw()
                if pw_proc is None:
                    next_restart = now + 2.0

            timeout = 0.25
            if next_slow > now:
                timeout = min(timeout, max(0.0, next_slow - now))
            events = selector.select(timeout) if selector.get_map() else []
            if not selector.get_map():
                wait = min(0.25, max(0.0, next_slow - now))
                if wait > 0:
                    time.sleep(wait)

            for key, _mask in events:
                if pw_proc is None or key.fileobj is not pw_proc.stdout:
                    continue
                try:
                    chunk = os.read(pw_proc.stdout.fileno(), 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    close_pw()
                    objects.clear()
                    graph_changed = True
                    next_restart = time.monotonic() + 0.5
                    continue
                buffer += utf8.decode(chunk)
                if decode_buffer():
                    graph_changed = True

            now = time.monotonic()
            if now >= next_slow:
                next_slow = now + 1.0
                location = location_in_use()
                camera_direct = direct_camera_users()

            if graph_changed:
                graph_changed = False
                nodes, links = graph_snapshot(objects)
                mic_users = microphone_users(nodes, links)
                camera_pw = camera_pipewire_users(nodes, links)

            emitter.emit(
                render_state(
                    mic_users,
                    unique(camera_pw + camera_direct),
                    location,
                )
            )
    finally:
        close_pw()
        try:
            selector.close()
        except Exception:
            pass


if __name__ == "__main__":
    run(main)
