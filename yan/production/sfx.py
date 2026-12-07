"""Sound effects synchronised with the animations.

Every animated element emits a cue (time, name). Cue -> sound:
  1. your own files in assets/sfx/<cue>/*.wav (drop any pack you are licensed to use; wins over everything)
  2. Kenney "Interface Sounds" (CC0, bundled in assets/sfx/kenney) for pop / click / tick / ding / question
  3. synthesised here (original): whoosh, riser, impact, sparkle, swish
Trending TikTok/meme sounds are copyrighted recordings: they are never bundled or downloaded.
"""
from __future__ import annotations

import random
import wave
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..config import ROOT

SR = 44100
KENNEY = {"pop": ["drop_001", "drop_002", "drop_003", "drop_004", "pluck_001", "pluck_002"],
          "click": ["click_001", "click_002", "click_003", "select_001", "select_002"],
          "tick": ["tick_001", "tick_002", "tick_004"],
          "ding": ["confirmation_001", "confirmation_002", "confirmation_003"],
          "question": ["question_001", "question_002", "question_003"],
          "open": ["maximize_001", "maximize_002", "open_001", "open_002"],
          "close": ["minimize_001", "minimize_002"],
          "glass": ["glass_001", "glass_002"]}
GAIN = {"pop": 0.55, "click": 0.5, "tick": 0.28, "ding": 0.6, "question": 0.55, "open": 0.5, "close": 0.45,
        "glass": 0.4, "whoosh": 0.5, "riser": 0.42, "impact": 0.8, "sparkle": 0.4, "swish": 0.4}


def _read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        raise ValueError(f"{path}: only 16-bit WAV supported")
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    if sr != SR:  # linear resample is enough for short effects
        x = np.interp(np.linspace(0, len(x) - 1, int(len(x) * SR / sr)), np.arange(len(x)), x).astype(np.float32)
    return x


def _env(n, attack, release):
    e = np.ones(n, np.float32)
    a, r = max(1, int(attack * SR)), max(1, int(release * SR))
    e[:a] = np.linspace(0, 1, a)
    e[-r:] *= np.linspace(1, 0, r)
    return e


def _bandpass_sweep(noise, f0, f1, q=2.2):
    """State-variable band-pass with a centre frequency sweeping f0 -> f1 (per-sample loop, short sounds)."""
    n = len(noise)
    f = np.geomspace(f0, f1, n)
    low = band = 0.0
    out = np.empty(n, np.float32)
    k = 2 * np.sin(np.pi * np.minimum(f, SR / 6.5) / SR)
    for i in range(n):
        low += k[i] * band
        high = noise[i] - low - band / q
        band += k[i] * high
        out[i] = band
    return out


@lru_cache(maxsize=None)
def synth(name: str, variant: int = 0) -> np.ndarray:
    rng = np.random.default_rng(1000 + variant + sum(map(ord, name)))
    if name == "whoosh":
        n = int((0.38 + 0.06 * variant) * SR)
        x = _bandpass_sweep(rng.standard_normal(n).astype(np.float32), 300 + 150 * variant, 5200, 1.6)
        e = np.sin(np.linspace(0, np.pi, n)) ** 2
        x = x * e
    elif name == "swish":
        n = int(0.22 * SR)
        x = _bandpass_sweep(rng.standard_normal(n).astype(np.float32), 6000, 900, 1.8) * np.sin(np.linspace(0, np.pi, n)) ** 2
    elif name == "riser":
        n = int(0.9 * SR)
        t = np.arange(n) / SR
        noise = _bandpass_sweep(rng.standard_normal(n).astype(np.float32), 400, 7000, 2.5)
        tone = np.sin(2 * np.pi * np.cumsum(np.geomspace(180, 1400, n)) / SR)
        x = (0.8 * noise + 0.25 * tone) * (t / t[-1]) ** 2.2
        x[-int(0.02 * SR):] *= np.linspace(1, 0, int(0.02 * SR))
    elif name == "impact":
        n = int(0.7 * SR)
        t = np.arange(n) / SR
        sub = np.sin(2 * np.pi * np.cumsum(38 + 90 * np.exp(-t * 28)) / SR) * np.exp(-t * 6.5)
        hit = rng.standard_normal(n) * np.exp(-t * 60) * 0.5
        x = np.tanh(1.8 * (sub + hit))
    elif name == "sparkle":
        n = int(0.55 * SR)
        t = np.arange(n) / SR
        x = np.zeros(n)
        for i, f in enumerate([1568, 1976, 2349, 3136]):
            d = int(i * 0.055 * SR)
            tt = t[: n - d]
            x[d:] += np.sin(2 * np.pi * f * tt) * np.exp(-tt * 11) * 0.3
    else:
        raise KeyError(name)
    x = x.astype(np.float32)
    return x / (np.abs(x).max() + 1e-6)


@lru_cache(maxsize=None)
def _files(name: str) -> tuple:
    user = ROOT / "assets" / "sfx" / name
    if user.is_dir():
        fs = sorted(p for p in user.iterdir() if p.suffix.lower() == ".wav")
        if fs:
            return tuple(fs)
    return tuple(p for p in (ROOT / "assets" / "sfx" / "kenney" / f"{n}.wav" for n in KENNEY.get(name, [])) if p.exists())


@lru_cache(maxsize=None)
def _load(path: Path) -> np.ndarray:
    x = _read(path)
    return x / (np.abs(x).max() + 1e-6)


def sound(name: str, rng: random.Random) -> np.ndarray | None:
    fs = _files(name)
    if fs:
        return _load(rng.choice(fs))
    try:
        return synth(name, rng.randint(0, 2))
    except KeyError:
        return None


def mix(cues: list[tuple[float, str, float]], duration: float, seed: int = 0, master: float = 1.0) -> tuple[np.ndarray, list]:
    """cues: (time_s, name, gain). Returns (mono track, cues actually placed)."""
    rng = random.Random(seed)
    out = np.zeros(int((duration + 1.0) * SR), np.float32)
    used, last = [], {}
    for t, name, g in sorted(cues):
        if t < 0 or t >= duration:
            continue
        if t - last.get(name, -9) < 0.07:  # never machine-gun the same sound
            continue
        x = sound(name, rng)
        if x is None:
            continue
        i = int(t * SR)
        x = x[: len(out) - i] * GAIN.get(name, 0.5) * g * master
        out[i:i + len(x)] += x
        last[name] = t
        used.append({"t": round(t, 3), "sfx": name})
    return np.clip(out, -1, 1), used
