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

import asyncio
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_BUFFERING, STATE_PLAYING, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from ..media import ma_player_for
from ..plugins import LibreEchoPlugin, PersonField, PluginTool

_LOGGER = logging.getLogger(__name__)

MA = "music_assistant"
FIELD_USER = "ma_user"


START_TIMEOUT = 10.0  # seconds for the player to report playing


async def _started(hass, player: str, since) -> bool:
    """Wait for the player to report playing, updated after ``since``.

    A player left idle, or one still playing the old book untouched, means
    Music Assistant took the request but nothing started.
    """
    loop = asyncio.get_running_loop()
    end = loop.time() + START_TIMEOUT
    while True:
        state = hass.states.get(player)
        if (
            state is not None
            and state.state in (STATE_PLAYING, STATE_BUFFERING)
            and state.last_updated >= since
        ):
            return True
        if loop.time() >= end:
            return False
        await asyncio.sleep(0.25)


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
        """The Music Assistant player that is this voice device (see media.py)."""
        return ma_player_for(self.api.hass, device_id)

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
        state = plugin.api.hass.states.get(player)
        if state is None or state.state == STATE_UNAVAILABLE:
            return {"error": f"This device's Music Assistant player ({player}) is unavailable."}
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
            since = dt_util.utcnow()
            await plugin.api.hass.services.async_call(MA, "play_media", data, blocking=True)
        except HomeAssistantError as err:
            return {"error": str(err)}
        if not await _started(plugin.api.hass, player, since):
            return {
                "error": (
                    f"Music Assistant took the request but {player} did not start playing "
                    f"{book.get('name')}. Tell the person it didn't play."
                )
            }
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
