"""Kaldi-style log mel filterbank features in numpy, as WeSpeaker expects.

WeSpeaker computes 80 mel bins over 25 ms frames every 10 ms of 16 kHz audio
scaled to 16-bit range, with Kaldi's defaults (DC removal per frame,
pre-emphasis 0.97, Povey window, 512-point FFT, power spectrum, mel bins
from 20 Hz to Nyquist, no dither at inference), then subtracts the mean over
time. The tests compare this with kaldi-native-fbank.
"""

from __future__ import annotations

from functools import lru_cache

import numpy as np

SAMPLE_RATE = 16000
FRAME_LENGTH = 400  # 25 ms
FRAME_SHIFT = 160  # 10 ms
FFT_SIZE = 512
NUM_MEL_BINS = 80
LOW_FREQ = 20.0
PREEMPH = 0.97


def _mel(f: np.ndarray | float) -> np.ndarray | float:
    return 1127.0 * np.log(1.0 + np.asarray(f) / 700.0)


@lru_cache(maxsize=1)
def _mel_banks() -> np.ndarray:
    """(NUM_MEL_BINS, FFT_SIZE // 2) triangular weights, as Kaldi builds them."""
    nyquist = SAMPLE_RATE / 2
    fft_bin_width = SAMPLE_RATE / FFT_SIZE
    mel_low, mel_high = _mel(LOW_FREQ), _mel(nyquist)
    delta = (mel_high - mel_low) / (NUM_MEL_BINS + 1)
    bin_mel = _mel(fft_bin_width * np.arange(FFT_SIZE // 2))
    banks = np.zeros((NUM_MEL_BINS, FFT_SIZE // 2), dtype=np.float32)
    for m in range(NUM_MEL_BINS):
        left = mel_low + m * delta
        center = left + delta
        right = center + delta
        up = (bin_mel - left) / (center - left)
        down = (right - bin_mel) / (right - center)
        banks[m] = np.maximum(0.0, np.minimum(up, down))
    return banks


@lru_cache(maxsize=1)
def _window() -> np.ndarray:
    n = np.arange(FRAME_LENGTH)
    return (0.5 - 0.5 * np.cos(2 * np.pi * n / (FRAME_LENGTH - 1))) ** 0.85


def fbank(samples: np.ndarray) -> np.ndarray:
    """(frames, 80) log mel energies of 16 kHz mono samples in -1..1."""
    wave = np.asarray(samples, dtype=np.float64) * 32768.0
    if len(wave) < FRAME_LENGTH:
        return np.zeros((0, NUM_MEL_BINS), dtype=np.float32)
    count = 1 + (len(wave) - FRAME_LENGTH) // FRAME_SHIFT
    idx = np.arange(FRAME_LENGTH)[None, :] + FRAME_SHIFT * np.arange(count)[:, None]
    frames = wave[idx]
    frames = frames - frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= PREEMPH * frames[:, :-1]
    frames[:, 0] -= PREEMPH * frames[:, 0]
    frames *= _window()
    spectrum = np.abs(np.fft.rfft(frames, n=FFT_SIZE)) ** 2
    energies = spectrum[:, : FFT_SIZE // 2] @ _mel_banks().T
    return np.log(np.maximum(energies, np.finfo(np.float32).eps)).astype(np.float32)


def model_input(samples: np.ndarray) -> np.ndarray:
    """(1, frames, 80) mean-normalised features for the speaker model."""
    feats = fbank(samples)
    feats = feats - feats.mean(axis=0, keepdims=True)
    return feats[None, :, :]
