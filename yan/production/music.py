"""Soundtrack.

1. Your library: assets/music/<mood>/*.mp3|wav (anything you are licensed to use: YouTube Audio Library,
   CC0, or tracks you generate locally with ACE-Step 1.5, MIT licence). One is picked per video.
2. Otherwise a procedural beat is synthesised (original by construction: no licence or Content ID risk):
   drums + bass + chords + arpeggio, with an intro that builds into the first drop and a mood per video.

Moods: tech (steady, 100 bpm) · upbeat (118 bpm, brighter) · tension (86 bpm, minor, sparse) · calm (no drums)
The script can set "music_mood"; otherwise the channel's style.music_mood is used.
"""
from __future__ import annotations

import random
from pathlib import Path

import numpy as np

from .tts.base import write_wav

SR = 44100
MOODS = {
    "tech":    dict(bpm=100, prog=[[57, 60, 64, 67], [53, 57, 60, 64], [48, 52, 55, 59], [55, 59, 62, 66]], drums=1.0, arp=1.0),
    "upbeat":  dict(bpm=118, prog=[[60, 64, 67, 71], [57, 60, 64, 67], [53, 57, 60, 65], [55, 59, 62, 67]], drums=1.2, arp=1.2),
    "tension": dict(bpm=86,  prog=[[50, 53, 57, 60], [46, 50, 53, 57], [48, 51, 55, 58], [45, 48, 52, 57]], drums=0.7, arp=0.6),
    "calm":    dict(bpm=84,  prog=[[53, 57, 60, 64], [48, 52, 55, 59], [50, 53, 57, 60], [55, 59, 62, 65]], drums=0.0, arp=0.8),
}
PROGRESSIONS = {k: v["prog"] for k, v in MOODS.items()}  # kept for backwards compatibility


def _hz(m):
    return 440.0 * 2 ** ((m - 69) / 12)


def _add(out, x, start):
    i = int(start * SR)
    if i >= len(out):
        return
    x = x[: len(out) - i]
    out[i:i + len(x)] += x


def _kick():
    t = np.arange(int(0.32 * SR)) / SR
    return (np.sin(2 * np.pi * np.cumsum(45 + 110 * np.exp(-t * 32)) / SR) * np.exp(-t * 9)).astype(np.float32)


def _hat(rng, open_=False):
    n = int((0.16 if open_ else 0.045) * SR)
    x = rng.standard_normal(n).astype(np.float32)
    x = np.diff(x, prepend=0)  # crude high-pass
    return x * np.exp(-np.arange(n) / SR * (22 if open_ else 90)) * 0.5


def _clap(rng):
    n = int(0.2 * SR)
    t = np.arange(n) / SR
    x = np.diff(rng.standard_normal(n).astype(np.float32), prepend=0)
    env = np.exp(-t * 26) + 0.6 * np.exp(-np.abs(t - 0.012) * 380) + 0.5 * np.exp(-np.abs(t - 0.024) * 380)
    return x * env * 0.33


def _note(freq, dur, kind="pluck"):
    t = np.arange(int(dur * SR)) / SR
    if kind == "pluck":
        return (np.sin(2 * np.pi * freq * t) + 0.3 * np.sin(4 * np.pi * freq * t)) * np.exp(-t * 8)
    if kind == "bass":
        return np.tanh(1.6 * np.sin(2 * np.pi * freq * t)) * np.minimum(1, t / 0.01) * np.exp(-t * 3.2)
    env = np.minimum(1, t / 0.35) * np.minimum(1, np.maximum(0, dur - t) / 0.5)  # pad
    return (np.sin(2 * np.pi * freq * 1.003 * t) + np.sin(2 * np.pi * freq * 0.997 * t) + 0.35 * np.sin(4 * np.pi * freq * t)) * env


def synth(duration: float, mood: str = "tech", bpm: int | None = None, seed: int = 0) -> np.ndarray:
    m = MOODS.get(mood, MOODS["tech"])
    bpm = bpm or m["bpm"]
    rnd, rng = random.Random(seed), np.random.default_rng(seed)
    beat, n = 60 / bpm, int(duration * SR)
    bar = beat * 4
    out = np.zeros(n, np.float32)
    kick, clap, hat, ohat = _kick(), _clap(rng), _hat(rng), _hat(rng, True)
    arp_pat = rnd.choice([[0, 2, 1, 3, 2, 1, 3, 2], [0, 1, 2, 3, 2, 1, 0, 2], [3, 2, 1, 0, 1, 2, 3, 1]])
    bars = int(duration / bar) + 1
    drop = 1 if bars > 3 else 0  # bar 0 = intro (no drums), then the beat comes in
    for b in range(bars):
        t0 = b * bar
        chord = m["prog"][b % len(m["prog"])]
        for note in chord:  # pad
            _add(out, (_note(_hz(note), bar + 0.4, "pad") * 0.035).astype(np.float32), t0)
        full = b >= drop
        if m["drums"] and full:
            for k in (0, 2.5) if b % 2 else (0, 2):  # kick pattern alternates per bar
                _add(out, kick * 0.5 * m["drums"], t0 + k * beat)
            for k in (1, 3):
                _add(out, clap * 0.55 * m["drums"], t0 + k * beat)
            for k in range(8):
                _add(out, (ohat if k == 7 and b % 4 == 3 else hat) * (0.22 if k % 2 else 0.12) * m["drums"], t0 + k * beat / 2)
        root = _hz(chord[0] - 24)
        for k in ((0, 1.5, 2.5) if full else (0,)):  # bass
            _add(out, (_note(root, beat * 0.9, "bass") * 0.2).astype(np.float32), t0 + k * beat)
        for k in range(8):  # arpeggio
            if full or k % 2 == 0:
                _add(out, (_note(_hz(chord[arp_pat[k]] + 12), 0.3) * 0.07 * m["arp"]).astype(np.float32), t0 + k * beat / 2)
    fade = int(1.2 * SR)
    out[:int(0.3 * SR)] *= np.linspace(0, 1, int(0.3 * SR))
    out[-fade:] *= np.linspace(1, 0, fade)
    out = np.tanh(out * 1.4)
    return (out / max(1e-6, np.abs(out).max()) * 0.8).astype(np.float32)


def get_track(duration: float, mood: str, out: Path, library: Path | None = None, seed: int = 0) -> dict:
    if library and (library / mood).is_dir():
        files = sorted(p for p in (library / mood).iterdir() if p.suffix.lower() in (".mp3", ".wav", ".m4a", ".ogg", ".flac"))
        if files:
            pick = random.Random(seed).choice(files)
            return {"path": str(pick), "source": "library", "mood": mood,
                    "licence": "owner-provided (see assets/music/LICENSES.md)"}
    write_wav(out, synth(duration + 1.0, mood, seed=seed), SR)
    return {"path": str(out), "source": "procedural", "mood": mood, "bpm": MOODS.get(mood, MOODS["tech"])["bpm"],
            "licence": "original, generated by YAN"}
