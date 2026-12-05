"""Requests from a known administrator can run as their account on a second agent."""

from __future__ import annotations

from homeassistant.components import conversation
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.libreecho.const import CONF_STT_ENTITY

from .test_people import CLOSE, ask, household  # noqa: F401
from .test_voice_id import AGENT_ENTITY, FakeAgent, voice_id, ws  # noqa: F401


async def admin_agent(hass, vid, *, admin=True):
    entry = MockConfigEntry(domain="fake_admin_agent")
    entry.add_to_hass(hass)
    agent = FakeAgent()
    conversation.async_set_agent(hass, entry, agent)
    await hass.auth.async_create_user("Owner", group_ids=["system-admin"])  # the first user owns
    user = await hass.auth.async_create_user("Austin", group_ids=["system-admin" if admin else "system-users"])
    hass.states.async_set("person.austin", "home", {"user_id": user.id})
    # As if chosen in the options (a real change reloads the entry, which
    # would load the real voice model here).
    speaker_aware(hass)._admin_target = entry.entry_id
    return agent, user


def speaker_aware(hass):
    from homeassistant.components.conversation.const import DATA_COMPONENT

    return hass.data[DATA_COMPONENT].get_entity(AGENT_ENTITY)


async def test_a_known_admin_runs_as_their_account(hass, household):
    agent, user = await admin_agent(hass, household)
    await ask(hass, "add an automation", household, 1000)
    [seen] = agent.inputs
    assert seen.context.user_id == user.id
    assert "administrator rights" in seen.extra_system_prompt
    assert seen.extra_system_prompt.startswith("The person speaking is Austin")


async def test_everyone_else_gets_the_usual_agent(hass, household):
    agent, _ = await admin_agent(hass, household)
    household.people.speaker.store.data.settings["hold_unknown"] = False
    await ask(hass, "turn on the light", household, CLOSE)  # only "probably" Austin
    await ask(hass, "turn on the light", household, 2000)  # someone unknown
    assert agent.inputs == []
    assert all(i.context.user_id is None for i in household.agent.inputs[-2:])
    assert "administrator" not in household.agent.inputs[-1].extra_system_prompt


async def test_a_non_admin_account_gets_the_usual_agent(hass, household):
    agent, user = await admin_agent(hass, household, admin=False)
    assert not user.is_admin, [g.id for g in user.groups]
    await ask(hass, "add an automation", household, 1000)
    assert agent.inputs == []
    assert household.agent.inputs[-1].context.user_id is None


async def test_without_an_admin_agent_nothing_changes(hass, household):
    user = await hass.auth.async_create_user("Austin", group_ids=["system-admin"])
    hass.states.async_set("person.austin", "home", {"user_id": user.id})
    await ask(hass, "add an automation", household, 1000)
    assert household.agent.inputs[-1].context.user_id is None
    assert CONF_STT_ENTITY in household.entry.options


async def test_the_option_reaches_the_agent(hass):
    from custom_components.libreecho.conversation import SpeakerAwareAgent
    from custom_components.libreecho.const import CONF_ADMIN_AGENT, CONF_AGENT

    entry = MockConfigEntry(domain="libreecho", options={CONF_AGENT: "a", CONF_ADMIN_AGENT: "b"})
    agent = SpeakerAwareAgent(entry)
    assert (agent._target, agent._admin_target) == ("a", "b")
