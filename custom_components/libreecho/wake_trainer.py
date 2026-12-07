"""New wake word versions from a microWakeWord trainer, installed on the Echos.

Tater's wake word trainer (and anything that serves the same API) keeps
training a word in its auto-train mode from the clips the Echos send it
(Privacy, Upload server on each Echo). Each finished run is published in its
catalog (``/api/trained_wake_words/catalog``) with an ESPHome manifest. This
module checks that catalog every few minutes and, when the word's model has
changed, installs it on every Echo whose "Wake word updates" switch is on:

1. The integration downloads the model once, to learn its SHA-256, which is
   also the version: an Echo gets the folder ``<word>-<first 8 of sha>``.
2. The Echo is told to fetch it from the trainer (ESPHome action
   ``install_wake_model``; it checks size, SHA-256 and the model format) and
   reports on its "Wake model install" event.
3. The new folder is made the active wake word through the Echo's Assist
   satellite, so Home Assistant's wake word list follows.
4. Older versions are removed, except the one just replaced (for going back
   by hand in the Echo's wake word list).

A version is installed once per Echo: picking another word by hand is left
alone until the trainer publishes something newer.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import aiohttp

from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store

from .adapters import EchoAdapter, async_get_voice_devices
from .devices import ESPHOME_DOMAIN, matches_object_id

_LOGGER = logging.getLogger(__name__)

INSTALL = "install_wake_model"
DELETE = "delete_wake_model"
EVENT_OBJECT_ID = "wake_model_install"
CHECK_EVERY = timedelta(minutes=10)
FIRST_CHECK_SECONDS = 60
INSTALL_TIMEOUT = 200  # the Echo allows its download 180 s
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=60)
MODEL_MAX = 8 * 1024 * 1024
MANIFEST_MAX = 4096  # esphomed's limit for the action's manifest
NAME_MAX = 63
STORAGE_KEY = "libreecho.wake_trainer"
STORAGE_VERSION = 1
NAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


def trainer_word_key(phrase: str) -> str:
    """The trainer's name for a phrase (its safe_name): "Hey Subtlety" -> hey_subtlety."""
    text = unicodedata.normalize("NFKC", phrase or "").strip().lower()
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"[^a-z0-9_]+", "", text)
    text = re.sub(r"^_+|_+$", "", text)
    if text:
        return text
    return "wakeword_" + hashlib.sha256(unicodedata.normalize("NFKC", phrase or "").strip().lower().encode()).hexdigest()[:8]


def version_name(word: str, sha256: str) -> str:
    """The Echo's folder name for one version of a word."""
    suffix = "-" + sha256[:8].lower()
    base = NAME_RE.sub("_", word).strip("._-") or "wake"
    return base[: NAME_MAX - len(suffix)] + suffix


def is_version_of(model_id: str, word: str) -> bool:
    """Whether an Echo's wake word id is a version this module installed."""
    prefix = version_name(word, "0" * 8)[:-8]
    return model_id.startswith(prefix) and re.fullmatch(r"[0-9a-f]{8}", model_id[len(prefix):]) is not None


def rebase(url: str, trainer: str) -> str:
    """The same path on the trainer's address as configured.

    The trainer writes its own idea of its address into the catalog. In Docker
    on a NAS that can be an internal address, so only the path is kept.
    """
    path = urlsplit(url)
    base = urlsplit(trainer)
    return urlunsplit((base.scheme, base.netloc, path.path, path.query, ""))


def version_label(phrase: str, row: dict[str, Any], sha256: str) -> str:
    """The name Home Assistant shows for one version of the word.

    Home Assistant's wake word list is keyed by this name, so two versions
    with the same name collide and the selector shows "No wake word". Add
    when the trainer made it (or the version's hash) to keep each apart.
    """
    when = None
    if isinstance(made := row.get("calibration_generated_at"), str):
        try:
            when = datetime.fromisoformat(made.replace("Z", "+00:00"))
        except ValueError:
            when = None
    if when is not None:
        stamp = f"{when.strftime('%b')} {when.day} {when.strftime('%H:%M')}"
    else:
        stamp = sha256[:8]
    return f"{str(phrase).strip()} ({stamp})"


def echo_manifest(manifest: dict[str, Any], name: str) -> str:
    """The trainer's ESPHome manifest, naming the Echo's model file."""
    if manifest.get("type") != "micro" or not isinstance(manifest.get("micro"), dict):
        raise HomeAssistantError("The trainer's manifest is not a microWakeWord model")
    text = json.dumps({**manifest, "model": f"{name}.tflite"}, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > MANIFEST_MAX:
        raise HomeAssistantError("The trainer's manifest is too long for the Echo")
    return text


class WakeTrainer:
    """Watches the trainer and keeps each Echo on the newest version of the word."""

    def __init__(self, hass: HomeAssistant, url: str, word: str | None) -> None:
        self.hass = hass
        self.url = url.rstrip("/") + "/"
        self.word = trainer_word_key(word) if word else None
        self.enabled: dict[str, bool] = {}  # device id -> switch; missing is on
        self._installed: dict[str, str] = {}  # device id -> model sha256 it was given
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._lock = asyncio.Lock()
        self._unsub: list = []
        self.last_error: str | None = None

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self._installed = dict(data.get("installed", {}))

    @callback
    def async_start(self) -> None:
        self._unsub = [
            async_track_time_interval(self.hass, self._tick, CHECK_EVERY),
            async_call_later(self.hass, FIRST_CHECK_SECONDS, self._tick),
        ]

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsub:
            unsub()
        self._unsub = []

    @callback
    def async_set_enabled(self, device_id: str, on: bool) -> None:
        was = self.enabled.get(device_id, True)
        self.enabled[device_id] = on
        if on and not was:
            self.async_schedule()

    @callback
    def async_schedule(self) -> None:
        self.hass.async_create_task(self.async_check(), "libreecho wake trainer")

    async def _tick(self, _now) -> None:
        await self.async_check()

    # -- the trainer -----------------------------------------------------------

    async def _get(self, url: str) -> bytes:
        return (await self._get_final(url))[0]

    async def _get_final(self, url: str) -> tuple[bytes, str]:
        """The body and the address it really came from, after redirects."""
        session = async_get_clientsession(self.hass)
        async with session.get(url, timeout=HTTP_TIMEOUT) as response:
            response.raise_for_status()
            # content.read(n) returns only what has arrived so far, so read
            # chunk by chunk to the end: hashing part of a model made the
            # Echo refuse the whole file.
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body += chunk
                if len(body) > MODEL_MAX:
                    raise HomeAssistantError(f"{url} is larger than a wake model can be")
            final = str(response.url)
        return bytes(body), final

    async def _json(self, path: str) -> Any:
        return json.loads(await self._get(urljoin(self.url, path)))

    async def _word(self) -> str | None:
        if self.word:
            return self.word
        status = await self._json("api/auto_train")
        phrase = ((status or {}).get("config") or {}).get("wake_phrase")
        return trainer_word_key(phrase) if phrase else None

    async def async_latest(self) -> tuple[str, dict[str, Any], str, str] | None:
        """(word, manifest, model URL, sha256) of the word's current version, if published."""
        word = await self._word()
        if not word:
            _LOGGER.debug("The trainer has no auto-train word and none is set")
            return None
        catalog = await self._json("api/trained_wake_words/catalog")
        row = next(
            (r for r in (catalog or {}).get("wake_words", []) if str(r.get("key") or "") == word),
            None,
        )
        if row is None or not row.get("esphome_json_url"):
            _LOGGER.debug("The trainer has no microWakeWord model for %s yet", word)
            return None
        manifest_body, manifest_url = await self._get_final(
            rebase(str(row["esphome_json_url"]), self.url)
        )
        manifest = json.loads(manifest_body)
        if not isinstance(manifest, dict) or not manifest.get("model"):
            raise HomeAssistantError("The trainer's manifest names no model")
        # The catalog's links redirect to the newest run's files, so a model
        # named relative to the link (not the run) can be some other file. The
        # Echo must fetch exactly the bytes hashed here: use the run's own model
        # URL, else the model beside the manifest the redirect led to.
        if row.get("model_url"):
            model_url = rebase(str(row["model_url"]), self.url)
        else:
            model_url = rebase(urljoin(manifest_url, str(manifest["model"])), self.url)
        model, model_url = await self._get_final(model_url)
        model_url = rebase(model_url, self.url)
        sha = hashlib.sha256(model).hexdigest()
        manifest = {**manifest, "wake_word": version_label(manifest.get("wake_word") or word, row, sha)}
        return word, manifest, model_url, sha

    # -- the Echos -------------------------------------------------------------

    def _echos(self) -> list[EchoAdapter]:
        return [
            a
            for a in async_get_voice_devices(self.hass)
            if isinstance(a, EchoAdapter)
            and a.node
            and a.satellite
            and self.hass.services.has_service(ESPHOME_DOMAIN, f"{a.node}_{INSTALL}")
        ]

    async def async_check(self) -> None:
        """Install the word's newest version on every Echo that wants it."""
        async with self._lock:
            echos = [e for e in self._echos() if self.enabled.get(e.device_id, True)]
            if not echos:
                return
            try:
                latest = await self.async_latest()
            except (aiohttp.ClientError, TimeoutError, ValueError, HomeAssistantError) as err:
                self.last_error = f"Could not read the wake word trainer at {self.url}: {err}"
                _LOGGER.warning(self.last_error)
                return
            self.last_error = None
            if latest is None:
                return
            word, manifest, model_url, sha = latest
            for echo in echos:
                if self._installed.get(echo.device_id) == sha:
                    continue
                try:
                    await self._install(echo, word, manifest, model_url, sha)
                except HomeAssistantError as err:
                    _LOGGER.warning(
                        "Wake word %s was not installed on %s: %s (model %s, SHA-256 %s)",
                        word, echo.name, err, model_url, sha,
                    )
                    continue
                self._installed[echo.device_id] = sha
                self._store.async_delay_save(lambda: {"installed": self._installed}, 5)

    def _satellite(self, echo: EchoAdapter):
        from homeassistant.components.assist_satellite.const import DATA_COMPONENT

        component = self.hass.data.get(DATA_COMPONENT)
        entity = component.get_entity(echo.satellite) if component else None
        if entity is None:
            raise HomeAssistantError(f"{echo.name} has no Assist satellite")
        return entity

    def _event_entity(self, echo: EchoAdapter) -> str | None:
        for entry in er.async_entries_for_device(er.async_get(self.hass), echo.device_id):
            if entry.platform == ESPHOME_DOMAIN and entry.domain == "event" and matches_object_id(entry.unique_id, EVENT_OBJECT_ID):
                return entry.entity_id
        return None

    async def _send_install(self, echo: EchoAdapter, name: str, manifest: str, model_url: str, sha: str) -> None:
        """Ask the Echo to fetch the model and wait for its install event."""
        event_entity = self._event_entity(echo)
        if event_entity is None:
            raise HomeAssistantError("its firmware has no Wake model install event")
        done: asyncio.Future[str] = self.hass.loop.create_future()

        @callback
        def changed(event: Event[EventStateChangedData]) -> None:
            new = event.data.get("new_state")
            if new is not None and not done.done() and new.attributes.get("event_type") in ("installed", "failed"):
                done.set_result(new.attributes["event_type"])

        unsub = async_track_state_change_event(self.hass, [event_entity], changed)
        try:
            await self.hass.services.async_call(
                ESPHOME_DOMAIN,
                f"{echo.node}_{INSTALL}",
                {"name": name, "manifest": manifest, "model_url": model_url, "sha256": sha, "select": False},
                blocking=True,
            )
            async with asyncio.timeout(INSTALL_TIMEOUT):
                result = await done
        except TimeoutError as err:
            raise HomeAssistantError("the Echo did not report the install") from err
        finally:
            unsub()
        if result != "installed":
            raise HomeAssistantError("the Echo could not install it (see its log)")

    async def _install(self, echo: EchoAdapter, word: str, manifest: dict[str, Any], model_url: str, sha: str) -> None:
        name = version_name(word, sha)
        body = echo_manifest(manifest, name)
        satellite = self._satellite(echo)
        config = satellite.async_get_configuration()
        previous = list(config.active_wake_words)
        if name not in {w.id for w in config.available_wake_words}:
            _LOGGER.info("Installing wake word %s on %s", name, echo.name)
            await self._send_install(echo, name, body, model_url, sha)
        # Through the satellite, so Home Assistant's wake word list follows.
        await satellite.async_set_configuration(dataclasses.replace(config, active_wake_words=[name]))
        config = satellite.async_get_configuration()
        if name not in config.active_wake_words:
            raise HomeAssistantError(f"{name} was installed but could not be made the wake word")
        keep = {name, *previous}
        for old in [w.id for w in config.available_wake_words if is_version_of(w.id, word) and w.id not in keep]:
            try:
                await self.hass.services.async_call(
                    ESPHOME_DOMAIN, f"{echo.node}_{DELETE}", {"name": old}, blocking=True
                )
            except HomeAssistantError as err:
                _LOGGER.debug("Could not remove %s from %s: %s", old, echo.name, err)
        _LOGGER.info("%s now uses wake word %s", echo.name, name)
