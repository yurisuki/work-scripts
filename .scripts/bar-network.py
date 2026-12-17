#!/usr/bin/env python3
"""Waybar network indicator that stays visible when Wi-Fi is off.

Waybar's built-in network module hides itself when the radio is disabled;
this custom module always prints an icon: Ethernet, Wi-Fi signal, or the
Wi-Fi-off glyph (class `disabled`) so the entry stays clickable.
"""
import html
import json
import os
import subprocess

ICONS = ["󰤟", "󰤢", "󰤥", "󰤨"]


def nmcli(*args, timeout=3):
    try:
        proc = subprocess.run(
            ["nmcli", *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "LC_ALL": "C"},
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def split_terse(line):
    fields, current, escaped = [], [], False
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
    rows = []
    for line in text.splitlines():
        if not line:
            continue
        values = split_terse(line)
        values += [""] * (len(fields) - len(values))
        rows.append(dict(zip(fields, values)))
    return rows


def parse_kv(text):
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
        return ICONS[3]
    if signal >= 50:
        return ICONS[2]
    if signal >= 25:
        return ICONS[1]
    return ICONS[0]


def render():
    radio = parse_rows(
        nmcli("-t", "-f", "WIFI,WIFI-HW", "radio"), ["WIFI", "WIFI-HW"]
    )
    radio_on = bool(radio) and radio[0]["WIFI"] == "enabled"

    devices = parse_rows(
        nmcli("-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"),
        ["DEVICE", "TYPE", "STATE", "CONNECTION"],
    )
    ethernet = next(
        (
            d
            for d in devices
            if d["TYPE"] == "ethernet" and d["STATE"].startswith("connected")
        ),
        None,
    )
    wifi_device = next((d["DEVICE"] for d in devices if d["TYPE"] == "wifi"), "")

    if ethernet is not None:
        details = parse_kv(
            nmcli("-t", "-f", "IP4", "device", "show", ethernet["DEVICE"])
        )
        ip4 = details.get("IP4.ADDRESS[1]", "").split("/")[0]
        tooltip = " · ".join(
            part
            for part in ("Ethernet", ethernet["DEVICE"], ip4 or ethernet["CONNECTION"])
            if part
        )
        return {"text": "󰈀", "tooltip": html.escape(tooltip), "class": "connected"}

    if not wifi_device:
        return {"text": "󰖪", "tooltip": "No Wi-Fi device", "class": "disabled"}

    if not radio_on:
        return {
            "text": "󰖪",
            "tooltip": "Wi-Fi is off",
            "class": "disabled",
        }

    details = parse_kv(
        nmcli("-t", "-f", "GENERAL,IP4", "device", "show", wifi_device)
    )
    state = details.get("GENERAL.STATE", "")
    connected = state.startswith("100")
    ssid = details.get("GENERAL.CONNECTION", "")
    ip4 = details.get("IP4.ADDRESS[1]", "").split("/")[0]

    if not connected:
        return {
            "text": "󰖪",
            "tooltip": "Not connected",
            "class": "disconnected",
        }

    signal = None
    rows = parse_rows(
        nmcli(
            "-t", "-f", "IN-USE,SIGNAL",
            "device", "wifi", "list", "--rescan", "no", "ifname", wifi_device,
        ),
        ["IN-USE", "SIGNAL"],
    )
    active = next((r for r in rows if r["IN-USE"] == "*"), None)
    if active is not None:
        try:
            signal = int(active["SIGNAL"])
        except ValueError:
            signal = None

    parts = [ssid or "Wi-Fi"]
    if signal is not None:
        parts.append(f"{signal}%")
    if ip4:
        parts.append(ip4)
    return {
        "text": signal_icon(signal),
        "tooltip": html.escape(" · ".join(parts)),
        "class": "connected",
    }


if __name__ == "__main__":
    try:
        print(json.dumps(render(), ensure_ascii=False))
    except Exception:
        print(
            json.dumps(
                {"text": "󰖪", "tooltip": "Network unavailable", "class": "unavailable"},
                ensure_ascii=False,
            )
        )
