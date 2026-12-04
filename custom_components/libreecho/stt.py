"""Speech-to-text proxy that also hears who is speaking.

Choose it as the speech-to-text engine of the Echos' Assist pipeline. It
passes the audio straight through to the engine picked in the integration's
options (Whisper, Home Assistant Cloud, ...) and returns that engine's words
unchanged, keeping a copy of the audio (at most 15 seconds) so voice ID can
work out who said them. With voice ID off it is a plain pass-through.
"""

from __future__ import annotations

from collections.abc import AsyncIterable
import logging

from homeassistant.components import stt
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_STT_ENTITY, DOMAIN

_LOGGER = logging.getLogger(__name__)

MAX_BYTES = 16000 * 2 * 15  # 15 s of 16 kHz 16-bit mono


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the proxy when a speech-to-text engine has been chosen."""
    if entry.options.get(CONF_STT_ENTITY):
        async_add_entities([VoiceIdSpeechToText(entry)])


class VoiceIdSpeechToText(stt.SpeechToTextEntity):
    """Pass-through speech-to-text that feeds voice ID."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._target_id: str = entry.options[CONF_STT_ENTITY]
        self._attr_unique_id = f"{entry.entry_id}-stt"
        self._attr_name = "Voice ID speech-to-text"

    def _target(self) -> stt.SpeechToTextEntity:
        target = stt.async_get_speech_to_text_entity(self.hass, self._target_id)
        if target is None:
            raise HomeAssistantError(
                f"The speech-to-text engine {self._target_id} chosen for LibreEcho "
                "voice ID is not available"
            )
        return target

    def _target_or_none(self) -> stt.SpeechToTextEntity | None:
        try:
            return self._target()
        except HomeAssistantError:
            return None

    @property
    def available(self) -> bool:
        return self._target_or_none() is not None

    @property
    def supported_languages(self) -> list[str]:
        target = self._target_or_none()
        return target.supported_languages if target else []

    @property
    def supported_formats(self) -> list[stt.AudioFormats]:
        target = self._target_or_none()
        return target.supported_formats if target else []

    @property
    def supported_codecs(self) -> list[stt.AudioCodecs]:
        target = self._target_or_none()
        return target.supported_codecs if target else []

    @property
    def supported_bit_rates(self) -> list[stt.AudioBitRates]:
        target = self._target_or_none()
        return target.supported_bit_rates if target else []

    @property
    def supported_sample_rates(self) -> list[stt.AudioSampleRates]:
        target = self._target_or_none()
        return target.supported_sample_rates if target else []

    @property
    def supported_channels(self) -> list[stt.AudioChannels]:
        target = self._target_or_none()
        return target.supported_channels if target else []

    def async_get_audio_processing(self, metadata):  # Home Assistant 2026.11+
        """Ask for the same audio processing (VAD etc.) the wrapped engine wants."""
        target = self._target_or_none()
        if target is not None and hasattr(target, "async_get_audio_processing"):
            return target.async_get_audio_processing(metadata)
        return super().async_get_audio_processing(metadata)

    async def async_process_audio_stream(
        self, metadata: stt.SpeechMetadata, stream: AsyncIterable[bytes]
    ) -> stt.SpeechResult:
        """Send the audio on, keep a copy, then start voice ID on the words."""
        target = self._target()
        speaker = self.hass.data[DOMAIN]["speaker"]
        pcm = (
            metadata.format == stt.AudioFormats.WAV
            and metadata.codec == stt.AudioCodecs.PCM
            and metadata.bit_rate == stt.AudioBitRates.BITRATE_16
            and metadata.channel == stt.AudioChannels.CHANNEL_MONO
        )
        kept = bytearray()

        async def tee() -> AsyncIterable[bytes]:
            async for chunk in stream:
                if pcm and speaker.enabled and len(kept) < MAX_BYTES:
                    kept.extend(chunk[: MAX_BYTES - len(kept)])
                yield chunk

        result = await target.internal_async_process_audio_stream(metadata, tee())
        if speaker.enabled:
            heard = result.result == stt.SpeechResultState.SUCCESS and result.text
            if not pcm:
                speaker.note(
                    "The audio was not 16-bit mono PCM "
                    f"({metadata.format}, {metadata.codec}, {metadata.bit_rate} bit, "
                    f"{metadata.channel} channel), so the voice could not be checked."
                )
            elif not heard:
                speaker.note("Speech-to-text heard no words, so there was nothing to check.")
            else:
                speaker.note(None)
                speaker.async_heard(result.text, bytes(kept), int(metadata.sample_rate))
        return result
