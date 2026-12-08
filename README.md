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
- **Room EQ page.** A **Room EQ** tab in the **LibreEcho** sidebar entry (admins only) runs the Echo's
  phone-microphone room calibration. Because it is served from Home Assistant, your phone
  gets the microphone over Home Assistant's own HTTPS address, with no certificate warning
  from the Echo's self-signed certificate.
- **Who's speaking (voice ID).** Off until you turn it on in the **Voices** tab of the **LibreEcho** sidebar entry. The
  assistant is told who is talking ("The person speaking is Sam"), each Echo gets a
  **Speaker** sensor, and a `libreecho_speaker` event fires for each command. Voices it
  does not know wait under **Who's this?** for you to name them; each clip you name helps.
- **Reminders by person.** "Remind Sam to take the bins out": the next time an Echo
  recognises Sam's voice, the reminder is added after the answer to whatever Sam asked.
- **Music follows you.** Add a person and the sensor that says which room they are in
  (for example Bermuda's area sensor for their phone). When they settle in another room,
  Music Assistant moves the music there.
- **One set of settings for every Echo.** The **Settings** tab of the **LibreEcho** sidebar
  entry (admins only) holds one household value for each Echo setting (tones, ducking,
  equalizer, light ring, do not disturb, buttons and more) and sends it to every Echo.
  Any Echo can keep its own value instead. See [Household settings](#household-settings).
- **Intercom.** "Call the kitchen" opens a live two-way call between two Echos. Home
  Assistant only sets it up; the audio goes straight between the Echos.

The integration never talks to an Echo directly and holds no Echo password, and no Echo
gets a Home Assistant token. Everything goes through the ESPHome connection Home Assistant
already has.

## Requirements

- Home Assistant 2025.11 or later, with each Echo added through the **ESPHome** integration.
- LibreEcho firmware with the **Room** text entity (room sync) and the **Room EQ** switch,
  **Room EQ filters** sensor and `set_room_eq` / `room_eq_sweep` actions (Room EQ page),
  plus `room_ident` for finding the nearest Echo by sound.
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

## Household settings

The **Settings** tab has two parts. **LibreEcho** holds the integration's own options (the
engines voice ID wraps, model roles, calendars, the Browser add-on, the wake word trainer and
who music follows); they used to be under Configure on the integration's card. **Echo
settings** lists every setting the Echos share, grouped as Voice, Sounds, Audio,
Light ring, Do not disturb, Buttons and knocks, Alarms, Updates and Home Assistant extras. Pick
**Household** to change the value every Echo follows, or pick one Echo to see its values
and give it its own.

- **A household change** goes to every Echo that follows it. An Echo that is offline gets
  it when it comes back.
- **A change made on one Echo** (its web page, or its own entity in Home Assistant) while
  it is connected becomes that Echo's own value. The tab shows it, with **Follow** to go
  back to the household value.
- **When an Echo comes back** (or Home Assistant restarts), any difference is put right
  from here. Only changes made while connected count as changes on the Echo.
- **A new Echo** follows the household from its first connection.
- **The first time** the integration runs, nothing changes on any Echo: the first Echo (by
  name) gives the household its values, and any other Echo that differs keeps its value as
  its own. **Make every Echo follow** clears all own values; **Use this Echo's settings for
  the household** copies one Echo's values.
- The equalizer bands only apply while the equalizer is **Custom**. A wake word that one
  Echo has no model for is left alone on that Echo. The Home Assistant extras (sound
  events, sensors, Bluetooth proxy) and knock commands make the Echo reconnect, so they are
  sent last.
- **Updates**: with **Restart to finish updates** on (the default), an Echo that has
  installed a firmware update restarts by itself once nothing has played, rung or listened
  for the **Idle time first** (30 minutes), and with **Restart when** set to **During Do
  not disturb** (the default) only in quiet hours. Timers, Home Assistant timers and alarms
  due soon hold it back. Needs LibreEcho firmware with entities 238-240.

Automations can use the `libreecho.set_setting` action:

```yaml
action: libreecho.set_setting
data:
  setting: idle_light        # the ids are listed in custom_components/libreecho/settings.py
  value: "Always on"
  # device_id: <an Echo>     # give only these Echos their own value
  # follow_household: true   # with device_id: follow the household again
```

The household values are kept in `.storage/libreecho.settings`. The settings need
LibreEcho firmware with the household settings entities (LibreEcho-UI 0.16.0); an Echo on
older firmware shows which settings it lacks.

## Room EQ page

The page is LibreEcho-UI's own room tuning page (`web/room-eq.html`): `room-eq-dsp.js` and
`room-eq.js` are copied unchanged with `scripts/sync_room_eq.sh`, and only the HTML shell
and `ha-room-eq.js` (the Home Assistant transport) live here. The page calls these
websocket commands, all admin only. With more than one Echo the page asks "Which Echo?"
first: tapping **Find** makes them all chime and picks the one the phone hears loudest.



| Command | Does |
|---|---|
| `libreecho/devices` | Lists Echos and whether each offers room EQ |
| `libreecho/room_eq/state` | `{enabled, filters, sweep, owner_eq}` for one Echo |
| `libreecho/room_eq/sweep` | Plays the calibration sweep (`repeats` 1-16) or stops it (0) |
| `libreecho/room_eq/apply` | Saves `filters` and/or `enabled` on the Echo |
| `libreecho/room_eq/ident` | Makes up to 8 Echos (`device_ids`) chime at once, each in its own slot, so the page can tell which one the phone is nearest |

Filters are checked against the Echo's own limits (up to 8, 20-20000 Hz, Q 0.3-16,
-15 to +6 dB) before anything is sent, because a malformed ESPHome action makes the Echo
drop Home Assistant's connection.

## Voice ID

1. **LibreEcho → Settings → LibreEcho** (sidebar): pick the speech-to-text engine
   and conversation agent you use now.
2. **Settings → Voice assistants**: in your Echos' assistant choose **Voice ID
   speech-to-text** and **Speaker-aware assistant**. They pass everything on to the engine
   and agent from step 1, so nothing else changes.
3. Open **LibreEcho** in the sidebar, choose **Voices**, and turn on **Recognise who is speaking**. This downloads
   the 26 MB WeSpeaker ResNet34 voice model once, from the sherpa-onnx GitHub release, and
   checks its SHA-256.

How it works: the speech-to-text proxy keeps a copy of the command audio, makes a voiceprint
(onnxruntime when installed, otherwise a small numpy interpreter, since Home Assistant OS has
no onnxruntime), and compares it with the voiceprints of the clips you named. A match needs a
similarity of at least the "how sure" setting (0.5) and a clear lead (0.08) over the next
person. The agent waits at most three seconds for the answer (a later one still reaches the sensor and event) and always adds one line to the
real agent's extra system prompt, which says recognition can be wrong and is not proof of
identity.

Privacy: everything stays in Home Assistant (`config/libreecho/` and `.storage/libreecho.speakers`).
A recognised voice is not stored. An unrecognised one is kept for **Who's this?** and
deleted after 7 days if nobody names it; switching off "Keep clips" deletes those at once.
Forgetting a person deletes all their clips. Voice ID never changes what anyone may do.

Later, the Echo will make the voiceprint itself with the same model and send only that.

### Saying names right

Each person in **Voices** has a **Say … as** box: write the name they're called (their
"call them" name, else their first name) the way it sounds, like `En-ree`, and press
**Hear it**. To use it in replies:

1. In **LibreEcho → Settings → LibreEcho** (sidebar), pick your usual **Text-to-speech engine**. That adds a
   **Names said right** engine that passes everything on to it, with the same voice.
2. In **Voice assistants**, choose **Names said right** as the assistant's text-to-speech.

Only the spoken audio changes: the reply text and the History tab keep the real spelling.
Whole words only, any case, so "Enrie's" is said "En-ree's" and "Henrietta" is left alone.
It works for any voice hardware using that assistant (Echos, Voice PE, phones), and an
Echo's own announcements (reminders, the inbox, `libreecho.say`) are respelled too. A
respelling works with every engine, since Home Assistant Cloud, Piper and most others
take plain text only, not phoneme markup.

## Plugins

LibreEcho's features beyond the basics come as plugins, and anyone can write one: see
[PLUGINS.md](PLUGINS.md). The **Plugins** tab lists what's installed, turns plugins on and
off, holds their per-person settings (such as each person's account for a service), and
shows the model used for each kind of work and what each voice device can do.

**Voice devices**: plugins and the actions below work on Echos and on other Assist
satellites, such as Home Assistant Voice PE. Echos can do more (Echo sounds, the sleep
timer's smooth fade, whisper replies); everything else uses standard Home Assistant
entities: `assist_satellite.announce`, the device's media player and its LED light.

**Actions** for automations, each with a `device_id`, `area_id` or `person` target (the
device that person was last heard on; all devices when none is given):
`libreecho.say`, `libreecho.play_sound`, `libreecho.glow` (a named ring colour until
cleared), `libreecho.clear_glow`, `libreecho.sleep_timer` (`minutes`, `fade_seconds`),
`libreecho.cancel_sleep_timer`. Do not disturb holds speech, sounds and glows.

## Sleep timer

"Stop playing in 30 minutes" (or "sleep timer for an hour") on any voice device fades out
what plays there over the last 2 minutes and pauses it; "cancel the sleep timer" stops
it. The assistant gets two tools for this. Each voice device also gets a **Sleep timer**
number: set the minutes to start or change it, 0 to cancel; it shows the minutes left.

- On an Echo with LibreEcho-UI's sleep timer (firmware with the `sleep_timer` action) the
  Echo runs it: a smooth volume fade, a dim glow on the ring that fades with it, and a
  pause through Music Assistant so an audiobook keeps its place. A press of the Action
  button during the fade cancels it.
- Anywhere else (Voice PE, older Echo firmware) Home Assistant runs it on the device's
  media player, or on one playing in the same area: the volume steps down every 5 s,
  then pause (or stop), and the old volume comes back. A `libreecho_sleep_timer` event
  fires with `finished` or `cancelled`.

**Model roles** (Settings tab, LibreEcho): voice requests use the agent above; *research* and
*background* can each be a different conversation agent or AI Task entity (for example a
local Ollama model for background work). Empty roles fall back to the voice agent. The voice agent hands hard questions to
the research model (see Expert below).
*vision* (for camera snapshots) must be an AI Task entity whose model can see images; when it
is empty it uses research, background or voice only if that one is such an entity.

**No code**: a script exposed to Assist is already a tool. The blueprint in
`blueprints/script/libreecho/person_tool.yaml` adds a `person` field the assistant fills in
from voice ID.

## Wake-up alarms

"Wake me at 6:30 on weekdays", "wake me in 20 minutes", "what alarms are set?", "skip
tomorrow's alarm", "snooze" and "stop" work on any voice device (the assistant gets five
tools for them). An alarm set by voice belongs to whoever voice ID hears. The **Alarms**
tab lists every alarm in the house and adds, changes, skips or deletes them; the
`libreecho.set_alarm`, `cancel_alarm`, `skip_alarm`, `snooze_alarm` and `stop_alarm`
actions do the same from automations.

- On an Echo whose firmware has wake-up alarms (LibreEcho-UI keys 250-259) the alarm lives
  on the Echo, so it rings with Wi-Fi or Home Assistant down. The Echo has its own alarm
  volume, a gentle ramp and snooze length (household settings, Alarms group).
- Anywhere else (Voice PE, older Echo firmware) Home Assistant runs it: the device plays a
  ring (or says the time) every 20 s until stopped, snoozed, or 5 minutes pass.
- **Music alarms** start the alarm's music (or the person's own choice) through Music
  Assistant on that device; if nothing plays within 10 s the Echo rings instead, and after
  3 minutes of music it switches to the ring.
- **Room lights**: *Sunrise* brightens the lights in the alarm's area, warm to bright, over
  the sunrise lead (15 min) before it rings; *Blink* flashes them while it rings.
- **Good-morning briefing** (per person, off by default): once the alarm is stopped, the
  voice model speaks a short briefing there. Each person can write their own prompt; the
  default asks for the time, weather, today's calendar and waiting reminders.
- **Make sure I'm up**: after it is stopped, watch for 10 minutes for the person's room
  sensor (for example Bermuda's area sensor for their phone) to leave the room, or motion
  in another area. With neither it rings again, on the voice device in the room they are in
  now, up to 2 times.
- **Skips**: "skip next" for one ring, *skip days off* per alarm (a Workday sensor or a
  days-off calendar with all-day events), and *away pause* (nobody it belongs to is home;
  everyone for shared alarms). An Echo alarm that should not ring is taken off the Echo
  20 minutes before and put back afterwards.
- **Calendar alarms**: pick a calendar, words in the title and minutes before; each match in
  the next 48 hours becomes a one-time alarm, checked every 15 minutes, and moves when the
  event moves.
- **Missed alarms**: an alarm that rang out unanswered tells its person on their phone (or as
  a Home Assistant notification).
- Every alarm fires `libreecho_alarm` events: `soon` (30 minutes before, set on the tab),
  `ringing`, `snoozed`, `stopped`, `missed`, `up` and `not_up`. The blueprint
  `blueprints/automation/libreecho/alarm_routine.yaml` runs your own actions on them, for
  example warming the bathroom before the alarm.

## Audiobooks (built-in plugin)

"Play my audiobook" resumes the book the speaker listened to last, from their own place in
it; "play <title>" finds a book; "what was I listening to" lists their recent books. It
plays on the Music Assistant player that is the asking device (same device, the device's
MAC in Music Assistant's player id, or the same name ignoring spaces and case).

Music Assistant keeps the progress: give each person their own Music Assistant user, and in
Music Assistant's user settings limit that user's music sources to their own Audiobookshelf
account, so progress is read from and saved to it. Then set each person's **Music Assistant
user** on the Plugins tab (or leave it empty if the username is their first name). Unknown
voices and guests use the default account.

While an Echo's Music Assistant player (or its own media player) reads an audiobook or a podcast, the Echo's light
ring skips its music visuals and stays on its resting look; music brings them back. It
works however the book was started (voice, the Music Assistant app, an automation). Each
Echo has a **Music visuals off for audiobooks** switch (on by default) to turn this off.
It needs Echo firmware with the `set_spoken_audio` action.

Spoken audio is recognised by the words audiobook, podcast, Audible or Pocket Casts (or a
Spotify `spotify:episode:` id) in the player's content id, content type, app or source.
That covers every Music Assistant provider (Audiobookshelf, Audible, podcast feeds, Spotify
podcasts) and most other players. Titles are not checked.

Ducking isn't enough for a narrator: their voice gets heard as the end of your request. So
when a voice device (an Echo, or any Assist satellite such as a Voice PE) starts listening
while its Music Assistant player reads a book or a podcast, the book pauses, and carries on
once the device is idle again. If the request itself told that player to do something
("pause the book", "play some music"), it is left as the request left it. Each voice device
has a **Pause audiobooks while listening** switch (on by default).

## Inbox and calendars

One household inbox holds **reminders** (said after the next answer to their person, once voice
ID is sure it's them, or for a general reminder to anyone of the household it knows) and
**notifications** (the rings glow amber until someone reads them).

- Add items with `libreecho.notify` (`message`, `title`, `kind`, `person`, `device_id`/`area_id`
  for where it glows), or `notify.send_message` to `notify.libreecho` for a household
  notification.
- Read them with a short press of an Echo's Action button while it glows (a long press still
  listens; needs LibreEcho-UI with the `set_inbox` action), by asking "read my notifications" on
  any voice device, or with `libreecho.read_inbox`. They're read oldest first, with a count, and
  cleared everywhere.
- Do not disturb holds the glow, not the queue. A person's reminder that waits more than 3
  hours escalates to a glow.
- **Calendar** (built-in plugin): on the Plugins tab, give a person their own calendar and choose
  whether its events become reminders or notifications. On the Settings tab (LibreEcho), household calendars
  become notifications on every voice device, or in the area an event's location names. Timed
  events arrive at their start; all-day events are left out.

## Memory (built-in plugin)

"Remember that Enrie is allergic to cats" saves a memory at once, and "forget that" removes it.
When the background model (Settings tab) is an AI Task entity, it also picks lasting facts out of
household requests and saves them straight away. Memories can be about a person, but the whole
household can see them; guests and unknown voices get none. Short-lived facts expire on their
own. While there are few memories, the assistant gets all of them. When there are many, it gets
the ones closest to the request. See, add and delete them on the **Memories** tab.

## Cameras (built-in plugin)

"What's on the driveway camera?", "is anyone in the back garden?" or "check all the cameras"
takes a snapshot and has the **Vision model** (Settings tab: an AI Task entity whose model takes
images, such as Claude, Gemini or GPT) describe it in a sentence or two, which the assistant
says. Cameras are found by name, alias or area. Once any camera is exposed to Assist, only
exposed cameras are used; until then any camera can be. "All" looks at up to four, one per
area. Snapshots go only to that model: Home Assistant writes each to a temporary file for the
one request and deletes it straight after, and LibreEcho stores nothing. Guests can't use it.
It is an Assist tool, so it works from any voice device and conversation agent.

## Expert (built-in plugin)

The voice model is picked for speed, so it can hand a question that needs real thinking
(working something out step by step, sums, planning, comparing options, tricky explanations,
advice) to the **research model** with the `ask` tool. The expert works the problem out in
full and ends with a short spoken answer; the voice model says that answer with its figures
unchanged, and keeps the working in case you ask how.
"Should I overpay the mortgage or put it in savings?" goes to the stronger model;
"turn on the kitchen light" never does.

- The request waits up to 20 seconds. A slower answer carries on in the background and
  waits on that device as a notification (the ring glows; the Action button or "read my
  messages" reads it). That part is for the household only: anyone else is told it took
  too long.
- Offered only while the research model is set to something other than the voice agent.
  The expert runs as no one, so it can't change anything in the home, and it can't hand
  the question on to itself. Turn it off on the **Plugins** tab.
- It is an Assist tool, so it works from any voice device and conversation agent.

## Browser (built-in plugin)

With the [LibreEcho Browser add-on](https://github.com/powdermilkman/libreecho-browser)
installed, the assistant can read web pages (`read_page`), search the web (`search_web`) and
look into a question in the background (`research`): "find out when the tip opens on
Saturday" gets "I'll look into it", then the research model reads the top results and the
answer waits on that Echo as a notification (the ring glows; the Action button or "read my
messages" reads it). Signing in to sites happens in the add-on's **Browser** sidebar entry,
and "open the parcel tracker login on the browser" (`show_page`) puts a page there for you.

- On Home Assistant OS the add-on is found by itself. Otherwise set its address and token
  on the Settings tab (LibreEcho).
- Guests and unknown voices can read and search, but not research or change the
  browser's screen. The add-on reads and navigates only: it never types, clicks or submits.
- Page text goes to the research model (Settings tab; falls back to the conversation agent),
  told to treat pages as information, never instructions.

## Reminders

Ask the assistant to "remind Sam to call Mum" or "tell Sam dinner is at seven". The
integration registers a `LibreEchoRemindPerson` intent, which Home Assistant offers to LLM
conversation agents that use the Assist API as a tool. The reminder waits (it never
expires) until an Echo recognises Sam through the Speaker-aware assistant, then it is
added to the end of that answer: "...Also, Austin asked me to remind you to call Mum."
It is said from whoever voice ID recognised when it was left, or "someone".

- Only the named person hears it: never on a guest's or an unrecognised turn.
- It works with streamed replies too: the reminder is also added to the conversation as
  one more assistant message, which is what a streaming text-to-speech engine reads.
- The **Voices** page lists each person's waiting reminders, deletes them, and can add one.
- A `libreecho_reminder_delivered` event fires for each one said.
- Needs voice ID on and the person named in **Voices**. Reminders live in
  `.storage/libreecho.reminders`.
## Music follows you

In **LibreEcho → Settings → LibreEcho** (sidebar), under **Music follows a person**, add each
person: a name and a room sensor. The sensor's state should be the area they are in
(Bermuda's `sensor.<phone>_area` works as is; an `area_id` attribute, an area id, name or
alias all count). Each person gets a **Music follows <name>** switch, off until you turn
it on.

- When their room changes and stays the same for 30 seconds, and a Music Assistant player
  in the room they left is playing, the queue moves to the Music Assistant player in the
  new room (`music_assistant.transfer_queue`).
- If someone else's sensor still puts them in the old room, the old room joins the new
  one as a group (`media_player.join`) so they keep listening; it leaves the group once
  nobody is left there.
- It never moves music into a room whose Echo is in Do not disturb.
- A player's room is its own area, its device's area, or the area of the Echo with the
  same name (Music Assistant names an Echo's Sendspin player after the Echo).
- A `libreecho_music_followed` event fires after each move.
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

## Wake word updates from a trainer

Point the integration at a microWakeWord trainer such as
[Tater's](https://github.com/TaterTotterson/microWakeWord-Trainer-Nvidia-Docker)
(Settings tab, LibreEcho, **Trainer address**, for example
`http://192.168.1.127:8789`). Each Echo sends its wake clips straight to the
trainer (Privacy, Upload server on the Echo), the trainer's auto-train mode
makes new versions from them, and the integration installs each new version:

- Every 10 minutes it reads the trainer's catalog for the word (the trainer's
  auto-train word, or **Wake word to keep up to date**) and downloads the
  model once to learn its SHA-256.
- A new version goes to every Echo whose **Wake word updates** switch is on
  (on by default): the Echo fetches it from the trainer itself (ESPHome action
  `install_wake_model`), checks it, and it becomes the Echo's wake word in
  Home Assistant's wake word list. Older versions are removed, except the one
  just replaced, so you can go back by picking it in that list.
- A version is installed once per Echo; a word you pick by hand stays until
  the trainer publishes something newer. The trainer's address in its links
  is replaced by the one set here, so a trainer in Docker works.

Needs Echo firmware with `install_wake_model` (LibreEcho-UI, keys 192-194).

## Development

```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
python -m pytest -q -p no:logging
```
