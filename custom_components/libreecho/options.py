"""The integration's own options, set from the LibreEcho sidebar (Settings tab).

They used to sit behind Configure on the integration's card, where they were
hard to find. They are still kept as the config entry's options (and music
follow as its sub-entries), so everything that reads them is unchanged, and a
save reloads the integration as Configure did.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_ADMIN_AGENT,
    CONF_AGENT,
    CONF_BACKGROUND_MODEL,
    CONF_BROWSER_TOKEN,
    CONF_BROWSER_URL,
    CONF_HOUSEHOLD_CALENDARS,
    CONF_LOCATION_ENTITY,
    CONF_RESEARCH_MODEL,
    CONF_STT_ENTITY,
    CONF_TTS_ENTITY,
    CONF_VISION_MODEL,
    CONF_WAKE_TRAINER_URL,
    CONF_WAKE_TRAINER_WORD,
    DOMAIN,
    SUBENTRY_MUSIC_FOLLOW,
)

AGENTS = "agents"


@dataclass(frozen=True, slots=True)
class Option:
    """One option and what may be chosen for it."""

    key: str
    label: str
    group: str
    # "agents", entity domains to choose from, or "text" / "url" / "secret".
    kind: str | tuple[str, ...]
    help: str = ""
    multiple: bool = False


OPTION_GROUPS = (
    ("voice", "Voice ID and the assistant",
     "Voice ID works out who is speaking. Pick the engines you normally use: LibreEcho adds a "
     "\"Voice ID speech-to-text\" engine and a \"Speaker-aware assistant\" that pass everything on to "
     "them. Choose those two in your Echos' Assist pipeline, then turn voice ID on in the Voices tab."),
    ("models", "Models for other work",
     "Optional. When empty, they use the conversation agent above."),
    ("calendars", "Calendars", ""),
    ("browser", "Browser add-on",
     "On Home Assistant OS the LibreEcho Browser add-on is found by itself; leave these empty."),
    ("trainer", "Wake word trainer", ""),
)

OPTIONS: tuple[Option, ...] = (
    Option(CONF_STT_ENTITY, "Speech-to-text engine", "voice", ("stt",),
           "The speech-to-text engine you normally use. LibreEcho's \"Voice ID speech-to-text\" listens in to "
           "work out who is speaking and passes the audio on to it."),
    Option(CONF_AGENT, "Conversation agent", "voice", AGENTS,
           "The conversation agent you normally use. LibreEcho's \"Speaker-aware assistant\" tells it who is "
           "speaking and hands each request to it. Best with Device control only."),
    Option(CONF_TTS_ENTITY, "Text-to-speech engine (for saying names right)", "voice", ("tts",),
           "Optional. Adds a \"Names said right\" engine that says each person's name the way it's "
           "spelled under \"Say it as\" on the Voices tab. Choose it as your voice assistant's text-to-speech."),
    Option(CONF_ADMIN_AGENT, "Agent for administrators", "voice", AGENTS,
           "Used only when voice ID is sure the speaker is linked to an administrator account; the request "
           "then runs as that account, so the admin-only \"Home Assistant\" tool set works by voice."),
    Option(CONF_RESEARCH_MODEL, "Research model", "models", AGENTS,
           "Handles questions that take several steps or real thinking."),
    Option(CONF_BACKGROUND_MODEL, "Background model", "models", ("ai_task", "conversation"),
           "Work nobody is waiting for; best a cheap or local model."),
    Option(CONF_VISION_MODEL, "Vision model", "models", ("ai_task",),
           "An AI Task entity that takes images; describes camera snapshots. Snapshots go only to this "
           "model and are deleted straight after."),
    Option(CONF_HOUSEHOLD_CALENDARS, "Household calendars", "calendars", ("calendar",),
           "Events on these calendars become household notifications.", multiple=True),
    Option(CONF_BROWSER_URL, "Browser add-on address", "browser", "url",
           "Only needed without Home Assistant OS: where the LibreEcho Browser add-on's API answers."),
    Option(CONF_BROWSER_TOKEN, "Browser add-on token", "browser", "secret",
           "The add-on's API token (kept in the add-on's /data/api_token). It is never shown here once saved."),
    Option(CONF_WAKE_TRAINER_URL, "Trainer address", "trainer", "url",
           "A microWakeWord trainer, for example http://192.168.1.127:8789. Each new version it trains is "
           "installed on every Echo whose \"Wake word updates\" switch is on. Send the Echos' clips to the "
           "same address (Privacy, Upload server on each Echo)."),
    Option(CONF_WAKE_TRAINER_WORD, "Wake word to keep up to date", "trainer", "text",
           "Optional, for example \"Hey Subtlety\". Empty follows the trainer's auto-train word."),
)
BY_KEY = {o.key: o for o in OPTIONS}


def _entry(hass: HomeAssistant) -> ConfigEntry:
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        raise vol.Invalid("LibreEcho is not set up")
    return entries[0]


@callback
def _ours(hass: HomeAssistant, entry: ConfigEntry) -> set[str]:
    return {e.entity_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


@callback
def _choices(hass: HomeAssistant, option: Option, ours: set[str]) -> list[dict[str, str]] | None:
    if isinstance(option.kind, str) and option.kind != AGENTS:
        return None
    found: dict[str, str] = {}
    domains = ("conversation",) if option.kind == AGENTS else option.kind
    for domain in domains:
        for state in hass.states.async_all(domain):
            if state.entity_id not in ours:
                found[state.entity_id] = state.name
    if option.kind == AGENTS:
        try:
            from homeassistant.components.conversation.agent_manager import (  # noqa: PLC0415
                get_agent_manager,
            )

            for info in get_agent_manager(hass).async_get_agent_info():
                found.setdefault(info.id, info.name)
        except Exception:  # noqa: BLE001 - only older-style agents are missed
            pass
    return [{"id": k, "name": v} for k, v in sorted(found.items(), key=lambda kv: kv[1].casefold())]


@callback
def snapshot(hass: HomeAssistant) -> dict[str, Any]:
    """What the Settings tab shows for the integration's options."""
    entry = _entry(hass)
    ours = _ours(hass, entry)
    options = entry.options
    fields = []
    for option in OPTIONS:
        value = options.get(option.key)
        if option.key == CONF_BROWSER_URL and not value:
            value = entry.data.get(CONF_BROWSER_URL)
        item = {
            "key": option.key, "label": option.label, "group": option.group, "help": option.help,
            "kind": option.kind if isinstance(option.kind, str) else "entity",
            "multiple": option.multiple, "choices": _choices(hass, option, ours),
        }
        if option.kind == "secret":
            item["value"] = None
            item["is_set"] = bool(value or entry.data.get(option.key))
        else:
            item["value"] = value if value is not None else ([] if option.multiple else "")
        fields.append(item)
    locations = sorted(
        ({"id": s.entity_id, "name": s.name} for d in ("sensor", "device_tracker") for s in hass.states.async_all(d)),
        key=lambda c: c["name"].casefold(),
    )
    return {
        "groups": [{"id": g, "label": label, "help": text} for g, label, text in OPTION_GROUPS],
        "fields": fields,
        "music_follow": [
            {"id": sub.subentry_id, "name": sub.title, "location": sub.data.get(CONF_LOCATION_ENTITY)}
            for sub in entry.subentries.values()
            if sub.subentry_type == SUBENTRY_MUSIC_FOLLOW
        ],
        "locations": locations,
    }


@callback
def check_options(hass: HomeAssistant, given: dict[str, Any]) -> dict[str, Any]:
    """The entry's new options from the tab's form; raises vol.Invalid."""
    entry = _entry(hass)
    ours = _ours(hass, entry)
    new = dict(entry.options)
    for key, value in given.items():
        option = BY_KEY.get(key)
        if option is None:
            raise vol.Invalid(f"Unknown option {key}")
        if option.kind == "secret" and value is None:
            continue  # unchanged
        if option.multiple:
            value = [v for v in (value or []) if isinstance(v, str) and v]
        elif value is not None and not isinstance(value, str):
            raise vol.Invalid(f"{option.label}: give text")
        else:
            value = (value or "").strip()
        values = value if isinstance(value, list) else [value] if value else []
        if any(v in ours for v in values):
            raise vol.Invalid(f"{option.label}: pick your usual engine or agent, not LibreEcho's own")
        if option.kind == "url" and value:
            if not value.startswith(("http://", "https://")):
                raise vol.Invalid(f"{option.label}: give an address starting with http:// or https://")
        if value:
            new[key] = value
        else:
            new.pop(key, None)
    return new


def _state_after(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    connection.send_result(msg["id"], snapshot(hass))


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "libreecho/options/state"})
@callback
def ws_state(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """The integration's options."""
    try:
        _state_after(hass, connection, msg)
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid", str(err))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/options/save", vol.Required("options"): dict}
)
@callback
def ws_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Save the options; LibreEcho reloads with them, as after Configure."""
    try:
        entry = _entry(hass)
        new = check_options(hass, msg["options"])
    except vol.Invalid as err:
        connection.send_error(msg["id"], "invalid", str(err))
        return
    hass.config_entries.async_update_entry(entry, options=new)
    _state_after(hass, connection, msg)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/music_follow/save",
        vol.Optional("subentry_id"): str,
        vol.Required("name"): vol.All(str, vol.Strip, vol.Length(min=1, max=60)),
        vol.Required("location_entity_id"): str,
    }
)
@callback
def ws_follow_save(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Add a person whose music follows them, or change one."""
    entry = _entry(hass)
    location = msg["location_entity_id"]
    if location.split(".", 1)[0] not in ("sensor", "device_tracker") or hass.states.get(location) is None:
        connection.send_error(msg["id"], "invalid", "Pick a sensor or device tracker that says the room")
        return
    data = {CONF_LOCATION_ENTITY: location}
    if sub_id := msg.get("subentry_id"):
        sub = entry.subentries.get(sub_id)
        if sub is None or sub.subentry_type != SUBENTRY_MUSIC_FOLLOW:
            connection.send_error(msg["id"], "not_found", "That person is not set up for music follow")
            return
        hass.config_entries.async_update_subentry(entry, sub, title=msg["name"], data=data)
    else:
        hass.config_entries.async_add_subentry(
            entry,
            ConfigSubentry(data=data, subentry_type=SUBENTRY_MUSIC_FOLLOW, title=msg["name"], unique_id=None),
        )
    _state_after(hass, connection, msg)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/music_follow/remove", vol.Required("subentry_id"): str}
)
@callback
def ws_follow_remove(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Stop music following a person."""
    entry = _entry(hass)
    sub = entry.subentries.get(msg["subentry_id"])
    if sub is None or sub.subentry_type != SUBENTRY_MUSIC_FOLLOW:
        connection.send_error(msg["id"], "not_found", "That person is not set up for music follow")
        return
    hass.config_entries.async_remove_subentry(entry, sub.subentry_id)
    _state_after(hass, connection, msg)


@callback
def async_setup_options_ws(hass: HomeAssistant) -> None:
    """Register the commands (once; they cannot be removed)."""
    for command in (ws_state, ws_save, ws_follow_save, ws_follow_remove):
        websocket_api.async_register_command(hass, command)
