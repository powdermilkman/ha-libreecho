"""Room EQ: the LibreEcho sidebar entry and the websocket commands Room EQ uses.

The page (frontend/room-eq.html) is the Echo's own room tuning page from
LibreEcho-UI, served from Home Assistant so that a phone gets a secure
context for its microphone from Home Assistant's HTTPS address. Its transport
calls the commands here, which use the Echo's ESPHome entities and actions:

* state: the "Room EQ" switch and the "Room EQ filters" sensor
* sweep: esphome.<node>_room_eq_sweep (repeats, 0 stops)
* apply: esphome.<node>_set_room_eq (filters, enabled)
* ident: esphome.<node>_room_ident (slot, slots) on several Echos at once,
  so the page can hear which one the phone is nearest

Values are validated here with the Echo's own limits (room_eq.h) first,
because a malformed ESPHome action makes the Echo drop Home Assistant's
connection.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components import panel_custom, websocket_api
ESPHOME_DOMAIN = "esphome"
from homeassistant.components.frontend import async_remove_panel
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv

from .const import (
    ACTION_ROOM_EQ_SWEEP,
    ACTION_ROOM_IDENT,
    ACTION_SET_ROOM_EQ,
    DOMAIN,
    PANEL_COMPONENT,
    PANEL_URL_PATH,
    ROOM_EQ_FREQ_RANGE,
    ROOM_EQ_GAIN_RANGE,
    ROOM_EQ_MAX_FILTERS,
    ROOM_EQ_Q_RANGE,
    ROOM_EQ_SWEEP,
    ROOM_IDENT_SLOTS_MAX,
    STATIC_URL,
)
from .devices import Echo, async_get_echo, async_get_echoes

FRONTEND_DIR = Path(__file__).parent / "frontend"


def frontend_version() -> str:
    """A short hash of the pages, so an update gets fresh URLs.

    Browsers (and Home Assistant's service worker) keep old copies of the
    panel's files; without a new URL an updated panel can fail to load, which
    leaves the LibreEcho page blank.
    """
    digest = hashlib.sha256()
    for path in sorted(FRONTEND_DIR.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(FRONTEND_DIR).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


def versioned(url: str, hass: HomeAssistant) -> str:
    """A page under STATIC_URL, served from this version's own address."""
    base = hass.data.get(DOMAIN, {}).get("static_versioned")
    if base and url.startswith(f"{STATIC_URL}/"):
        return base + url[len(STATIC_URL):]
    return url
APPLY_SETTLE_SECONDS = 3.0

FILTER_SCHEMA = vol.Schema(
    {
        vol.Required("frequency"): vol.All(
            vol.Coerce(float), vol.Range(*ROOM_EQ_FREQ_RANGE)
        ),
        vol.Required("q"): vol.All(vol.Coerce(float), vol.Range(*ROOM_EQ_Q_RANGE)),
        vol.Required("gain_db"): vol.All(
            vol.Coerce(float), vol.Range(*ROOM_EQ_GAIN_RANGE)
        ),
    }
)


def filters_to_list(filters: list[dict[str, float]]) -> str:
    """The Echo's compact list "63.0,4.50,-6.5;118.5,2.00,-3.0"."""
    out = []
    for f in filters:
        freq = round(f["frequency"], 1)
        q = round(f["q"], 2)
        gain = round(f["gain_db"], 1)
        # Rounding can only move a value onto a limit, never past it, but a
        # negative zero would print as "-0.0", which the Echo accepts too.
        out.append(f"{freq:.1f},{q:.2f},{gain + 0.0:.1f}")
    return ";".join(out)


def list_to_filters(text: str) -> list[dict[str, float]]:
    """Parse the Echo's compact list; anything malformed reads as none."""
    filters: list[dict[str, float]] = []
    if not text:
        return filters
    try:
        for item in text.split(";"):
            freq, q, gain = (float(part) for part in item.split(","))
            filters.append({"frequency": freq, "q": q, "gain_db": gain})
    except ValueError:
        return []
    return filters[:ROOM_EQ_MAX_FILTERS]


async def async_setup_room_eq(hass: HomeAssistant) -> None:
    """Serve the pages, add the LibreEcho sidebar entry, register the commands."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if not domain_data.get("room_eq_static"):
        # Static paths cannot be removed, so they are registered once.
        version = await hass.async_add_executor_job(frontend_version)
        versioned_url = f"{STATIC_URL}_v/{version}"
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), cache_headers=False),
                # The same files at an address that changes with them; these
                # may be cached for good.
                StaticPathConfig(versioned_url, str(FRONTEND_DIR), cache_headers=True),
            ]
        )
        domain_data["static_versioned"] = versioned_url
        websocket_api.async_register_command(hass, ws_devices)
        websocket_api.async_register_command(hass, ws_state)
        websocket_api.async_register_command(hass, ws_sweep)
        websocket_api.async_register_command(hass, ws_apply)
        websocket_api.async_register_command(hass, ws_ident)
        domain_data["room_eq_static"] = True
    await async_register_sidebar(hass)


CORE_PAGES = [
    {"id": "room-eq", "title": "Room EQ", "page": f"{STATIC_URL}/room-eq.html"},
    {"id": "voices", "title": "Voices", "page": f"{STATIC_URL}/voices.html"},
    {"id": "history", "title": "History", "page": f"{STATIC_URL}/history.html"},
    {"id": "alarms", "title": "Alarms", "page": f"{STATIC_URL}/alarms.html"},
    {"id": "settings", "title": "Settings", "page": f"{STATIC_URL}/settings.html"},
]
PLUGINS_PAGE = {"id": "plugins", "title": "Plugins", "page": f"{STATIC_URL}/plugins.html"}


async def async_register_sidebar(hass: HomeAssistant) -> None:
    """The one LibreEcho sidebar entry: core tabs, plugins' tabs, then Plugins.

    Registered again whenever plugins change, since a panel's tabs are fixed
    when it is registered.
    """
    host = hass.data.get(DOMAIN, {}).get("plugins")
    pages = [
        {**page, "page": versioned(page["page"], hass)}
        for page in (*CORE_PAGES, *(host.tabs() if host else []), PLUGINS_PAGE)
    ]
    async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_URL_PATH,
        webcomponent_name=PANEL_COMPONENT,
        sidebar_title="LibreEcho",
        sidebar_icon="mdi:speaker-wireless",
        module_url=versioned(f"{STATIC_URL}/panel.js", hass),
        config={"title": "LibreEcho", "pages": pages},
        require_admin=True,
    )


@callback
def async_unload_room_eq(hass: HomeAssistant) -> None:
    """Take the page out of the sidebar."""
    async_remove_panel(hass, PANEL_URL_PATH, warn_if_unknown=False)


def _echo_with_room_eq(hass: HomeAssistant, device_id: str) -> Echo:
    echo = async_get_echo(hass, device_id)
    if echo is None:
        raise HomeAssistantError("That Echo was not found")
    if not echo.supports_room_eq:
        raise HomeAssistantError(
            f"{echo.name} has no room EQ yet. Update its firmware, and check it is "
            "connected in the ESPHome integration."
        )
    return echo


def _state(hass: HomeAssistant, echo: Echo) -> dict[str, Any]:
    switch = hass.states.get(echo.room_eq_switch_entity_id or "")
    sensor = hass.states.get(echo.room_eq_filters_entity_id or "")
    available = all(
        s is not None and s.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        for s in (switch, sensor)
    )
    if not available:
        raise HomeAssistantError(f"{echo.name} is not connected right now")
    assert switch is not None and sensor is not None
    return {
        "enabled": switch.state == STATE_ON,
        "filters": list_to_filters(sensor.state),
        "sweep": dict(ROOM_EQ_SWEEP),
        "owner_eq": None,
        # The Room EQ page takes the Echo's own voicing (which depends on the
        # volume) out of the measurement. None: the page assumes a low volume.
        "voicing_volume": _sweep_volume(hass, echo),
    }


def _sweep_volume(hass: HomeAssistant, echo: Echo) -> float | None:
    """The volume (0-100) the sweep plays at: the reply volume, else the master."""
    for entity_id in (echo.reply_volume_entity_id, echo.volume_entity_id):
        state = hass.states.get(entity_id or "")
        if state is None:
            continue
        try:
            return float(state.state)
        except ValueError:
            continue
    return None


async def _call(hass: HomeAssistant, echo: Echo, action: str, data: dict) -> None:
    await hass.services.async_call(
        ESPHOME_DOMAIN, f"{echo.node_name}_{action}", data, blocking=True
    )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "libreecho/devices"})
@callback
def ws_devices(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """List the Echos and whether each can be tuned."""
    connection.send_result(
        msg["id"],
        [
            {
                "device_id": echo.device_id,
                "name": echo.name,
                "area_id": echo.area_id,
                "area": echo.area_name,
                "room_eq": echo.supports_room_eq,
                "ident": echo.can_identify,
            }
            for echo in async_get_echoes(hass)
        ],
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/room_eq/state", vol.Required("device_id"): str}
)
@websocket_api.async_response
async def ws_state(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """The Echo's room EQ and the calibration sweep it plays."""
    try:
        echo = _echo_with_room_eq(hass, msg["device_id"])
        connection.send_result(msg["id"], _state(hass, echo))
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "unavailable", str(err))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/room_eq/sweep",
        vol.Required("device_id"): str,
        vol.Required("repeats"): vol.All(
            vol.Coerce(int), vol.Range(0, ROOM_EQ_SWEEP["repeats_max"])
        ),
    }
)
@websocket_api.async_response
async def ws_sweep(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Play the calibration sweep (repeats 1-16) or stop it (0)."""
    try:
        echo = _echo_with_room_eq(hass, msg["device_id"])
        await _call(hass, echo, ACTION_ROOM_EQ_SWEEP, {"repeats": msg["repeats"]})
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(
        msg["id"], {"playing": msg["repeats"] > 0, "repeats": msg["repeats"]}
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/room_eq/apply",
        vol.Required("device_id"): str,
        vol.Optional("enabled"): cv.boolean,
        vol.Optional("filters"): vol.All(
            [FILTER_SCHEMA], vol.Length(max=ROOM_EQ_MAX_FILTERS)
        ),
    }
)
@websocket_api.async_response
async def ws_apply(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Save filters and/or the on switch on the Echo, then report its state."""
    try:
        echo = _echo_with_room_eq(hass, msg["device_id"])
        current = _state(hass, echo)
        enabled = msg.get("enabled", current["enabled"])
        filters = msg.get("filters", current["filters"])
        compact = filters_to_list(filters)
        await _call(
            hass,
            echo,
            ACTION_SET_ROOM_EQ,
            {"filters": compact, "enabled": 1 if enabled else 0},
        )
        # The entities follow audiod's status a moment later; wait so the
        # page shows what the Echo now runs.
        wanted = (enabled, list_to_filters(compact))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + APPLY_SETTLE_SECONDS
        state = _state(hass, echo)
        while (state["enabled"], state["filters"]) != wanted and loop.time() < deadline:
            await asyncio.sleep(0.1)
            state = _state(hass, echo)
    except HomeAssistantError as err:
        connection.send_error(msg["id"], "failed", str(err))
        return
    connection.send_result(msg["id"], state)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/room_eq/ident",
        vol.Required("device_ids"): vol.All(
            [str], vol.Length(min=1, max=ROOM_IDENT_SLOTS_MAX), vol.Unique()
        ),
    }
)
@websocket_api.async_response
async def ws_ident(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict
) -> None:
    """Make every listed Echo play its identifying chord at the same time.

    device_ids[i] plays slot i of len(device_ids), so the page knows which
    chord belongs to which Echo. An Echo whose firmware cannot chime yet is
    skipped (its slot stays silent) rather than failing the others.
    """
    ids = msg["device_ids"]
    echoes = []
    for device_id in ids:
        echo = async_get_echo(hass, device_id)
        if echo is None:
            connection.send_error(msg["id"], "not_found", "That Echo was not found")
            return
        echoes.append(echo)
    calls = [
        _call(hass, echo, ACTION_ROOM_IDENT, {"slot": slot, "slots": len(ids)})
        for slot, echo in enumerate(echoes)
        if echo.can_identify
    ]
    results = await asyncio.gather(*calls, return_exceptions=True)
    failed = [r for r in results if isinstance(r, Exception)]
    if calls and len(failed) == len(calls):
        connection.send_error(msg["id"], "failed", str(failed[0]))
        return
    connection.send_result(
        msg["id"],
        {"asked": len(calls) - len(failed), "skipped": len(ids) - len(calls)},
    )
