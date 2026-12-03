"""Voiceprints: the WeSpeaker ResNet34 speaker model, run inside Home Assistant.

The Echo will compute the same voiceprint itself later (voiceprints from
different models cannot be compared, so both sides use this model). Until
then, and for testing, Home Assistant computes it from the audio the Echo
streams for speech-to-text.

The model (26 MB) is downloaded once, on first use, from the sherpa-onnx
release that mirrors WeSpeaker's export, and checked against a known SHA-256.
It runs on onnxruntime when that is installed and otherwise on the small
numpy interpreter in onnx_lite.py, because Home Assistant OS (Alpine, musl)
has no onnxruntime wheels.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Protocol

import numpy as np

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import features

_LOGGER = logging.getLogger(__name__)

MODEL_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
    "speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx"
)
MODEL_SHA256 = "e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012"
MODEL_SIZE = 26530550
MODEL_FILE = "wespeaker_en_voxceleb_resnet34_LM.onnx"
MODEL_ID = "wespeaker-resnet34-lm"  # stored with each voiceprint
EMBEDDING_SIZE = 256

# Shorter clips give voiceprints too noisy to match; longer ones are cut so
# one long request cannot hold the CPU for long.
MIN_SECONDS = 1.0
MAX_SECONDS = 12.0


class _Runner(Protocol):
    def __call__(self, feats: np.ndarray) -> np.ndarray: ...


def pcm16_to_float(pcm: bytes) -> np.ndarray:
    """16-bit little-endian mono PCM to float samples in -1..1."""
    usable = len(pcm) - len(pcm) % 2
    return np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float32) / 32768.0


def trim_silence(samples: np.ndarray, rate: int = features.SAMPLE_RATE) -> np.ndarray:
    """Drop leading and trailing quiet 20 ms frames (well below the speech)."""
    frame = rate // 50
    count = len(samples) // frame
    if count == 0:
        return samples
    rms = np.sqrt(
        np.mean(samples[: count * frame].reshape(count, frame) ** 2, axis=1) + 1e-12
    )
    loud = np.flatnonzero(rms > max(rms.max() * 0.05, 10 ** (-50 / 20)))
    if loud.size == 0:
        return samples[:0]
    start = max(0, loud[0] - 5) * frame
    end = min(count, loud[-1] + 6) * frame
    return samples[start:end]


def normalise(vector: np.ndarray) -> np.ndarray:
    """Unit length, so a dot product is the cosine similarity."""
    vector = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector


class Embedder:
    """Loads the model on first use and turns audio into voiceprints."""

    def __init__(self, hass: HomeAssistant, model_dir: Path) -> None:
        self.hass = hass
        self.path = model_dir / MODEL_FILE
        self._runner: _Runner | None = None
        self._lock = asyncio.Lock()
        self.backend = ""

    @property
    def ready(self) -> bool:
        """Whether the model is loaded."""
        return self._runner is not None

    async def async_load(self) -> None:
        """Download (once) and load the model."""
        async with self._lock:
            if self._runner is not None:
                return
            if not await self.hass.async_add_executor_job(self._file_ok):
                await self._async_download()
            self._runner, self.backend = await self.hass.async_add_executor_job(
                self._load
            )
            _LOGGER.info("Speaker model loaded (%s)", self.backend)

    def _file_ok(self) -> bool:
        if not self.path.is_file() or self.path.stat().st_size != MODEL_SIZE:
            return False
        return _sha256(self.path) == MODEL_SHA256

    async def _async_download(self) -> None:
        session = async_get_clientsession(self.hass)
        _LOGGER.info("Downloading the speaker model from %s", MODEL_URL)
        try:
            async with session.get(MODEL_URL, timeout=300) as resp:
                resp.raise_for_status()
                data = await resp.read()
        except Exception as err:
            raise HomeAssistantError(
                f"Could not download the speaker model: {err}"
            ) from err
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise HomeAssistantError(
                "The downloaded speaker model did not match its checksum"
            )
        await self.hass.async_add_executor_job(self._write, data)

    def _write(self, data: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".part")
        tmp.write_bytes(data)
        tmp.replace(self.path)

    def _load(self) -> tuple[_Runner, str]:
        try:
            import onnxruntime  # noqa: PLC0415

            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = 2
            session = onnxruntime.InferenceSession(
                str(self.path), options, providers=["CPUExecutionProvider"]
            )
            name = session.get_inputs()[0].name
            return (lambda feats: session.run(None, {name: feats})[0]), "onnxruntime"
        except ImportError:
            pass
        from .onnx_lite import Model  # noqa: PLC0415

        model = Model(self.path.read_bytes())
        return model.run, "numpy"

    def embed(self, samples: np.ndarray) -> np.ndarray | None:
        """The unit voiceprint of 16 kHz speech, or None if too short.

        Blocking: run it in the executor.
        """
        assert self._runner is not None
        speech = trim_silence(np.asarray(samples, dtype=np.float32))
        if len(speech) < MIN_SECONDS * features.SAMPLE_RATE:
            return None
        speech = speech[: int(MAX_SECONDS * features.SAMPLE_RATE)]
        out = self._runner(features.model_input(speech))
        return normalise(out)

    async def async_embed(self, samples: np.ndarray) -> np.ndarray | None:
        """embed() in the executor, loading the model first if needed."""
        await self.async_load()
        return await self.hass.async_add_executor_job(self.embed, samples)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
