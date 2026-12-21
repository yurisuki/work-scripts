# Violet Night bar

- Network left-click and Super+W: open or focus the same centered nmtui terminal.
- Audio left-click: open the volume sidebar with output, microphone, and
  per-application volume/mute controls; wheel changes volume. App rows show
  the current MPRIS title/artist when one stream can be matched safely (not
  when multiple streams share the same browser audio process). Click a device
  selector to change output/input, or a port pill to switch between available
  speakers/headphones. Ports reported unavailable by PipeWire are hidden.
  Right-click mutes the output.
- Brightness: wheel changes by 5%; requests are coalesced by a single worker.
  The slider has been removed. DDC/CI hardware still has its own write latency.
- Clock: system locale from /etc/locale.conf, optionally overridden by
  ~/.config/locale.conf, rendered by ~/.scripts/bar-start.py at login.
  Hover for the built-in calendar; click for Calcure in Kitty. Install Calcure with `uv tool install calcure` or `yay -S calcure`.
- Laptop battery: automatically hidden when absent. Bluetooth appears only while
  a device is connected, showing its name and battery percentage when BlueZ reports it.
  Hover to see all connected devices; click or press Super+B to open or focus bluetui.
- Super+Shift+B toggles the bar.
- Printer: a purple printer icon with the job count appears only while CUPS has
  unfinished jobs. Click it to open Print Settings (system-config-printer).
- Night light: the moon next to brightness is dim from 17:00 to 07:00, purple
  whenever hyprsunset is warming the screen to 4000 K, and hidden during the day
  when inactive. Click to toggle (Super+Shift+N).
- Network, audio and brightness share one status group.
- Privacy indicators: coloured dots appear just left of the clock while in use —
  orange for the microphone, green for the camera and blue for location. Hover
  to see the applications. Three fixed dot slots are always reserved, so the
  clock and music never shift when indicators appear. Microphone/camera capture
  is read from PipeWire (plus direct V4L2 camera opens); location uses GeoClue
  when available.
- Super+Ctrl+R reloads Hyprland and refreshes Waybar configuration, locale and CSS.
- Workspaces: 1–5 always visible; 6–10 appear only when selected or occupied.
  Mouse wheel cycles persistent and existing workspaces.
- Workspace state is cached by one event-socket listener launched alongside Waybar;
  widgets read the cache only at startup and after workspace/window events.
- Clipboard: Super+V; Shift+Delete removes a selected item; Ctrl+Delete clears all history after confirmation (Super+Shift+V also works).
- Notifications: the bell and count turn purple as soon as one notification is
  pending, and stay lavender when there are none.
- Work mode: Super+Ctrl+F enables DND and prevents idle locking/blanking.
  It also turns the notification icon red with an underline and panel behind it.
  Hover it for focus status; its normal notification count and click actions remain available.
  Turning it off restores the earlier DND state.

## Weather

Left-click the weather icon for the full colored wttr.in report, including the
three-day forecast, in a floating terminal below the bar.
Press Enter to close it. Right-click to edit ~/.config/waybar/weather.json:

```json
{"location": "Praha", "units": "m"}
```

Use a city, address supported by wttr.in, or latitude,longitude. Empty location
means no network request. `m` selects Celsius, `u` Fahrenheit. The configured
bar reading is fetched every 30 minutes at most, with a shared cache across
monitors. Opening the forecast makes a separate request to wttr.in for the configured location. A failed request keeps the previous reading marked offline.

Hyprlock displays the same temperature and conditions in the upper-right corner,
with the configured location name, matching the bar and forecast. It checks
the shared cache every minute and uses the same 30-minute fetch interval. Cached
weather remains visible with an offline label if a refresh fails.

Restart the bar after locale changes with Super+Ctrl+R, or log in again.
Waybar restarts automatically after an exit; startup errors are saved to
~/.local/state/waybar/session.log (or under $XDG_STATE_HOME).
Dependencies: waybar, kitty, networkmanager,
wiremix, bluez, bluetui, brightnessctl, ddcutil, python.

Clipboard image entries show cached 64 px previews in Rofi. Original image data is
copied on Enter; Shift+Delete removes the selected entry and its preview. Ctrl+Delete clears the whole history after confirmation. Thumbnails
are kept only in the session runtime directory.

Enter the place name normally, including Czech diacritics. Both the bar and forecast
normalize the service query automatically (lowercase, without diacritics), while
preserving the original display name. No separate coordinates are needed. A failed
forecast request shows the last successful forecast for the same query and units,
with its age and an offline label.
