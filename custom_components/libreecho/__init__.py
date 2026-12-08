"""LibreEcho companion integration.

Adds what the ESPHome connection alone cannot: keeps each Echo's room and its
Home Assistant area in step, asks in Repairs when an Echo has no room, serves
the phone-microphone Room EQ page over Home Assistant's own address, moves
Music Assistant playback after the people who ask it to follow them, sets up
intercom calls between Echos ("call the kitchen"), keeps one set of settings for
every Echo in the house (each Echo can keep its own), runs wake-up alarms (on
the Echo itself, or in Home Assistant for other voice devices), and (once turned on in the
Voices page) works out who is speaking and passes on reminders left for them.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import intent
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval

from .alarm_api import (
    async_setup_alarm_services,
    async_setup_alarm_ws,
    async_unload_alarm_services,
)
from .alarm_intents import ALARM_INTENTS, ALL_HANDLERS as ALARM_HANDLERS
from .alarms import Alarms
from .builtin import builtin_plugins
from .const import CONF_WAKE_TRAINER_URL, CONF_WAKE_TRAINER_WORD, DOMAIN
from .inbox import Inbox
from .inbox_intents import INTENT_READ_INBOX, ReadInboxIntent
from .intercom import async_setup_intercom, async_unload_intercom
from .music_follow import MusicFollow
from .options import async_setup_options_ws
from .people import People
from .people_intents import INTENT_I_AM, IAmIntent
from .plugins.host import SIGNAL_PLUGINS, PluginHost
from .plugins.ws import async_setup_ws as async_setup_plugins_ws
from .reminders import INTENT_REMIND, ReminderStore, RemindPersonIntent
from .room_eq import async_register_sidebar, async_setup_room_eq, async_unload_room_eq
from .name_sync import NameSync
from .room_sync import RoomSync
from .services import async_setup_services, async_unload_services
from .settings import (
    SERVICE_SET_SETTING,
    HouseholdSettings,
    async_setup_settings_service,
    async_setup_settings_ws,
)
from .sleep_intents import (
    INTENT_SLEEP,
    INTENT_SLEEP_CANCEL,
    SleepTimerCancelIntent,
    SleepTimerIntent,
)
from .sleep_timer import SleepTimers
from .spoken_audio import SpokenAudio
from .speaker.embedder import Embedder
from .speaker.manager import SpeakerID
from .speaker.store import SpeakerStore
from .voices import async_setup_voices
from .wake import WakeRoutine
from .wake_trainer import WakeTrainer

PLATFORMS = [
    Platform.CONVERSATION,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.STT,
    Platform.SWITCH,
    Platform.TTS,
]
CLEAN_INTERVAL = timedelta(hours=1)

type LibreEchoConfigEntry = ConfigEntry[RoomSync]


async def async_setup_entry(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> bool:
    """Start the room sync, music follow and voice ID, and add the pages."""
    sync = RoomSync(hass)
    sync.async_start()
    entry.runtime_data = sync
    names = NameSync(hass)
    names.async_start()
    hass.data.setdefault(DOMAIN, {})["name_sync"] = names
    follow = MusicFollow(hass, entry)
    hass.data.setdefault(DOMAIN, {})["music_follow"] = follow
    follow.async_start()
    spoken = SpokenAudio(hass)
    hass.data[DOMAIN]["spoken_audio"] = spoken
    trainer: WakeTrainer | None = None
    if url := entry.options.get(CONF_WAKE_TRAINER_URL):
        trainer = WakeTrainer(hass, url, entry.options.get(CONF_WAKE_TRAINER_WORD))
        await trainer.async_load()
    hass.data[DOMAIN]["wake_trainer"] = trainer
    settings = HouseholdSettings(hass)
    await settings.async_load()
    hass.data[DOMAIN]["settings"] = settings

    base = Path(hass.config.path(DOMAIN))
    store = SpeakerStore(hass, base / "clips")
    await store.async_load()
    speaker = SpeakerID(hass, store, Embedder(hass, base / "models"))
    hass.data.setdefault(DOMAIN, {})["speaker"] = speaker
    await store.async_clean()
    people = People(hass, speaker)
    await people.async_load()
    hass.data[DOMAIN]["people"] = people
    people.async_check_links()
    host = PluginHost(hass)
    await host.async_load()
    hass.data[DOMAIN]["plugins"] = host
    reminders = ReminderStore(hass)
    await reminders.async_load()
    hass.data[DOMAIN]["reminders"] = reminders
    intent.async_register(hass, RemindPersonIntent())
    intent.async_register(hass, IAmIntent())
    hass.data[DOMAIN]["sleep"] = SleepTimers(hass)
    intent.async_register(hass, SleepTimerIntent())
    intent.async_register(hass, SleepTimerCancelIntent())
    inbox = Inbox(hass, reminders)
    hass.data[DOMAIN]["inbox"] = inbox
    intent.async_register(hass, ReadInboxIntent())
    alarms = Alarms(hass)
    await alarms.async_load()
    hass.data[DOMAIN]["alarms"] = alarms
    wake = WakeRoutine(hass, alarms)
    hass.data[DOMAIN]["wake"] = wake
    for handler in ALARM_HANDLERS:
        intent.async_register(hass, handler())

    async def clean(_now) -> None:
        await store.async_clean()
        people.prune()

    entry.async_on_unload(async_track_time_interval(hass, clean, CLEAN_INTERVAL))
    entry.async_on_unload(entry.add_update_listener(_options_changed))

    await async_setup_room_eq(hass)
    await async_setup_voices(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if speaker.enabled:
        # Load (or fetch) the model in the background so the first command
        # after a restart is not slowed by it.
        entry.async_create_background_task(
            hass, speaker.embedder.async_load(), "libreecho speaker model"
        )
    async_setup_intercom(hass)
    async_setup_services(hass)
    async_setup_settings_service(hass)
    async_setup_alarm_services(hass)
    if not hass.data[DOMAIN].get("settings_ws"):
        async_setup_settings_ws(hass)
        async_setup_options_ws(hass)
        async_setup_alarm_ws(hass)
        hass.data[DOMAIN]["settings_ws"] = True
    settings.async_start()
    if not hass.data[DOMAIN].get("plugins_ws"):
        async_setup_plugins_ws(hass)
        hass.data[DOMAIN]["plugins_ws"] = True
    for plugin in builtin_plugins():
        await host.async_add(plugin)
    await host.async_discover()
    inbox.async_start()
    spoken.async_start()
    wake.async_start()
    alarms.async_start()
    if trainer is not None:
        trainer.async_start()

    async def plugins_changed() -> None:
        if hass.data.get(DOMAIN, {}).get("plugins") is host:
            await async_register_sidebar(hass)

    @callback
    def on_plugins_changed() -> None:
        hass.async_create_task(plugins_changed(), "libreecho sidebar")

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_PLUGINS, on_plugins_changed))
    await async_register_sidebar(hass)
    return True


async def _options_changed(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> None:
    """Options or the people music follows changed: start again with them."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: LibreEchoConfigEntry) -> bool:
    """Stop the sync, music follow and voice ID, and remove the pages."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    entry.runtime_data.async_stop()
    if (names := hass.data[DOMAIN].pop("name_sync", None)) is not None:
        names.async_stop()
    hass.data[DOMAIN].pop("music_follow").async_stop()
    hass.data[DOMAIN].pop("spoken_audio").async_stop()
    if (trainer := hass.data[DOMAIN].pop("wake_trainer", None)) is not None:
        trainer.async_stop()
    async_unload_room_eq(hass)
    speaker: SpeakerID = hass.data[DOMAIN].pop("speaker")
    await speaker.store.async_flush()
    await hass.data[DOMAIN].pop("people").async_flush()
    intent.async_remove(hass, INTENT_REMIND)
    intent.async_remove(hass, INTENT_I_AM)
    intent.async_remove(hass, INTENT_SLEEP)
    intent.async_remove(hass, INTENT_SLEEP_CANCEL)
    intent.async_remove(hass, INTENT_READ_INBOX)
    for name in ALARM_INTENTS:
        intent.async_remove(hass, name)
    hass.data[DOMAIN].pop("wake").async_stop()
    alarms: Alarms = hass.data[DOMAIN].pop("alarms")
    alarms.async_stop()
    await alarms.async_flush()
    async_unload_alarm_services(hass)
    hass.data[DOMAIN].pop("inbox").async_stop()
    await hass.data[DOMAIN].pop("sleep").async_stop()
    reminders: ReminderStore = hass.data[DOMAIN].pop("reminders")
    await reminders.async_flush()
    async_unload_intercom(hass)
    async_unload_services(hass)
    hass.services.async_remove(DOMAIN, SERVICE_SET_SETTING)
    settings: HouseholdSettings = hass.data[DOMAIN].pop("settings")
    settings.async_stop()
    await settings.async_flush()
    host: PluginHost = hass.data[DOMAIN].pop("plugins")
    await host.async_unload()
    await host.async_flush()
    return True
