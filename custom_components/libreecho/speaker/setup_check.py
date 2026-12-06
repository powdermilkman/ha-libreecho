"""Is voice ID actually in the path of the Echos' voice commands?

Turning voice ID on in the Voices page only changes a setting. It hears
nothing until each Echo's Assist pipeline uses LibreEcho's "Voice ID
speech-to-text" engine (which hears the audio) and, so the assistant is told
who is speaking, the "Speaker-aware assistant" agent. This works out which of
those steps are done, per Echo, for the Voices page to show.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from ..const import CONF_AGENT, CONF_STT_ENTITY, CONF_TTS_ENTITY, DOMAIN
from ..devices import echo_devices

OPTION_PREFERRED = "preferred"


@callback
def _our_entity(hass: HomeAssistant, domain: str, suffix: str) -> str | None:
    entries = hass.config_entries.async_entries(DOMAIN)
    if not entries:
        return None
    return er.async_get(hass).async_get_entity_id(
        domain, DOMAIN, f"{entries[0].entry_id}-{suffix}"
    )


@callback
def _pipelines(hass: HomeAssistant) -> tuple[dict[str, Any], Any]:
    """Pipelines by name, and the preferred one (None if Assist is not loaded)."""
    if "assist_pipeline" not in hass.config.components:
        return {}, None
    from homeassistant.components import assist_pipeline  # noqa: PLC0415

    by_name = {p.name: p for p in assist_pipeline.async_get_pipelines(hass)}
    return by_name, assist_pipeline.async_get_pipeline(hass)


@callback
def _chosen_pipeline_names(hass: HomeAssistant, device_id: str) -> list[str | None]:
    """The options of the Echo's "Assistant" selects, e.g. ["subtly", "preferred"].

    An Echo with two wake words has one select per wake word
    ("<mac>-pipeline", "<mac>-pipeline_2"); a command can go to either.
    """
    found = []
    for entity in er.async_entries_for_device(er.async_get(hass), device_id):
        tail = entity.unique_id.rsplit("-", 1)[-1]
        if (
            entity.domain == "select"
            and entity.platform == "esphome"
            and (tail == "pipeline" or tail.startswith("pipeline_"))
        ):
            state = hass.states.get(entity.entity_id)
            if state is None or state.state not in ("unavailable", "unknown"):
                found.append((entity.unique_id, state.state if state else None))
    return [name for _, name in sorted(found)] or [None]


@callback
def setup_status(hass: HomeAssistant) -> dict[str, Any]:
    """What is and is not wired up for voice ID."""
    entries = hass.config_entries.async_entries(DOMAIN)
    options = entries[0].options if entries else {}
    stt_id = _our_entity(hass, "stt", "stt")
    agent_id = _our_entity(hass, "conversation", "conversation")
    tts_id = _our_entity(hass, "tts", "tts")
    by_name, preferred = _pipelines(hass)

    echoes = []
    for device in echo_devices(hass):
        name = device.name_by_user or device.name or device.id
        seen = set()
        for chosen in _chosen_pipeline_names(hass, device.id):
            pipeline = (
                preferred if chosen in (None, OPTION_PREFERRED) else by_name.get(chosen)
            )
            key = pipeline.name if pipeline else chosen
            if key in seen:
                continue
            seen.add(key)
            echoes.append(
                {
                    "name": name,
                    "pipeline": key,
                    "preferred": chosen in (None, OPTION_PREFERRED),
                    "uses_stt": bool(pipeline and stt_id and pipeline.stt_engine == stt_id),
                    "uses_agent": bool(
                        pipeline and agent_id and pipeline.conversation_engine == agent_id
                    ),
                    "uses_tts": bool(pipeline and tts_id and pipeline.tts_engine == tts_id),
                }
            )
    speaker = hass.data[DOMAIN]["speaker"]
    return {
        "stt_chosen": bool(options.get(CONF_STT_ENTITY)),
        "agent_chosen": bool(options.get(CONF_AGENT)),
        "stt_entity_id": stt_id,
        "agent_entity_id": agent_id,
        "tts_chosen": bool(options.get(CONF_TTS_ENTITY)),
        "tts_entity_id": tts_id,
        "echoes": sorted(echoes, key=lambda e: (e["name"].casefold(), e["pipeline"] or "")),
        "heard": dict(speaker.activity),
    }
