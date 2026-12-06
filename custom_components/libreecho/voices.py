"""The Voices page: name held clips, manage people, and voice ID settings.

Admin only, like the Room EQ page. Held clips are served by an authenticated
view; the page gets short-lived signed links to play them.
"""

from __future__ import annotations

from datetime import timedelta
from http import HTTPStatus
from typing import Any

from aiohttp import web
import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.core import HomeAssistant, callback
import homeassistant.helpers.config_validation as cv

from .const import DOMAIN
from .people import CONFIDENCES, REPLY_STYLES, People
from .pronounce import PRONUNCIATION_MAX, spoken_name
from .reminders import JOINERS, MESSAGE_MAX, ReminderStore
from .speaker.embedder import MODEL_ID
from .speaker.manager import SpeakerID
from .speaker.setup_check import setup_status
from .speaker.store import UNNAMED_DAYS, Clip

CLIP_URL = "/api/libreecho/clips/{clip_id}"
LINK_LIFETIME = timedelta(minutes=30)
NAME = vol.All(str, vol.Strip, vol.Length(min=1, max=64))


def _speaker(hass: HomeAssistant) -> SpeakerID:
    return hass.data[DOMAIN]["speaker"]


async def async_setup_voices(hass: HomeAssistant) -> None:
    """Register the commands and view once (the page is a tab of the LibreEcho entry)."""
    domain_data = hass.data.setdefault(DOMAIN, {})
    if not domain_data.get("voices_static"):
        hass.http.register_view(ClipView())
        for command in (
            ws_state,
            ws_settings,
            ws_label,
            ws_update_person,
            ws_delete_person,
            ws_delete_clips,
            ws_person_clips,
            ws_add_reminder,
            ws_delete_reminder,
            ws_history,
            ws_clear_history,
        ):
            websocket_api.async_register_command(hass, command)
        domain_data["voices_static"] = True


class ClipView(HomeAssistantView):
    """A held clip's audio, for signed links from the Voices page."""

    url = CLIP_URL
    name = "api:libreecho:clip"
    requires_auth = True

    async def get(self, request: web.Request, clip_id: str) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return web.Response(status=HTTPStatus.UNAUTHORIZED)
        speaker = hass.data.get(DOMAIN, {}).get("speaker")
        clip = speaker.store.data.clips.get(clip_id) if speaker else None
        if clip is None or not clip.audio:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        path = speaker.store.audio_path(clip_id)
        if not await hass.async_add_executor_job(path.is_file):
            return web.Response(status=HTTPStatus.NOT_FOUND)
        return web.FileResponse(
            path, headers={"Content-Type": "audio/wav", "Cache-Control": "no-store"}
        )


def _clip_json(hass: HomeAssistant, connection, clip: Clip) -> dict[str, Any]:
    speaker = _speaker(hass)
    guess = speaker.store.data.people.get(clip.guess_id or "")
    return {
        "id": clip.id,
        "created": clip.created,
        "device_name": clip.device_name,
        "text": clip.text,
        "person_id": clip.person_id,
        "guess": guess.name if guess else None,
        "score": clip.score,
        "audio_url": async_sign_path(
            hass,
            CLIP_URL.format(clip_id=clip.id),
            LINK_LIFETIME,
            refresh_token_id=connection.refresh_token_id,
        )
        if clip.audio
        else None,
    }


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "libreecho/voices/state"})
@callback
def ws_state(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Settings, people, and the clips waiting for a name."""
    speaker = _speaker(hass)
    store = speaker.store
    counts: dict[str, int] = {}
    for clip in store.data.clips.values():
        if clip.person_id and clip.model == MODEL_ID:
            counts[clip.person_id] = counts.get(clip.person_id, 0) + 1
    connection.send_result(
        msg["id"],
        {
            "settings": dict(store.data.settings),
            "model": {"ready": speaker.embedder.ready, "backend": speaker.embedder.backend},
            "unnamed_days": UNNAMED_DAYS,
            "people": [
                {
                    "id": p.id,
                    "name": p.name,
                    "person_entity_id": p.person_entity_id,
                    "guest": p.guest,
                    "call_name": p.call_name,
                    "reply_style": p.reply_style,
                    "pronunciation": p.pronunciation,
                    "spoken_name": spoken_name(p),
                    "last_heard": _people(hass).last_heard.get(p.id),
                    "clips": counts.get(p.id, 0),
                    "reminders": [
                        {"id": r.id, "text": r.text, "from": r.from_name, "created": r.created}
                        for r in _reminders(hass).pending_for(p.id)
                    ],
                }
                for p in sorted(store.data.people.values(), key=lambda p: p.name.casefold())
            ],
            "inbox": [_clip_json(hass, connection, c) for c in store.unnamed()],
            "setup": setup_status(hass),
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/voices/settings",
        vol.Optional("enabled"): cv.boolean,
        vol.Optional("hold_unknown"): cv.boolean,
        vol.Optional("threshold"): vol.All(vol.Coerce(float), vol.Range(0.2, 0.9)),
        vol.Optional("margin"): vol.All(vol.Coerce(float), vol.Range(0.0, 0.3)),
    }
)
@websocket_api.async_response
async def ws_settings(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Change voice ID settings. Turning it on fetches the model first."""
    speaker = _speaker(hass)
    if msg.get("enabled"):
        try:
            await speaker.embedder.async_load()
        except Exception as err:  # noqa: BLE001
            connection.send_error(msg["id"], "model", str(err))
            return
    changes = {k: msg[k] for k in ("enabled", "hold_unknown", "threshold", "margin") if k in msg}
    speaker.store.data.settings.update(changes)
    if changes.get("hold_unknown") is False:
        # "Don't hold unknown clips" also lets go of the ones already held.
        await speaker.store.async_delete_clips([c.id for c in speaker.store.unnamed()])
    speaker.store.save()
    connection.send_result(msg["id"], dict(speaker.store.data.settings))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/voices/label",
        vol.Required("clip_ids"): vol.All([str], vol.Length(min=1)),
        vol.Exclusive("person_id", "who"): str,
        vol.Exclusive("new_person", "who"): NAME,
        vol.Optional("guest", default=False): cv.boolean,
    }
)
@callback
def ws_label(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Name clips as an existing person or a new one (or a new guest)."""
    store = _speaker(hass).store
    if any(c not in store.data.clips for c in msg["clip_ids"]):
        connection.send_error(msg["id"], "not_found", "A clip was not found")
        return
    if "new_person" in msg:
        person_id = store.add_person(msg["new_person"], guest=msg["guest"]).id
    elif msg.get("person_id") in store.data.people:
        person_id = msg["person_id"]
    else:
        connection.send_error(msg["id"], "not_found", "Choose who this is")
        return
    store.label(msg["clip_ids"], person_id)
    _people(hass).async_people_changed()
    connection.send_result(msg["id"], {"person_id": person_id})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/voices/person/update",
        vol.Required("person_id"): str,
        vol.Optional("name"): NAME,
        vol.Optional("person_entity_id"): vol.Any(None, cv.entity_domain("person")),
        vol.Optional("guest"): cv.boolean,
        vol.Optional("call_name"): vol.Any(None, vol.All(str, vol.Strip, vol.Length(max=64))),
        vol.Optional("reply_style"): vol.In(REPLY_STYLES),
        vol.Optional("pronunciation"): vol.Any(
            None, vol.All(str, vol.Strip, vol.Length(max=PRONUNCIATION_MAX))
        ),
    }
)
@callback
def ws_update_person(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Rename a person, link them to a Home Assistant person, or mark a guest."""
    store = _speaker(hass).store
    if msg["person_id"] not in store.data.people:
        connection.send_error(msg["id"], "not_found", "That person was not found")
        return
    changes = {
        k: msg[k]
        for k in ("name", "person_entity_id", "guest", "call_name", "reply_style", "pronunciation")
        if k in msg
    }
    for key in ("call_name", "pronunciation"):
        if changes.get(key) == "":
            changes[key] = None
    store.update_person(msg["person_id"], **changes)
    _people(hass).async_people_changed()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/voices/person/delete", vol.Required("person_id"): str}
)
@websocket_api.async_response
async def ws_delete_person(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Forget a person and every clip of theirs."""
    store = _speaker(hass).store
    if msg["person_id"] not in store.data.people:
        connection.send_error(msg["id"], "not_found", "That person was not found")
        return
    await store.async_delete_person(msg["person_id"])
    _reminders(hass).forget_person(msg["person_id"])
    _people(hass).last_heard.pop(msg["person_id"], None)
    _people(hass).async_people_changed()
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/voices/clips/delete",
        vol.Required("clip_ids"): vol.All([str], vol.Length(min=1)),
    }
)
@websocket_api.async_response
async def ws_delete_clips(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Delete clips and their audio."""
    await _speaker(hass).store.async_delete_clips(msg["clip_ids"])
    connection.send_result(msg["id"])


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/voices/person/clips", vol.Required("person_id"): str}
)
@callback
def ws_person_clips(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """A person's named clips, newest first, to listen back or remove."""
    store = _speaker(hass).store
    clips = sorted(store.clips_of(msg["person_id"]), key=lambda c: c.created, reverse=True)
    connection.send_result(msg["id"], [_clip_json(hass, connection, c) for c in clips])


def _reminders(hass: HomeAssistant) -> ReminderStore:
    return hass.data[DOMAIN]["reminders"]


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/voices/reminders/add",
        vol.Required("person_id"): str,
        vol.Required("text"): vol.All(str, vol.Length(min=1, max=MESSAGE_MAX)),
    }
)
@callback
def ws_add_reminder(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Leave a reminder from the page (it says it is from the signed-in user)."""
    person = _speaker(hass).store.data.people.get(msg["person_id"])
    if person is None or person.guest:
        connection.send_error(msg["id"], "not_found", "That person was not found")
        return
    user = connection.user
    text = msg["text"].strip()
    if not text.casefold().startswith(JOINERS):
        text = "to " + text  # the page asks "Remind Sam to..."
    reminder = _reminders(hass).add(person.id, text, user.name if user else None)
    connection.send_result(msg["id"], {"id": reminder.id})


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): "libreecho/voices/reminders/delete", vol.Required("reminder_id"): str}
)
@callback
def ws_delete_reminder(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Delete a reminder before it is spoken."""
    _reminders(hass).remove([msg["reminder_id"]])
    connection.send_result(msg["id"])


def _people(hass: HomeAssistant) -> People:
    return hass.data[DOMAIN]["people"]


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): "libreecho/history/list",
        vol.Optional("person_id"): str,
        vol.Optional("confidence"): vol.In(CONFIDENCES),
        vol.Optional("limit", default=200): vol.All(int, vol.Range(1, 1000)),
    }
)
@callback
def ws_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Who said what, newest first."""
    people = _people(hass)
    rows = [
        h
        for h in reversed(people.history)
        if ("person_id" not in msg or h["person_id"] == msg["person_id"])
        and ("confidence" not in msg or h["confidence"] == msg["confidence"])
    ][: msg["limit"]]
    connection.send_result(
        msg["id"],
        {
            "history": rows,
            "people": [{"id": p.id, "name": p.name} for p in people.people.values()],
            "voice_id": people.speaker.enabled,
        },
    )


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): "libreecho/history/clear"})
@callback
def ws_clear_history(hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict) -> None:
    """Delete the whole history."""
    people = _people(hass)
    people.history.clear()
    people.save()
    connection.send_result(msg["id"])
