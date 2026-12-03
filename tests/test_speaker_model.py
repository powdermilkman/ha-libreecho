"""The numpy speaker model path against the reference implementations.

Home Assistant OS has no onnxruntime, so voiceprints there come from
features.py and onnx_lite.py; they must match what kaldi-native-fbank and
onnxruntime give, or voiceprints made on the Echo would not compare. The
model tests need the model file: set LIBREECHO_SPEAKER_MODEL to its path
(CI downloads it).
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import numpy as np
import pytest

from custom_components.libreecho.speaker import features
from custom_components.libreecho.speaker.embedder import (
    MODEL_SHA256,
    normalise,
    pcm16_to_float,
    trim_silence,
)


def _speechlike(seconds: float, seed: int = 1, f0: float = 120.0) -> np.ndarray:
    """A buzzy vowel-like signal with some noise, in -1..1."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * 16000)) / 16000
    wave = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 20))
    wave *= 0.5 + 0.5 * np.sin(2 * np.pi * 3 * t)
    wave = wave / np.abs(wave).max() * 0.3 + rng.normal(0, 0.01, t.size)
    return wave.astype(np.float32)


def test_fbank_matches_kaldi_native_fbank():
    knf = pytest.importorskip("kaldi_native_fbank")
    samples = _speechlike(2.0)
    opts = knf.FbankOptions()
    opts.frame_opts.dither = 0
    opts.frame_opts.samp_freq = 16000
    opts.mel_opts.num_bins = 80
    reference = knf.OnlineFbank(opts)
    reference.accept_waveform(16000, (samples * 32768).tolist())
    reference.input_finished()
    expected = np.array([reference.get_frame(i) for i in range(reference.num_frames_ready)])
    ours = features.fbank(samples)
    assert ours.shape == expected.shape
    assert np.abs(ours - expected).max() < 0.01


def test_short_audio_has_no_frames():
    assert features.fbank(np.zeros(100, dtype=np.float32)).shape == (0, 80)


def test_pcm_and_trim():
    pcm = (np.array([0, 16384, -32768], dtype="<i2")).tobytes() + b"\x01"
    assert pcm16_to_float(pcm).tolist() == [0.0, 0.5, -1.0]
    speech = _speechlike(1.0)
    padded = np.concatenate([np.zeros(16000, np.float32), speech, np.zeros(16000, np.float32)])
    trimmed = trim_silence(padded)
    assert 16000 <= len(trimmed) < 16000 + 0.3 * 16000
    assert len(trim_silence(np.zeros(16000, np.float32))) == 0


def _model_path() -> Path:
    path = os.environ.get("LIBREECHO_SPEAKER_MODEL")
    if not path or not Path(path).is_file():
        pytest.skip("LIBREECHO_SPEAKER_MODEL not set")
    data = Path(path).read_bytes()
    assert hashlib.sha256(data).hexdigest() == MODEL_SHA256
    return Path(path)


def test_numpy_model_matches_onnxruntime():
    ort = pytest.importorskip("onnxruntime")
    from custom_components.libreecho.speaker.onnx_lite import Model

    path = _model_path()
    feats = features.model_input(_speechlike(3.0))
    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    expected = session.run(None, {session.get_inputs()[0].name: feats})[0]
    ours = Model(path.read_bytes()).run(feats)
    assert ours.shape == (1, 256)
    assert np.abs(ours - expected).max() < 1e-4
    assert float(np.dot(normalise(ours), normalise(expected))) > 0.99999


def test_same_voice_scores_higher_than_a_different_one():
    from custom_components.libreecho.speaker.onnx_lite import Model

    model = Model(_model_path().read_bytes())

    def vp(seed, f0):
        return normalise(model.run(features.model_input(_speechlike(2.0, seed, f0))))

    a1, a2, b = vp(1, 110.0), vp(2, 110.0), vp(3, 220.0)
    assert float(np.dot(a1, a2)) > float(np.dot(a1, b))
