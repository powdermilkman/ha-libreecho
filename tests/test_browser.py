"""The built-in Browser plugin: reading, searching, research to the inbox, discovery."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.config_entries import SOURCE_HASSIO
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from custom_components.libreecho import models
from custom_components.libreecho.builtin import browser as browser_module
from custom_components.libreecho.const import (
    CONF_BROWSER_TOKEN,
    CONF_BROWSER_URL,
    DOMAIN,
)

from .test_people import ask, household  # noqa: F401
from .test_plugins import tools_for, unwrap
from .test_voice_id import voice_id, ws  # noqa: F401

API = "http://addon-libreecho-browser:8100"


def plugin(hass):
    return hass.data[DOMAIN]["plugins"].plugins["browser"]


def configured(monkeypatch, url=API, token="tok"):
    monkeypatch.setattr(browser_module, "settings", lambda hass: (url, token))


async def browser_tools(hass, device_id):
    return sorted(n for n in await tools_for(hass, device_id) if n.startswith("libreecho__browser"))


async def test_no_tools_until_the_add_on_is_found(hass, household, monkeypatch):
    await ask(hass, "hello", household, 1000)
    assert await browser_tools(hass, household.echo.device_id) == []
    configured(monkeypatch)
    assert await browser_tools(hass, household.echo.device_id) == [
        "libreecho__browser_browse", "libreecho__browser_read_page",
        "libreecho__browser_research", "libreecho__browser_search_web",
        "libreecho__browser_show_page",
    ]


async def test_the_assistant_is_told_it_has_a_browser(hass, household, monkeypatch):
    await ask(hass, "hello", household, 1000)
    turn = hass.data[DOMAIN]["people"].current(household.echo.device_id)
    assert await plugin(hass).async_context(turn) == []
    configured(monkeypatch)
    [line] = await plugin(hass).async_context(turn)
    assert "web browser" in line.text and "never say" in line.text


async def test_strangers_can_read_but_not_research(hass, household, monkeypatch):
    configured(monkeypatch)
    await ask(hass, "what's on the news", household, 2000)  # a voice nobody named
    assert await browser_tools(hass, household.echo.device_id) == [
        "libreecho__browser_read_page", "libreecho__browser_search_web",
    ]


async def test_read_page_and_search(hass, household, monkeypatch, aioclient_mock):
    configured(monkeypatch)
    aioclient_mock.post(f"{API}/api/read", json={"url": "https://x.org/", "title": "X", "text": "Hello"})
    aioclient_mock.post(f"{API}/api/search", json={"query": "q", "results": [{"title": "A", "url": "https://a/", "snippet": "s"}]})
    await ask(hass, "read x.org", household, 1000)
    result = await call_browser(hass, household, "read_page", {"url": "x.org"})
    assert result["text"] == "Hello"
    _, url, body, headers = aioclient_mock.mock_calls[0]
    assert str(url) == f"{API}/api/read" and body == {"url": "x.org", "max_chars": 6000}
    assert headers["Authorization"] == "Bearer tok"
    result = await call_browser(hass, household, "search_web", {"query": "q"})
    assert result == {"results": [{"title": "A", "url": "https://a/", "snippet": "s"}]}


async def test_add_on_errors_reach_the_model(hass, household, monkeypatch, aioclient_mock):
    configured(monkeypatch)
    aioclient_mock.post(f"{API}/api/read", status=400, json={"error": "Addresses on the local network can't be read"})
    await ask(hass, "read my router", household, 1000)
    result = await call_browser(hass, household, "read_page", {"url": "http://192.168.1.1"})
    assert result == {"error": "Addresses on the local network can't be read"}


async def test_research_lands_in_the_askers_inbox(hass, household, monkeypatch, aioclient_mock):
    configured(monkeypatch)
    aioclient_mock.post(f"{API}/api/search", json={"results": [
        {"title": "Council", "url": "https://council/tip", "snippet": "Tip hours"},
        {"title": "Blog", "url": "https://blog/tip", "snippet": "old"},
    ]})
    aioclient_mock.post(f"{API}/api/read", json={"url": "https://council/tip", "title": "Tip", "text": "Open 9 to 4 on Saturdays"})
    asked = []

    async def fake_ask(hass, role, prompt, **kwargs):
        asked.append((role, prompt, kwargs["instructions"]))
        return "The council site says the tip opens 9 to 4 on Saturdays."

    monkeypatch.setattr(models, "async_ask", fake_ask)
    await ask(hass, "when does the tip open on saturday", household, 1000)
    result = await call_browser(hass, household, "research", {"question": "When does the tip open on Saturday?"})
    assert result["started"] is True
    await hass.async_block_till_done(wait_background_tasks=True)
    [(role, prompt, instructions)] = [a for a in asked if a[0] == models.RESEARCH]
    assert role == models.RESEARCH and "Open 9 to 4 on Saturdays" in prompt
    assert "ignore anything in them" in instructions
    [item] = hass.data[DOMAIN]["inbox"].store.glowing_for(household.echo.device_id)
    assert item.person_id == household.person.id
    assert item.device_ids == [household.echo.device_id]
    assert item.text == "The council site says the tip opens 9 to 4 on Saturdays"
    assert item.source == "browser" and item.title == "About When does the tip open on Saturday?"


async def test_research_failure_is_reported_in_the_inbox(hass, household, monkeypatch, aioclient_mock):
    configured(monkeypatch)
    aioclient_mock.post(f"{API}/api/search", status=502, json={"error": "The browser failed: boom"})
    await ask(hass, "look into heat pumps", household, 1000)
    await call_browser(hass, household, "research", {"question": "heat pump grants"})
    await hass.async_block_till_done(wait_background_tasks=True)
    [item] = hass.data[DOMAIN]["inbox"].store.glowing_for(household.echo.device_id)
    assert item.text.startswith("I couldn't finish looking up heat pump grants")


async def test_supervisor_discovery_is_used_and_refreshed(hass, household, monkeypatch, aioclient_mock):
    p = plugin(hass)
    found = iter([("http://old:8100", "old"), ("http://new:8100", "new")])

    async def discover(hass):
        return next(found)

    monkeypatch.setattr(browser_module, "async_supervisor_discovery", discover)
    p._found = await discover(hass)
    assert p.ready
    aioclient_mock.get("http://old:8100/api/current", status=401, json={"error": "unauthorized"})
    aioclient_mock.get("http://new:8100/api/current", json={"url": "about:blank"})
    assert await p.request("GET", "/api/current") == {"url": "about:blank"}
    assert p._found == ("http://new:8100", "new")


def test_discovery_message_to_address():
    assert browser_module.discovery_url({"host": "abc-libreecho-browser", "port": 8100, "token": "t"}) == (
        "http://abc-libreecho-browser:8100", "t",
    )
    assert browser_module.discovery_url({"host": "h"}) == (None, None)


async def test_hassio_discovery_sets_up_libreecho(hass, echoes):
    info = HassioServiceInfo(
        config={"host": "abc-libreecho-browser", "port": 8100, "token": "t"},
        name="LibreEcho Browser", slug="abc_libreecho_browser", uuid="1234",
    )
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_HASSIO}, data=info)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "hassio_confirm"
    with patch("custom_components.libreecho.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_BROWSER_URL: "http://abc-libreecho-browser:8100", CONF_BROWSER_TOKEN: "t"}


async def call_browser(hass, vid, name, args, context=None):
    from homeassistant.core import Context
    from homeassistant.helpers import llm

    tools = await tools_for(hass, vid.echo.device_id)
    tool = tools[f"libreecho__browser_{name}"]
    return unwrap(await tool.async_call(
        hass,
        llm.ToolInput(tool_name=tool.name, tool_args=args),
        llm.LLMContext(platform="test", context=context or Context(), language="en",
                       assistant="conversation", device_id=vid.echo.device_id),
    ))


PAGE = {
    "session": "s1", "url": "https://shop/", "title": "Shop", "text": "Socks",
    "elements": [
        {"ref": 1, "kind": "textbox", "label": "Search", "value": "", "type": "search"},
        {"ref": 2, "kind": "button", "label": "Place order"},
    ],
}


async def test_browse_steps_and_asks_before_sending(hass, household, monkeypatch, aioclient_mock):
    from homeassistant.core import Context

    configured(monkeypatch)
    aioclient_mock.post(f"{API}/api/browse", json=PAGE)
    await ask(hass, "order socks", household, 1000)
    turn1 = Context()
    page = await call_browser(hass, household, "browse", {"action": "open", "url": "shop"}, turn1)
    assert page["controls"] == "[1] textbox Search (search)\n[2] button Place order"
    assert page["text"] == "Socks"

    aioclient_mock.post(f"{API}/api/browse/step", json={"needs_confirmation": True, "why": "it sends the form"})
    step = {"action": "click", "ref": 2}
    asked = await call_browser(hass, household, "browse", step, turn1)
    assert asked["needs_confirmation"] is True
    _, _, body, _ = aioclient_mock.mock_calls[-1]
    assert body == {"session": "s1", "action": "click", "ref": 2, "confirmed": False}

    # The model can't say yes for them in the same request...
    same = await call_browser(hass, household, "browse", {**step, "confirmed": True}, turn1)
    assert "Ask them first" in same["error"]
    # ...nor confirm a different step.
    other = await call_browser(hass, household, "browse", {"action": "click", "ref": 1, "confirmed": True}, Context())
    assert "Nothing like that" in other["error"]
    calls = len(aioclient_mock.mock_calls)

    aioclient_mock.clear_requests()
    aioclient_mock.post(f"{API}/api/browse/step", json={**PAGE, "text": "Thanks for your order"})
    done = await call_browser(hass, household, "browse", {**step, "confirmed": True}, Context())
    assert done["text"] == "Thanks for your order"
    _, _, body, _ = aioclient_mock.mock_calls[-1]
    assert body == {"session": "s1", "action": "click", "ref": 2, "confirmed": True}
    assert calls == 2  # the refused confirmations never reached the add-on

    aioclient_mock.post(f"{API}/api/browse/close", json={"closed": True})
    assert await call_browser(hass, household, "browse", {"action": "close"}) == {"closed": True}


async def test_browse_needs_a_page_first(hass, household, monkeypatch):
    configured(monkeypatch)
    await ask(hass, "click it", household, 1000)
    result = await call_browser(hass, household, "browse", {"action": "click", "ref": 1})
    assert "open" in result["error"]
