"""Common TTS interface.

Every engine synthesizes ONE chunk of text (a sentence or short phrase) to a mono WAV.
The pipeline synthesizes chunk by chunk, so the exact duration of every chunk is known
without running speech recognition: that is what drives subtitle timing.
"""
from __future__ import annotations

import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


@dataclass
class Chunk:
    text: str
    path: Path
    duration: float  # seconds
    meta: dict = field(default_factory=dict)  # score / heard / words from the verification pass


class TTSEngine:
    name = "base"
    sample_rate = 24000
    owner_voice = False  # True for engines that clone the owner's voice

    def __init__(self, voice_cfg: dict):
        self.cfg = voice_cfg

    def available(self) -> tuple[bool, str]:
        """(ok, reason). Must not download anything."""
        return False, "not implemented"

    def synth(self, text: str, out: Path) -> Chunk:  # pragma: no cover - interface
        raise NotImplementedError


def write_wav(path: Path, samples: np.ndarray, sr: int) -> float:
    """Write float32 [-1,1] or int16 samples as 16-bit mono WAV. Returns duration."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if samples.dtype != np.int16:
        samples = np.clip(samples, -1.0, 1.0)
        samples = (samples * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(samples.tobytes())
    return len(samples) / sr


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        n = w.getnframes()
        ch = w.getnchannels()
        data = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    return data, sr


def trim_silence(samples: np.ndarray, sr: int, thresh: float = 0.01, pad: float = 0.04) -> np.ndarray:
    """Trim leading/trailing silence so chunk timing reflects speech."""
    idx = np.where(np.abs(samples) > thresh)[0]
    if len(idx) == 0:
        return samples
    p = int(pad * sr)
    return samples[max(0, idx[0] - p): min(len(samples), idx[-1] + p)]
