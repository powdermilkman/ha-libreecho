# LibreEcho for Home Assistant

A companion integration for Echos running [LibreEcho](https://github.com/powdermilkman/LibreEcho-UI).
Each Echo is already connected to Home Assistant through the ESPHome integration; this
adds the things ESPHome alone cannot do:

- **Room sync.** The Echo's room and its Home Assistant area stay in step both ways.
  Move the Echo to another area in Home Assistant and the Echo knows its new room; set
  the room on the Echo and the device moves to the matching area (by name or alias).
  Renaming an area renames the room on every Echo in it.
- **Setup prompts.** An Echo with no room shows up in **Settings → Repairs** asking which
  room it is in. An Echo that names a room Home Assistant has no area for offers to create
  it. An Echo whose firmware is too old for room sync says so.
- **Room EQ page.** A **Room EQ** page in the sidebar (admins only) runs the Echo's
  phone-microphone room calibration. Because it is served from Home Assistant, your phone
  gets the microphone over Home Assistant's own HTTPS address, with no certificate warning
  from the Echo's self-signed certificate.
- **Intercom.** "Call the kitchen" opens a live two-way call between two Echos. Home
  Assistant only sets it up; the audio goes straight between the Echos.

The integration never talks to an Echo directly and holds no Echo password, and no Echo
gets a Home Assistant token. Everything goes through the ESPHome connection Home Assistant
already has.

## Requirements

- Home Assistant 2025.11 or later, with each Echo added through the **ESPHome** integration.
- LibreEcho firmware with the **Room** text entity (room sync) and the **Room EQ** switch,
  **Room EQ filters** sensor and `set_room_eq` / `room_eq_sweep` actions (Room EQ page).
- For the Room EQ page on a phone: Home Assistant reachable over HTTPS (for example Home
  Assistant Cloud, or your own certificate). Browsers only allow the microphone on HTTPS.

## Install

1. In HACS, open the menu, choose **Custom repositories**, add
   `https://github.com/powdermilkman/ha-libreecho` as an **Integration**, then download
   **LibreEcho**.
2. Restart Home Assistant.
3. **Settings → Devices & services → Add integration → LibreEcho.** One entry covers every
   Echo.

## How the room sync decides

- At start, an Echo that already has an area keeps it, and the Echo is told that room.
- An Echo with no area takes the room set on the Echo, if an area matches.
- With neither, Repairs asks.
- After that, whichever side changes last wins. Writes are skipped when both sides already
  agree, so the two never loop.

The Echo stores at most 48 bytes, on one line, without quotes or backslashes, so a long or
unusual area name is shortened for the Echo and still matched back to its area.

## Room EQ page

The page is LibreEcho-UI's own room tuning page (`web/room-eq.html`): `room-eq-dsp.js` and
`room-eq.js` are copied unchanged with `scripts/sync_room_eq.sh`, and only the HTML shell
and `ha-room-eq.js` (the Home Assistant transport) live here. The page calls these
websocket commands, all admin only:

| Command | Does |
|---|---|
| `libreecho/devices` | Lists Echos and whether each offers room EQ |
| `libreecho/room_eq/state` | `{enabled, filters, sweep, owner_eq}` for one Echo |
| `libreecho/room_eq/sweep` | Plays the calibration sweep (`repeats` 1-16) or stops it (0) |
| `libreecho/room_eq/apply` | Saves `filters` and/or `enabled` on the Echo |

Filters are checked against the Echo's own limits (up to 8, 20-20000 Hz, Q 0.3-16,
-15 to +6 dB) before anything is sent, because a malformed ESPHome action makes the Echo
drop Home Assistant's connection.

## Intercom

Say "call the kitchen" to an Echo. The integration registers a `LibreEchoCall` intent,
which Home Assistant offers to LLM conversation agents as a tool, and two actions for
dashboards and automations: `libreecho.call` (from an Echo, to a room) and
`libreecho.hang_up`.

It finds the Echo in that area (by name or alias), checks it is online, not on a call and
not in Do not disturb, makes a random session token, and calls the ESPHome action
`intercom_start` on both Echos with each other's address. The Echos then stream audio
straight to each other on UDP port 6055; Home Assistant is not in the audio path. The call
connects straight away (like a drop-in) with a tone and the ring on the called Echo.
Saying "stop", pressing the Action button, or a minute of silence on both ends hangs up.

Needs LibreEcho firmware with calls (the `intercom_start` action and the call state
sensor); older firmware gets "needs a firmware update for calls".

## Development

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
python -m pytest -q -p no:logging
```
