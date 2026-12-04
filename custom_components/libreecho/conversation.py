"""Speaker-aware conversation agent.

Choose it as the conversation agent of the Echos' Assist pipeline. It hands
every request to the agent picked in the integration's options, adding one
line to that agent's extra system prompt about who is speaking ("The person
speaking is Austin ..."), then returns that agent's reply unchanged. Agents
that ignore the extra prompt still work; the Echo's Speaker sensor and the
``libreecho_speaker`` event carry the same answer. Reminders left for the
recognised person are added to the end of the reply (reminders.py).
"""

from __future__ import annotations

import logging
from typing import Literal

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_AGENT, DOMAIN
from .reminders import async_deliver
from .speaker.manager import SpeakerID, prompt_line

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the agent when a target agent has been chosen."""
    if entry.options.get(CONF_AGENT):
        async_add_entities([SpeakerAwareAgent(entry)])


def combine_prompts(ours: str, theirs: str | None) -> str:
    """Our line first, then any extra prompt the caller already gave."""
    return f"{ours}\n\n{theirs}" if theirs else ours


class SpeakerAwareAgent(conversation.ConversationEntity):
    """Forwards to the chosen agent, telling it who is speaking."""

    _attr_has_entity_name = True
    _attr_name = "Speaker-aware assistant"

    def __init__(self, entry: ConfigEntry) -> None:
        self._target: str = entry.options[CONF_AGENT]
        self._attr_unique_id = f"{entry.entry_id}-conversation"

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        return MATCH_ALL

    @property
    def supported_features(self) -> conversation.ConversationEntityFeature:
        agent = conversation.async_get_agent(self.hass, self._target)
        if isinstance(agent, conversation.ConversationEntity):
            return agent.supported_features
        return conversation.ConversationEntityFeature(0)

    async def async_process(
        self, user_input: conversation.ConversationInput
    ) -> conversation.ConversationResult:
        """Find who spoke, then ask the chosen agent."""
        speaker: SpeakerID = self.hass.data[DOMAIN]["speaker"]
        result = None
        try:
            if speaker.enabled:
                result = await speaker.async_result_for(
                    user_input.text, user_input.device_id
                )
            speaker.async_publish(user_input.device_id, result)
        except Exception:
            # Voice ID is an extra: the request is answered whatever it does.
            _LOGGER.exception("Voice ID failed; answering without it")
            result = None
        line = prompt_line(result, speaker.enabled)
        _LOGGER.debug("Telling %s: %s", self._target, line)
        reply = await conversation.async_converse(
            self.hass,
            user_input.text,
            user_input.conversation_id,
            user_input.context,
            language=user_input.language,
            agent_id=self._target,
            device_id=user_input.device_id,
            satellite_id=user_input.satellite_id,
            extra_system_prompt=combine_prompts(line, user_input.extra_system_prompt),
        )
        if result is not None and result.recognised:
            try:
                await async_deliver(
                    self.hass, self.entity_id, result.person, user_input.device_id, reply
                )
            except Exception:
                _LOGGER.exception("A reminder could not be added to the reply")
        return reply
