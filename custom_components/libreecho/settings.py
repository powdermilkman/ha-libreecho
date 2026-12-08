"""One set of settings for every Echo in the house, with per-Echo exceptions.

Each Echo offers its settings as ESPHome config entities (switches, numbers,
selects and times; LibreEcho-UI src/adapter/esphomed.c and
esphomed_household.inc). This module keeps one *household* value per setting
in ``.storage/libreecho.settings`` and pushes it to every Echo that follows
it. An Echo can keep its *own* value for any setting instead.

Rules (approved with the design, 2026-12-07):

* Changing the household value sends it to every Echo that follows it. An Echo
  that is offline gets it when it comes back.
* When an Echo comes back (or Home Assistant starts), any difference is put
  right from here: the household (or that Echo's own value) wins. Only a
  change made while the Echo is connected counts as a change on the Echo.
* A change made on one Echo (its web UI, a button, an automation on that
  entity) while it is connected becomes that Echo's own value. The Settings
  tab shows it, with a way to follow the household again.
* Writes from here are remembered for a few seconds, so the Echo reporting
  them back is not mistaken for a change on the Echo.
* A new Echo follows the household for everything from its first connection.
* On the very first run nothing is changed on any Echo: the first Echo to
  report a setting gives the household its value, and any Echo that already
  differs keeps its value as its own. "Make every Echo follow" clears those.
* Writes go to each Echo one at a time, waiting for the Echo to report the new
  value, because the Echo serves daemon-backed settings from a few job slots.

The equaliser bands only apply while the equaliser is set to Custom: any
other choice sets the bands itself, so they are neither compared nor sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import time as dt_time
import logging
import time
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import (
    Event,
    EventStateChangedData,
    HomeAssistant,
    ServiceCall,
    State,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .devices import ESPHOME_DOMAIN, echo_devices, is_echo, matches_object_id

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = f"{DOMAIN}.settings"
STORAGE_VERSION = 1
SAVE_DELAY = 2
# How long a value sent from here is expected back before a different report
# counts as a change on the Echo.
OWN_WRITE_SECONDS = 10.0
# How long one write waits for the Echo to report it before the next is sent.
WRITE_TIMEOUT = 5.0
SERVICE_SET_SETTING = "set_setting"

SWITCH, NUMBER, SELECT, TIME = "switch", "number", "select", "time"
GROUPS = (
    ("voice", "Voice"),
    ("sounds", "Sounds"),
    ("audio", "Audio"),
    ("light", "Light ring"),
    ("dnd", "Do not disturb"),
    ("buttons", "Buttons and knocks"),
    ("alarms", "Alarms"),
    ("updates", "Updates"),
    ("ha", "Home Assistant extras"),
)


@dataclass(frozen=True, slots=True)
class Setting:
    """One setting every Echo has, and how its entity is found."""

    id: str
    label: str
    group: str
    domain: str
    # The Echo's ESPHome object id, or for Home Assistant's own satellite
    # selects the suffix of the unique id ("<mac>-<suffix>").
    object_id: str
    ha_select: bool = False
    min: float | None = None
    max: float | None = None
    step: float | None = None
    unit: str = ""
    options: tuple[str, ...] = ()
    # Firmware ESPHome entities that make the Echo reconnect when changed.
    restarts: bool = False
    # Help text; HELP below is the usual place for it and wins.
    description: str = ""
    # An older object id the same entity had.
    alt: str = ""


ACTIONS = ("Play a sound", "Start listening", "Play or pause", "Next track", "Previous track", "Do nothing")
EQ_PRESETS = ("Flat", "Bass boost", "Treble boost", "Vocal", "Loudness", "Late night", "Warm", "Custom")
EQ_BAND = {"domain": NUMBER, "min": -6.0, "max": 6.0, "step": 0.5, "unit": "dB"}

SETTINGS: tuple[Setting, ...] = (
    # Voice
    Setting("wake_word", "Wake word", "voice", SWITCH, "wake_word"),
    Setting("ha_wake_word", "Wake word phrase", "voice", SELECT, "wake_word", ha_select=True),
    Setting("wake_word_sensitivity", "Wake word sensitivity", "voice", NUMBER, "wake_word_sensitivity",
            min=0, max=100, step=1),
    Setting("stop_word_sensitivity", "Stop word sensitivity", "voice", NUMBER, "stop_word_sensitivity",
            min=0, max=100, step=1),
    Setting("ha_assistant", "Assistant", "voice", SELECT, "pipeline", ha_select=True),
    Setting("ha_finished_speaking", "Finished speaking detection", "voice", SELECT, "vad_sensitivity",
            ha_select=True),
    Setting("follow-up_listen_time", "Follow-up listen time", "voice", NUMBER, "follow-up_listen_time",
            min=2, max=15, step=1, unit="s"),
    Setting("noise_suppression", "Noise suppression", "voice", SWITCH, "noise_suppression"),
    Setting("reply_volume", "Reply volume", "voice", NUMBER, "reply_volume", min=0, max=100, step=1, unit="%"),
    Setting("whisper_replies", "Whisper replies", "voice", SWITCH, "whisper_replies"),
    Setting("whisper_volume", "Whisper volume", "voice", NUMBER, "whisper_volume",
            min=10, max=100, step=1, unit="%"),
    # Sounds
    Setting("voice_sounds", "Voice sounds", "sounds", SWITCH, "voice_sounds"),
    Setting("listen_tone", "Listen tone", "sounds", SWITCH, "listen_tone"),
    Setting("follow-up_tone", "Follow-up tone", "sounds", SWITCH, "follow-up_tone"),
    Setting("end_tone", "End tone", "sounds", SWITCH, "end_tone"),
    Setting("error_tone", "Error tone", "sounds", SWITCH, "error_tone"),
    Setting("button_tones", "Button tones", "sounds", SWITCH, "button_tones"),
    # Audio
    Setting("ducking_level", "Ducking level", "audio", NUMBER, "ducking_level", min=0, max=100, step=1, unit="%"),
    Setting("volume_leveling", "Volume leveling", "audio", SWITCH, "volume_leveling"),
    Setting("speaker_boost", "Speaker boost", "audio", SELECT, "speaker_boost", options=("Off", "+3 dB", "+6 dB")),
    Setting("equalizer", "Equalizer", "audio", SELECT, "equalizer", options=EQ_PRESETS),
    Setting("equalizer_bass", "Bass", "audio", object_id="equalizer_bass", **EQ_BAND),
    Setting("equalizer_low_mid", "Low mid", "audio", object_id="equalizer_low_mid", **EQ_BAND),
    Setting("equalizer_high_mid", "High mid", "audio", object_id="equalizer_high_mid", **EQ_BAND),
    Setting("equalizer_treble", "Treble", "audio", object_id="equalizer_treble", **EQ_BAND),
    # Light ring
    Setting("led_brightness", "LED brightness", "light", NUMBER, "led_brightness", min=0, max=100, step=1, unit="%"),
    Setting("idle_light", "Idle light", "light", SELECT, "idle_light", options=("Off", "Indicator", "Always on")),
    Setting("idle_light_auto-off", "Idle light auto-off", "light", SELECT, "idle_light_auto-off",
            options=("Never", "5 minutes", "10 minutes", "30 minutes", "1 hour")),
    Setting("music_visualizer", "Music visualizer", "light", SWITCH, "music_visualizer"),
    Setting("music_style", "Music style", "light", SELECT, "music_style",
            options=("Lively", "Tide", "Breathe", "Drift", "Bands")),
    Setting("speech-reactive_ring", "Speech-reactive ring", "light", SWITCH, "speech-reactive_ring"),
    Setting("speech_style", "Speech style", "light", SELECT, "speech_style", options=("Glow", "Bloom", "Drift")),
    Setting("ring_points_at_talker", "Ring points at talker", "light", SWITCH, "ring_points_at_talker"),
    # Do not disturb
    Setting("do_not_disturb_schedule", "Schedule", "dnd", SWITCH, "do_not_disturb_schedule"),
    Setting("do_not_disturb_start", "Starts", "dnd", TIME, "do_not_disturb_start"),
    Setting("do_not_disturb_end", "Ends", "dnd", TIME, "do_not_disturb_end"),
    Setting("ring_while_quiet", "Ring while quiet", "dnd", SELECT, "ring_while_quiet",
            alt="do_not_disturb_ring"),
    Setting("quiet_brightness", "Quiet brightness", "dnd", NUMBER, "quiet_brightness",
            min=0, max=100, step=1, unit="%", alt="do_not_disturb_brightness"),
    Setting("do_not_disturb_indicator", "Indicator", "dnd", SWITCH, "do_not_disturb_indicator"),
    Setting("announcements_during_do_not_disturb", "Announcements", "dnd", SWITCH,
            "announcements_during_do_not_disturb"),
    # Buttons and knocks
    Setting("action_button_press", "Action button press", "buttons", SELECT, "action_button_press", options=ACTIONS),
    Setting("action_button_long_press", "Action button long press", "buttons", SELECT, "action_button_long_press",
            options=(*ACTIONS, "Same as a press")),
    Setting("knock_commands", "Knock commands", "buttons", SWITCH, "knock_commands", restarts=True),
    # Alarms
    Setting("sunrise_alarm_lead", "Sunrise alarm lead", "alarms", NUMBER, "sunrise_alarm_lead",
            min=0, max=30, step=1, unit="min"),
    # Wake-up alarms (firmware keys 256-258)
    Setting("alarm_volume", "Alarm volume", "alarms", NUMBER, "alarm_volume", min=0, max=100, step=1, unit="%"),
    Setting("alarm_volume_ramp", "Alarm volume ramp", "alarms", NUMBER, "alarm_volume_ramp",
            min=0, max=300, step=1, unit="s"),
    Setting("snooze_length", "Snooze length", "alarms", NUMBER, "snooze_length", min=1, max=30, step=1, unit="min"),
    # Updates (firmware keys 238-240)
    Setting("auto_restart_for_updates", "Restart to finish updates", "updates", SWITCH, "auto_restart_for_updates"),
    Setting("auto_restart_when", "Restart when", "updates", SELECT, "auto_restart_when",
            options=("When idle", "During Do not disturb")),
    Setting("auto_restart_idle_time", "Idle time first", "updates", NUMBER, "auto_restart_idle_time",
            min=5, max=240, step=1, unit="min"),
    # Home Assistant extras (each makes the Echo reconnect when changed)
    Setting("sound_events", "Sound events", "ha", SWITCH, "sound_events", restarts=True),
    Setting("voice_heard_sensor", "Voice heard sensor", "ha", SWITCH, "voice_heard_sensor", restarts=True),
    Setting("room_level_sensor", "Room level sensor", "ha", SWITCH, "room_level_sensor", restarts=True),
    Setting("sound_activity_sensor", "Sound activity sensor", "ha", SWITCH, "sound_activity_sensor", restarts=True),
    Setting("speech_text_sensors", "Speech text sensors", "ha", SWITCH, "speech_text_sensors", restarts=True),
    Setting("bluetooth_proxy", "Bluetooth proxy", "ha", SWITCH, "bluetooth_proxy", restarts=True),
)
# What each setting does, shown behind the (?) next to it on the Settings tab.
HELP: dict[str, str] = {
    "wake_word": "Listen for the wake word at all. Off, the Echo only listens when you press its Action button.",
    "ha_wake_word": "Which wake word the Echo listens for. An Echo that has no model for the word picked keeps its own.",
    "wake_word_sensitivity": "How readily the wake word is heard. Higher catches more quiet or distant requests but wakes "
                             "by mistake more often.",
    "stop_word_sensitivity": "How readily \"stop\" is heard while an alarm, timer or reply is playing. Higher stops more "
                             "easily but may stop by mistake.",
    "ha_assistant": "The Home Assistant voice assistant (pipeline) the Echo uses: its speech-to-text, conversation "
                    "agent and voice.",
    "ha_finished_speaking": "How long a pause Home Assistant waits for before deciding you've finished speaking. "
                            "Relaxed suits slow speakers; aggressive answers sooner.",
    "follow-up_listen_time": "After a reply that asks a question, how many seconds the Echo keeps listening for your "
                             "answer without the wake word.",
    "noise_suppression": "Cleans background noise (fans, TV hum) out of what the microphones hear before it is sent "
                         "for speech-to-text.",
    "reply_volume": "Volume of spoken replies, separate from the music volume.",
    "whisper_replies": "When you whisper a request, the reply is spoken quietly too, at the whisper volume.",
    "whisper_volume": "How loud replies to whispered requests are, as a share of the reply volume.",
    "voice_sounds": "All of the voice tones below at once: off silences every listening and reply tone.",
    "listen_tone": "A short tone when the Echo starts listening after the wake word.",
    "follow-up_tone": "A tone when the Echo keeps listening for your answer to its question.",
    "end_tone": "A tone when the Echo stops listening.",
    "error_tone": "A tone when a request fails or nothing was heard.",
    "button_tones": "Clicks when you press the Echo's buttons.",
    "ducking_level": "How loud music stays while the Echo listens or talks, as a share of its normal volume. "
                     "Lower is quieter.",
    "volume_leveling": "Evens out loud and quiet songs and sources so you don't reach for the volume between them.",
    "speaker_boost": "Extra loudness for the small speaker. Higher boosts can sound harsher at full volume.",
    "equalizer": "A tone preset. Custom uses the four bands below.",
    "equalizer_bass": "Low end, the bass. Used only when the equalizer is Custom.",
    "equalizer_low_mid": "Lower mids: body and warmth. Used only when the equalizer is Custom.",
    "equalizer_high_mid": "Upper mids: voice clarity and presence. Used only when the equalizer is Custom.",
    "equalizer_treble": "Highs: sparkle and detail. Used only when the equalizer is Custom.",
    "led_brightness": "Brightness of the light ring for everything it shows.",
    "idle_light": "What the ring shows when nothing is happening: nothing, a small indicator, or a steady glow.",
    "idle_light_auto-off": "Turns the idle light off after this long without activity.",
    "music_style": "How the ring moves with music. Lively dances to every beat; Tide, Breathe and Drift are calmer "
                   "and take their colours from the album art; Bands gives each album colour its own segment, "
                   "pulsing with its own part of the sound, bass to treble.",
    "music_visualizer": "The ring moves with the music while something plays.",
    "speech-reactive_ring": "The ring glows with the loudness of spoken replies, so you can see the Echo talking.",
    "speech_style": "How the ring reacts to spoken replies: Glow brightens evenly, Bloom grows from the centre, "
                    "Drift moves around the ring.",
    "ring_points_at_talker": "While listening, the ring lights up on the side your voice comes from.",
    "do_not_disturb_schedule": "Turns do not disturb on and off by itself at the times below every day.",
    "do_not_disturb_start": "When scheduled do not disturb starts.",
    "do_not_disturb_end": "When scheduled do not disturb ends.",
    "ring_while_quiet": "What the light ring does while do not disturb is on.",
    "quiet_brightness": "Ring brightness while do not disturb is on.",
    "do_not_disturb_indicator": "A dim mark on the ring while do not disturb is on, so you can tell it is on.",
    "announcements_during_do_not_disturb": "Let announcements through while do not disturb is on.",
    "action_button_press": "What a short press of the Action button does.",
    "action_button_long_press": "What holding the Action button does.",
    "knock_commands": "Knocking on the Echo works as a command, and each knock pattern shows up in Home "
                      "Assistant as a Knock event. The Echo reconnects to Home Assistant when this changes.",
    "sunrise_alarm_lead": "Minutes before an alarm that the ring starts slowly brightening, like a sunrise. 0 is off; "
                          "otherwise at least 5.",
    "alarm_volume": "How loud alarms ring, whatever the Echo's volume is. 0 keeps the Echo's own volume.",
    "alarm_volume_ramp": "Seconds an alarm takes to rise from quiet to the alarm volume. 0 rings at full "
                         "volume straight away.",
    "snooze_length": "Minutes a snooze lasts (Action button, Home Assistant's Snooze button, or by voice).",
    "auto_restart_for_updates": "Restart by itself once an installed update is waiting and the Echo is idle, so "
                                "the update takes effect without you restarting it.",
    "auto_restart_when": "When idle restarts at the first idle moment; During Do not disturb also waits for quiet "
                         "hours.",
    "auto_restart_idle_time": "How long nothing plays, rings or listens before the restart.",
    "sound_events": "Recognises sounds such as a smoke alarm, glass breaking or a dog barking and reports them to "
                    "Home Assistant. The Echo reconnects when this changes.",
    "voice_heard_sensor": "A binary sensor that turns on when someone talks near the Echo, for presence automations. "
                          "No audio leaves the Echo.",
    "room_level_sensor": "A sensor with the room's sound level in dB.",
    "sound_activity_sensor": "Sensors for how much sound and movement the Echo hears over time, for example while "
                             "someone sleeps.",
    "speech_text_sensors": "Text sensors with the last wake word, what was heard and the reply. Off keeps transcripts "
                           "out of Home Assistant's history.",
    "bluetooth_proxy": "Lets Home Assistant reach Bluetooth devices near this Echo (sensors, locks, phones for room "
                       "presence).",
}
BY_ID: dict[str, Setting] = {s.id: s for s in SETTINGS}
# Settings that make the Echo reconnect go last, so the others are not lost.
SEND_ORDER = {s.id: (s.restarts, i) for i, s in enumerate(SETTINGS)}
EQ_BANDS = frozenset(("equalizer_bass", "equalizer_low_mid", "equalizer_high_mid", "equalizer_treble"))


def _ha_select_suffix(unique_id: str) -> str | None:
    """"<mac>-<suffix>" for Home Assistant's own satellite selects."""
    if "/" in unique_id or "-" not in unique_id:
        return None
    return unique_id.split("-", 1)[1]


@callback
def echo_setting_entities(entities: list[er.RegistryEntry]) -> dict[str, str]:
    """Setting id -> entity id, for one Echo's registry entries."""
    found: dict[str, str] = {}
    for entity in entities:
        if entity.platform != ESPHOME_DOMAIN:
            continue
        suffix = _ha_select_suffix(entity.unique_id)
        for setting in SETTINGS:
            if setting.id in found or entity.domain != setting.domain:
                continue
            if setting.ha_select:
                if suffix == setting.object_id:
                    found[setting.id] = entity.entity_id
            elif matches_object_id(entity.unique_id, setting.object_id) or (
                setting.alt and matches_object_id(entity.unique_id, setting.alt)
            ):
                found[setting.id] = entity.entity_id
    return found


def from_state(setting: Setting, state: State | None) -> Any:
    """A setting's value from its entity's state; None while unknown."""
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN, ""):
        return None
    if setting.domain == SWITCH:
        return state.state == "on"
    if setting.domain == NUMBER:
        try:
            return float(state.state)
        except ValueError:
            return None
    return state.state


def same(a: Any, b: Any) -> bool:
    """Whether two values are the same setting value."""
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    return a == b


def coerce(setting: Setting, value: Any, state: State | None = None) -> Any:
    """Check and normalise a value given for a setting; raises vol.Invalid."""
    if setting.domain == SWITCH:
        return cv.boolean(value)
    if setting.domain == NUMBER:
        number = vol.Coerce(float)(value)
        attrs = state.attributes if state is not None else {}
        low = attrs.get("min", setting.min)
        high = attrs.get("max", setting.max)
        if (low is not None and number < low) or (high is not None and number > high):
            raise vol.Invalid(f"{setting.label} goes from {low:g} to {high:g}")
        return number
    if setting.domain == TIME:
        parsed: dt_time = cv.time(value)
        return parsed.strftime("%H:%M:%S")
    text = cv.string(value)
    if setting.options and text not in setting.options:
        raise vol.Invalid(f"{setting.label} is one of: {', '.join(setting.options)}")
    return text


@dataclass
class _EchoTrack:
    """What the sync knows about one Echo right now."""

    device_id: str
    entities: dict[str, str] = field(default_factory=dict)
    queue: list[str] = field(default_factory=list)
    worker: asyncio.Task | None = None


class HouseholdSettings:
    """The household's settings and the sync to every Echo."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Set up; call async_load and then async_start."""
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.household: dict[str, Any] = {}
        # device id -> {"own": {setting: value}, "adopt": bool, "seen": [setting]}
        self.echoes: dict[str, dict[str, Any]] = {}
        self._first_run = False
        self._tracks: dict[str, _EchoTrack] = {}
        self._by_entity: dict[str, tuple[str, str]] = {}
        self._tracker: Callable[[], None] | None = None
        self._unsubs: list[Callable[[], None]] = []
        # (device id, setting) -> (value sent, until)
        self._sent: dict[tuple[str, str], tuple[Any, float]] = {}
        self._waiters: dict[tuple[str, str], asyncio.Event] = {}
        self._stopped = False
        # Hide the setting entities this tab manages from the Echos' device
        # pages (still settable, unlike disabled). Entities hidden here are
        # remembered, so one a person shows again stays shown.
        self.hide = True
        self._hidden: set[str] = set()

    # -- storage ------------------------------------------------------------

    async def async_load(self) -> None:
        """Read the store; with none, every Echo now known is adopted as is."""
        data = await self._store.async_load()
        if data is None:
            self._first_run = True
            return
        self.household = dict(data.get("household", {}))
        self.echoes = {k: dict(v) for k, v in data.get("echoes", {}).items()}
        self.hide = bool(data.get("hide", True))
        self._hidden = set(data.get("hidden", []))

    def _data(self) -> dict[str, Any]:
        return {
            "household": self.household, "echoes": self.echoes,
            "hide": self.hide, "hidden": sorted(self._hidden),
        }

    @callback
    def _save(self) -> None:
        self._store.async_delay_save(self._data, SAVE_DELAY)

    async def async_flush(self) -> None:
        """Write the store now."""
        await self._store.async_save(self._data())

    # -- lifecycle ----------------------------------------------------------

    @callback
    def async_start(self) -> None:
        """Bring every connected Echo in line and start listening."""
        if self._first_run:
            for device in echo_devices(self.hass):
                self.echoes[device.id] = {"own": {}, "adopt": True, "seen": []}
            self._first_run = False
            self._save()
        bus = self.hass.bus
        self._unsubs += [
            bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._registry_updated),
            bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_updated),
        ]
        self._refresh()

    @callback
    def async_stop(self) -> None:
        """Stop listening and sending."""
        self._stopped = True
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._tracker:
            self._tracker()
            self._tracker = None
        for track in self._tracks.values():
            if track.worker is not None:
                track.worker.cancel()

    @callback
    def _registry_updated(self, event: Event) -> None:
        if event.data.get("action") == "remove" and "device_id" in event.data:
            device_id = event.data["device_id"]
            if self.echoes.pop(device_id, None) is not None:
                self._save()
        self._refresh()

    @callback
    def _refresh(self) -> None:
        """Re-read which Echos and setting entities exist; adopt new ones."""
        if self._stopped:
            return
        registry = er.async_get(self.hass)
        devices = dr.async_get(self.hass)
        seen_devices: set[str] = set()
        new_entities: list[tuple[str, str]] = []
        for device in echo_devices(self.hass):
            if not is_echo(self.hass, device):
                continue
            seen_devices.add(device.id)
            if device.id not in self.echoes:
                # Joined after the first run: it follows the household.
                self.echoes[device.id] = {"own": {}, "adopt": False, "seen": []}
                self._save()
            track = self._tracks.setdefault(device.id, _EchoTrack(device.id))
            entities = echo_setting_entities(er.async_entries_for_device(registry, device.id))
            for setting_id, entity_id in entities.items():
                if track.entities.get(setting_id) != entity_id:
                    new_entities.append((device.id, setting_id))
            track.entities = entities
        for device_id in set(self._tracks) - seen_devices:
            track = self._tracks.pop(device_id)
            if track.worker is not None:
                track.worker.cancel()
        self._by_entity = {
            entity_id: (track.device_id, setting_id)
            for track in self._tracks.values()
            for setting_id, entity_id in track.entities.items()
        }
        self._hide_entities()
        if self._tracker:
            self._tracker()
        self._tracker = (
            async_track_state_change_event(self.hass, list(self._by_entity), self._state_changed)
            if self._by_entity
            else None
        )
        # Sorted by name, so the first run takes values from Echos in a stable order.
        def name(device_id: str) -> str:
            device = devices.async_get(device_id)
            return ((device and (device.name_by_user or device.name)) or device_id).casefold()

        for device_id, setting_id in sorted(new_entities, key=lambda k: (name(k[0]), SEND_ORDER[k[1]])):
            self._arrived(device_id, setting_id)

    @callback
    def _hide_entities(self) -> None:
        """Hide each managed setting entity once; never one a person shows again."""
        if not self.hide:
            return
        registry = er.async_get(self.hass)
        changed = False
        for entity_id in self._by_entity:
            if entity_id in self._hidden:
                continue
            self._hidden.add(entity_id)
            changed = True
            entry = registry.async_get(entity_id)
            if entry is not None and entry.hidden_by is None:
                registry.async_update_entity(entity_id, hidden_by=er.RegistryEntryHider.INTEGRATION)
        if changed:
            self._save()

    @callback
    def async_set_hide(self, hide: bool) -> None:
        """Hide the managed settings from the device pages, or show them again."""
        self.hide = hide
        if not hide:
            registry = er.async_get(self.hass)
            for entity_id in self._hidden:
                entry = registry.async_get(entity_id)
                if entry is not None and entry.hidden_by == er.RegistryEntryHider.INTEGRATION:
                    registry.async_update_entity(entity_id, hidden_by=None)
            self._hidden.clear()
        self._save()
        if hide:
            self._hide_entities()

    # -- what each Echo should have ------------------------------------------

    def is_own(self, device_id: str, setting_id: str) -> bool:
        """Whether this Echo keeps its own value for the setting."""
        return setting_id in self.echoes.get(device_id, {}).get("own", {})

    def wanted(self, device_id: str, setting_id: str) -> Any:
        """The value this Echo should have, None when there is none yet."""
        own = self.echoes.get(device_id, {}).get("own", {})
        if setting_id in own:
            return own[setting_id]
        return self.household.get(setting_id)

    def _applies(self, device_id: str, setting_id: str) -> bool:
        """The bands only count while the Echo's equaliser is Custom."""
        if setting_id in EQ_BANDS:
            return self.wanted(device_id, "equalizer") == "Custom"
        return True

    def current(self, device_id: str, setting_id: str) -> Any:
        """The Echo's value now, None when unknown or offline."""
        track = self._tracks.get(device_id)
        entity_id = track.entities.get(setting_id) if track else None
        if entity_id is None:
            return None
        return from_state(BY_ID[setting_id], self.hass.states.get(entity_id))

    def _offered(self, device_id: str, setting_id: str, value: Any) -> bool:
        """Whether this Echo's select offers the value (wake words differ)."""
        setting = BY_ID[setting_id]
        if setting.domain != SELECT:
            return True
        track = self._tracks.get(device_id)
        state = self.hass.states.get(track.entities.get(setting_id, "")) if track else None
        options = state.attributes.get("options") if state is not None else None
        return not options or value in options

    # -- reports from the Echos -----------------------------------------------

    @callback
    def _arrived(self, device_id: str, setting_id: str) -> None:
        """A setting entity is known now (start, new Echo, new firmware)."""
        if self.current(device_id, setting_id) is not None:
            self._reconnected(device_id, setting_id)

    @callback
    def _state_changed(self, event: Event[EventStateChangedData]) -> None:
        where = self._by_entity.get(event.data["entity_id"])
        if where is None:
            return
        device_id, setting_id = where
        setting = BY_ID[setting_id]
        value = from_state(setting, event.data["new_state"])
        if value is None:
            return  # offline; it is put right when it comes back
        old = from_state(setting, event.data["old_state"])
        key = (device_id, setting_id)
        if (waiter := self._waiters.get(key)) is not None and same(value, self._sent.get(key, (None,))[0]):
            waiter.set()
        if old is None:
            self._reconnected(device_id, setting_id)
            return
        sent = self._sent.get(key)
        if sent is not None:
            if same(value, sent[0]):
                del self._sent[key]
                return
            if time.monotonic() < sent[1]:
                return  # on its way; an earlier value reported late
            del self._sent[key]
        if same(value, old):
            return
        self._changed_on_echo(device_id, setting_id, value)

    @callback
    def _reconnected(self, device_id: str, setting_id: str) -> None:
        """First report since start or since the Echo was away: put it right."""
        value = self.current(device_id, setting_id)
        if value is None:
            return
        info = self.echoes.setdefault(device_id, {"own": {}, "adopt": False, "seen": []})
        if setting_id not in self.household:
            # The first Echo to report a setting gives the household its value.
            self.household[setting_id] = value
            self._mark_seen(device_id, setting_id)
            self._save()
            return
        if info.get("adopt") and setting_id not in info.get("seen", []):
            # There before the first run: nothing changes on it.
            if not same(value, self.household[setting_id]) and self._applies(device_id, setting_id):
                info["own"][setting_id] = value
            self._mark_seen(device_id, setting_id)
            self._save()
            return
        self._mark_seen(device_id, setting_id)
        self._push(device_id, setting_id)

    @callback
    def _mark_seen(self, device_id: str, setting_id: str) -> None:
        info = self.echoes[device_id]
        seen = info.setdefault("seen", [])
        if setting_id not in seen:
            seen.append(setting_id)
            self._save()

    @callback
    def _changed_on_echo(self, device_id: str, setting_id: str, value: Any) -> None:
        """Changed on the Echo while connected: that Echo keeps it as its own."""
        if not self._applies(device_id, setting_id):
            return
        info = self.echoes.setdefault(device_id, {"own": {}, "adopt": False, "seen": []})
        if setting_id not in self.household:
            self.household[setting_id] = value
        elif same(value, self.wanted(device_id, setting_id)):
            return
        else:
            info["own"][setting_id] = value
            _LOGGER.debug("%s changed %s on the Echo; it keeps %s as its own", device_id, setting_id, value)
        self._save()

    # -- sending --------------------------------------------------------------

    @callback
    def _push(self, device_id: str, setting_id: str) -> None:
        """Queue a write if this Echo is connected and differs."""
        wanted = self.wanted(device_id, setting_id)
        current = self.current(device_id, setting_id)
        if wanted is None or current is None or same(wanted, current):
            return
        if not self._applies(device_id, setting_id) or not self._offered(device_id, setting_id, wanted):
            return
        track = self._tracks.get(device_id)
        if track is None:
            return
        if setting_id not in track.queue:
            track.queue.append(setting_id)
            track.queue.sort(key=SEND_ORDER.__getitem__)
        if track.worker is None or track.worker.done():
            track.worker = self.hass.async_create_background_task(
                self._send_all(track), f"libreecho settings {device_id}"
            )

    @callback
    def _push_all(self, device_id: str | None = None, setting_id: str | None = None) -> None:
        for track in list(self._tracks.values()):
            if device_id is not None and track.device_id != device_id:
                continue
            ids = [setting_id] if setting_id else sorted(track.entities, key=SEND_ORDER.__getitem__)
            for sid in ids:
                if sid in track.entities:
                    self._push(track.device_id, sid)
                    if sid == "equalizer":
                        for band in EQ_BANDS:
                            if band in track.entities:
                                self._push(track.device_id, band)

    async def _send_all(self, track: _EchoTrack) -> None:
        """Send this Echo's queued writes one at a time."""
        while track.queue and not self._stopped:
            setting_id = track.queue.pop(0)
            await self._send(track, setting_id)

    async def _send(self, track: _EchoTrack, setting_id: str) -> None:
        device_id = track.device_id
        setting = BY_ID[setting_id]
        entity_id = track.entities.get(setting_id)
        wanted = self.wanted(device_id, setting_id)
        current = self.current(device_id, setting_id)
        if entity_id is None or wanted is None or current is None or same(wanted, current):
            return
        if not self._applies(device_id, setting_id):
            return
        key = (device_id, setting_id)
        self._sent[key] = (wanted, time.monotonic() + OWN_WRITE_SECONDS)
        waiter = self._waiters[key] = asyncio.Event()
        domain, service, data = _service_for(setting, wanted)
        try:
            await self.hass.services.async_call(
                domain, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
            )
            if not same(self.current(device_id, setting_id), wanted):
                await asyncio.wait_for(waiter.wait(), WRITE_TIMEOUT)
        except TimeoutError:
            _LOGGER.debug("%s did not report %s = %s in time", entity_id, setting_id, wanted)
        except Exception as err:  # noqa: BLE001 - it is sent again when the Echo is back
            _LOGGER.warning("Could not set %s on %s: %s", setting.label, entity_id, err)
            self._sent.pop(key, None)
        finally:
            if self._waiters.get(key) is waiter:
                del self._waiters[key]

    # -- changes from the Settings tab and the action ---------------------------

    def _check(self, setting_id: str, value: Any, device_id: str | None = None) -> Any:
        setting = BY_ID.get(setting_id)
        if setting is None:
            raise ServiceValidationError(f"LibreEcho has no setting {setting_id}")
        state = None
        for track in self._tracks.values():
            if device_id is not None and track.device_id != device_id:
                continue
            if (entity_id := track.entities.get(setting_id)) and (state := self.hass.states.get(entity_id)):
                break
        try:
            return coerce(setting, value, state)
        except vol.Invalid as err:
            raise ServiceValidationError(str(err)) from err

    def _echo(self, device_id: str) -> dict[str, Any]:
        if device_id not in self.echoes or device_id not in self._tracks:
            raise ServiceValidationError("That is not a LibreEcho Echo")
        return self.echoes[device_id]

    @callback
    def async_set_household(self, setting_id: str, value: Any) -> None:
        """Set the household value; every Echo that follows it gets it."""
        self.household[setting_id] = self._check(setting_id, value)
        self._save()
        self._push_all(setting_id=setting_id)

    @callback
    def async_set_own(self, device_id: str, setting_id: str, value: Any) -> None:
        """Give one Echo its own value."""
        info = self._echo(device_id)
        info["own"][setting_id] = self._check(setting_id, value, device_id)
        self._save()
        self._push_all(device_id, setting_id)

    @callback
    def async_follow(self, device_id: str | None, setting_id: str | None = None) -> None:
        """Make one Echo (or all) follow the household again, for one setting or all."""
        targets = [device_id] if device_id else list(self.echoes)
        for target in targets:
            own = self._echo(target)["own"] if device_id else self.echoes[target]["own"]
            if setting_id is None:
                own.clear()
            else:
                own.pop(setting_id, None)
        self._save()
        for target in targets:
            self._push_all(target, setting_id)

    @callback
    def async_copy_from(self, device_id: str) -> None:
        """Make this Echo's current values the household's."""
        self._echo(device_id)
        for setting_id in self._tracks[device_id].entities:
            value = self.current(device_id, setting_id)
            if value is not None:
                self.household[setting_id] = value
        self.echoes[device_id]["own"].clear()
        self._save()
        self._push_all()

    # -- the Settings tab ---------------------------------------------------------

    @callback
    def snapshot(self) -> dict[str, Any]:
        """Everything the Settings tab shows."""
        devices = dr.async_get(self.hass)
        settings = []
        for setting in SETTINGS:
            item: dict[str, Any] = {
                "id": setting.id, "label": setting.label, "group": setting.group,
                "type": setting.domain, "unit": setting.unit, "description": HELP.get(setting.id) or setting.description,
                "min": setting.min, "max": setting.max, "step": setting.step,
                "options": list(setting.options), "restarts": setting.restarts,
            }
            for track in self._tracks.values():
                state = self.hass.states.get(track.entities.get(setting.id, ""))
                if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    continue
                if setting.domain == SELECT and state.attributes.get("options"):
                    item["options"] = list(state.attributes["options"])
                for attr in ("min", "max", "step"):
                    if attr in state.attributes:
                        item[attr] = state.attributes[attr]
                break
            item["household"] = self.household.get(setting.id)
            settings.append(item)
        echoes = []
        for device_id, track in self._tracks.items():
            device = devices.async_get(device_id)
            info = self.echoes.get(device_id, {})
            values = {sid: self.current(device_id, sid) for sid in track.entities}
            echoes.append({
                "device_id": device_id,
                "name": (device and (device.name_by_user or device.name)) or device_id,
                "online": any(v is not None for v in values.values()),
                "values": values,
                "own": dict(info.get("own", {})),
                "missing": [s.id for s in SETTINGS if s.id not in track.entities],
                "pending": [
                    sid for sid in track.entities
                    if self._applies(device_id, sid)
                    and values[sid] is not None
                    and self.wanted(device_id, sid) is not None
                    and not same(values[sid], self.wanted(device_id, sid))
                ],
            })
        echoes.sort(key=lambda e: e["name"].casefold())
        return {
            "groups": [{"id": g, "label": label} for g, label in GROUPS],
            "hide": self.hide,
            "settings": settings,
            "echoes": echoes,
        }


def _service_for(setting: Setting, value: Any) -> tuple[str, str, dict[str, Any]]:
    if setting.domain == SWITCH:
        return SWITCH, "turn_on" if value else "turn_off", {}
    if setting.domain == NUMBER:
        return NUMBER, "set_value", {"value": value}
    if setting.domain == SELECT:
        return SELECT, "select_option", {"option": value}
    return TIME, "set_value", {"time": value}


SET_SETTING_SCHEMA = vol.Schema(
    {
        vol.Required("setting"): vol.In(list(BY_ID)),
        vol.Optional("value"): vol.Any(bool, int, float, str),
        vol.Optional("device_id"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("follow_household", default=False): cv.boolean,
    }
)


@callback
def async_setup_settings_service(hass: HomeAssistant) -> None:
    """libreecho.set_setting: the household value, or one Echo's own."""

    async def set_setting(call: ServiceCall) -> None:
        settings: HouseholdSettings = hass.data[DOMAIN]["settings"]
        data = call.data
        devices = data.get("device_id") or []
        if data["follow_household"]:
            if not devices:
                raise ServiceValidationError("Pick the Echos that should follow the household")
            for device_id in devices:
                settings.async_follow(device_id, data["setting"])
            return
        if "value" not in data:
            raise ServiceValidationError("Give a value")
        if not devices:
            settings.async_set_household(data["setting"], data["value"])
            return
        for device_id in devices:
            settings.async_set_own(device_id, data["setting"], data["value"])

    hass.services.async_register(DOMAIN, SERVICE_SET_SETTING, set_setting, schema=SET_SETTING_SCHEMA)


# -- websocket commands for the Settings tab (admin only) ----------------------


def _settings(hass: HomeAssistant) -> HouseholdSettings:
    settings = hass.data.get(DOMAIN, {}).get("settings")
    if settings is None:
        raise ServiceValidationError("LibreEcho is not set up")
    return settings


def _ws(schema: dict, run: Callable[[HouseholdSettings, dict], None]):
    @websocket_api.require_admin
    @websocket_api.websocket_command(schema)
    @callback
    def handler(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
        try:
            settings = _settings(hass)
            run(settings, msg)
        except ServiceValidationError as err:
            connection.send_error(msg["id"], "invalid", str(err))
            return
        connection.send_result(msg["id"], settings.snapshot())

    return handler


WS_COMMANDS = (
    _ws({vol.Required("type"): "libreecho/settings/state"}, lambda s, m: None),
    _ws(
        {
            vol.Required("type"): "libreecho/settings/set",
            vol.Required("setting"): str,
            vol.Required("value"): vol.Any(bool, int, float, str),
            vol.Optional("device_id"): str,
        },
        lambda s, m: s.async_set_own(m["device_id"], m["setting"], m["value"])
        if m.get("device_id")
        else s.async_set_household(m["setting"], m["value"]),
    ),
    _ws(
        {
            vol.Required("type"): "libreecho/settings/follow",
            vol.Optional("device_id"): vol.Any(str, None),
            vol.Optional("setting"): vol.Any(str, None),
        },
        lambda s, m: s.async_follow(m.get("device_id"), m.get("setting")),
    ),
    _ws(
        {vol.Required("type"): "libreecho/settings/hide", vol.Required("hide"): bool},
        lambda s, m: s.async_set_hide(m["hide"]),
    ),
    _ws(
        {vol.Required("type"): "libreecho/settings/copy_from", vol.Required("device_id"): str},
        lambda s, m: s.async_copy_from(m["device_id"]),
    ),
)


@callback
def async_setup_settings_ws(hass: HomeAssistant) -> None:
    """Register the Settings tab's commands (once; they cannot be removed)."""
    for command in WS_COMMANDS:
        websocket_api.async_register_command(hass, command)
