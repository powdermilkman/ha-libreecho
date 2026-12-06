"""Text-to-speech proxy that says people's names right.

Choose it as the text-to-speech engine of the Assist pipeline (Echos, Voice
PE, any satellite). It passes everything to the engine picked in the
integration's options (Home Assistant Cloud, Piper, ...) with the same voice
and options, after swapping each person's name for the "say it as" spelling
set on the Voices page (pronounce.py). With no spellings set it is a plain
pass-through.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
import logging
from typing import Any

from homeassistant.components import tts
from homeassistant.components.tts.const import DATA_COMPONENT
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_TTS_ENTITY
from .pronounce import Respeller, respeller

_LOGGER = logging.getLogger(__name__)

# Our own option: a fingerprint of the spellings, so Home Assistant's
# text-to-speech cache doesn't replay audio made with an old spelling.
OPTION_NAMES = "libreecho_names"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the proxy when a text-to-speech engine has been chosen."""
    if entry.options.get(CONF_TTS_ENTITY):
        async_add_entities([NamesSaidRight(entry)])


class NamesSaidRight(tts.TextToSpeechEntity):
    """Pass-through text-to-speech that respells people's names."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry) -> None:
        self._target_id: str = entry.options[CONF_TTS_ENTITY]
        self._attr_unique_id = f"{entry.entry_id}-tts"
        self._attr_name = "Names said right"

    def _target(self) -> tts.TextToSpeechEntity:
        component = self.hass.data.get(DATA_COMPONENT)
        target = component.get_entity(self._target_id) if component else None
        if target is None or target is self:
            raise HomeAssistantError(
                f"The text-to-speech engine {self._target_id} chosen for LibreEcho "
                "is not available"
            )
        return target

    def _target_or_none(self) -> tts.TextToSpeechEntity | None:
        try:
            return self._target()
        except HomeAssistantError:
            return None

    def respeller(self) -> Respeller:
        return respeller(self.hass)

    @property
    def available(self) -> bool:
        return self._target_or_none() is not None

    @property
    def supported_languages(self) -> list[str]:
        target = self._target_or_none()
        return target.supported_languages if target else []

    @property
    def default_language(self) -> str:
        target = self._target_or_none()
        return target.default_language if target else "en"

    @property
    def supported_options(self) -> list[str]:
        target = self._target_or_none()
        return [*(target.supported_options or [] if target else []), OPTION_NAMES]

    @property
    def default_options(self) -> Mapping[str, Any]:
        target = self._target_or_none()
        options = dict(target.default_options or {}) if target else {}
        options[OPTION_NAMES] = self.respeller().key
        return options

    @callback
    def async_get_supported_voices(self, language: str) -> list[tts.Voice] | None:
        target = self._target_or_none()
        return target.async_get_supported_voices(language) if target else None

    def async_supports_streaming_input(self) -> bool:
        target = self._target_or_none()
        return bool(target and target.async_supports_streaming_input())

    async def async_get_tts_audio(
        self, message: str, language: str, options: dict[str, Any]
    ) -> tts.TtsAudioType:
        target = self._target()
        spoken = self.respeller().respell(message)
        if spoken != message:
            _LOGGER.debug("Saying %r as %r", message, spoken)
        return await target.async_internal_get_tts_audio(
            spoken, language, _theirs(options)
        )

    async def async_stream_tts_audio(
        self, request: tts.TTSAudioRequest
    ) -> tts.TTSAudioResponse:
        target = self._target()
        respeller = self.respeller()

        async def words() -> AsyncGenerator[str]:
            async for piece in respeller.stream(request.message_gen):
                yield piece

        return await target.internal_async_stream_tts_audio(
            tts.TTSAudioRequest(
                language=request.language,
                options=_theirs(request.options),
                message_gen=words(),
            )
        )


def _theirs(options: Mapping[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (options or {}).items() if k != OPTION_NAMES}
