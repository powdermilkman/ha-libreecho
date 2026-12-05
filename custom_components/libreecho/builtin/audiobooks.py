"""Audiobooks: "play my audiobook" resumes the speaker's own book and place.

Music Assistant does the hard part. Each person gets their own Music Assistant
user whose music sources hold only their own Audiobookshelf account; then
Music Assistant fetches and saves progress with that account. This plugin
works out who is asking (voice ID), which Music Assistant user that is, and
which Music Assistant player is the asking device, and plays through
``music_assistant.play_media`` with that ``username``.

The user is the person's "Music Assistant user" setting, else their name if
Music Assistant has a user by that name. Unknown voices and guests get the
default account.
"""

from __future__ import annotations

import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from ..plugins import LibreEchoPlugin, PersonField, PluginTool

_LOGGER = logging.getLogger(__name__)

MA = "music_assistant"
FIELD_USER = "ma_user"


def _squash(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").casefold())


class AudiobooksPlugin(LibreEchoPlugin):
    key = "audiobooks"
    name = "Audiobooks"
    description = (
        "Resume each person's own audiobook through Music Assistant and Audiobookshelf."
    )
    version = "1.0"
    builtin = True

    # -- Music Assistant ---------------------------------------------------

    def entry_id(self) -> str | None:
        for entry in self.api.hass.config_entries.async_entries(MA):
            if entry.state is ConfigEntryState.LOADED:
                return entry.entry_id
        return None

    def player_for(self, device_id: str | None) -> str | None:
        """The Music Assistant player that is this voice device.

        The same device, else a player whose MA id holds the device's MAC
        (Voice PE), else one whose name matches the device's ignoring spaces
        and case ("bedroom echo" is "bedroomEcho"), else the only one in its area.
        """
        hass = self.api.hass
        if not device_id or (device := dr.async_get(hass).async_get(device_id)) is None:
            return None
        ents = er.async_get(hass)
        devs = dr.async_get(hass)
        players = [e for e in ents.entities.values() if e.platform == MA and e.domain == "media_player"]
        for entity in players:
            if entity.device_id == device_id:
                return entity.entity_id
        macs = {_squash(v) for k, v in device.connections if k == dr.CONNECTION_NETWORK_MAC}
        names = {_squash(device.name_by_user), _squash(device.name)} - {""}
        by_name, in_area = None, []
        for entity in players:
            ma_device = devs.async_get(entity.device_id) if entity.device_id else None
            if ma_device is None:
                continue
            ids = {_squash(v) for k, v in ma_device.identifiers if k == MA}
            if macs and any(mac in i for mac in macs for i in ids):
                return entity.entity_id
            if names & {_squash(ma_device.name_by_user), _squash(ma_device.name)}:
                by_name = by_name or entity.entity_id
            area = entity.area_id or ma_device.area_id
            if device.area_id and area == device.area_id:
                in_area.append(entity.entity_id)
        if by_name:
            return by_name
        return in_area[0] if len(in_area) == 1 else None

    async def user_for(self, turn) -> tuple[str | None, str | None]:
        """(Music Assistant username or None for the default account, the person's name)."""
        if turn is None or not turn.household or turn.person is None:
            return None, None
        person = turn.person
        user = self.api.person_setting(person.id, FIELD_USER)
        if user:
            return user, person.name
        guess = person.name.split()[0].casefold()
        # Music Assistant refuses an unknown username; only use the name if it exists.
        try:
            await self._call("get_library", {"media_type": "audiobook", "limit": 1}, guess)
        except HomeAssistantError:
            return None, person.name
        return guess, person.name

    async def _call(self, service: str, data: dict[str, Any], user: str | None) -> Any:
        entry_id = self.entry_id()
        if entry_id is None:
            raise HomeAssistantError("Music Assistant is not set up")
        payload = {"config_entry_id": entry_id, **data}
        if user:
            payload["username"] = user
        return await self.api.hass.services.async_call(
            MA, service, payload, blocking=True, return_response=True
        )

    # -- plugin --------------------------------------------------------------

    def person_fields(self) -> list[PersonField]:
        return [
            PersonField(
                FIELD_USER,
                "Music Assistant user",
                "text",
                help=(
                    "Their Music Assistant username. In Music Assistant, give each "
                    "person's user only their own Audiobookshelf source so progress is "
                    "theirs. Empty: their first name, if Music Assistant has that user."
                ),
            )
        ]

    def tools(self, turn) -> list:
        if self.entry_id() is None:
            return []
        return [PlayAudiobook(self), RecentAudiobooks(self)]


class PlayAudiobook(PluginTool):
    name = "play"
    description = (
        "Play an audiobook on the device the person is talking to, from where they "
        "left off in their own account. Without a title, resumes the book they "
        "listened to last. Use for 'play my audiobook', 'continue my book', "
        "'play <title>' when it is a book."
    )
    parameters = vol.Schema({vol.Optional("title"): str})

    async def async_run(self, turn, args, llm_context) -> dict:
        plugin: AudiobooksPlugin = self.plugin
        player = plugin.player_for(llm_context.device_id)
        if player is None:
            return {"error": "No Music Assistant player matches this device."}
        user, who = await plugin.user_for(turn)
        title = (args.get("title") or "").strip()
        try:
            if title:
                found = await plugin._call(
                    "search", {"name": title, "media_type": ["audiobook"], "limit": 3}, user
                )
                books = (found or {}).get("audiobooks") or []
            else:
                found = await plugin._call(
                    "get_library",
                    {"media_type": "audiobook", "order_by": "last_played_desc", "limit": 1},
                    user,
                )
                books = (found or {}).get("items") or []
            if not books:
                return {"error": f"No audiobook found{' called ' + title if title else ''}."}
            book = books[0]
            data = {"entity_id": player, "media_id": book["uri"], "media_type": "audiobook"}
            if user:
                data["username"] = user
            await plugin.api.hass.services.async_call(MA, "play_media", data, blocking=True)
        except HomeAssistantError as err:
            return {"error": str(err)}
        result: dict[str, Any] = {"playing": book.get("name"), "player": player}
        if who and not user:
            result["note"] = (
                f"{who} has no Music Assistant user of their own, so this is the shared "
                "account's place in the book."
            )
        elif who:
            result["for"] = who
        return result


class RecentAudiobooks(PluginTool):
    name = "recent"
    description = (
        "List the audiobooks the person listened to most recently in their own "
        "account. Use for 'what was I listening to' or to pick a book."
    )
    parameters = vol.Schema({})

    async def async_run(self, turn, args, llm_context) -> dict:
        plugin: AudiobooksPlugin = self.plugin
        user, who = await plugin.user_for(turn)
        try:
            found = await plugin._call(
                "get_library",
                {"media_type": "audiobook", "order_by": "last_played_desc", "limit": 5},
                user,
            )
        except HomeAssistantError as err:
            return {"error": str(err)}
        return {
            "for": who,
            "books": [b.get("name") for b in (found or {}).get("items") or []],
        }
