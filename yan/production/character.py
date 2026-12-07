"""The channel's on-screen character.

Default: an original robot drawn with code (no asset, no licence), coloured with the channel palette,
with lip-sync from the narration volume, blinking, expressions and arm poses.

Your own character instead: put PNGs with transparent background in channels/<slug>/character/
    idle.png  talk_1.png  talk_2.png  talk_3.png  [blink.png happy.png surprised.png point.png]
(same canvas size, e.g. 800x1000, made with any image model or drawn by hand) and set
[character] pack = "character" in channel.toml. Missing optional files fall back to idle.png.
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

UW, UH = 400, 480  # design units


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _mix(a, b, k):
    return tuple(int(a[i] + (b[i] - a[i]) * k) for i in range(3))


class Robot:
    def __init__(self, height: int, body="#4CC9F0", accent="#FFD60A", dark="#111A3A", eye="#E8FBFF"):
        self.h = int(height)
        self.w = int(height * UW / UH)
        self.body, self.accent, self.dark, self.eye = _rgb(body), _rgb(accent), _rgb(dark), _rgb(eye)
        self._cache: dict = {}

    def sprite(self, mouth: int = 0, blink: bool = False, expr: str = "normal", arm: str = "idle") -> Image.Image:
        key = (mouth, blink, expr, arm)
        if key not in self._cache:
            self._cache[key] = self._draw(*key)
        return self._cache[key]

    def _draw(self, mouth, blink, expr, arm) -> Image.Image:
        k = self.h * 2 / UH  # 2x supersampling
        im = Image.new("RGBA", (int(UW * k), int(UH * k)), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        body, dark, acc, eye = self.body, self.dark, self.accent, self.eye
        light, shade = _mix(body, (255, 255, 255), 0.35), _mix(body, (0, 0, 0), 0.28)

        def R(x0, y0, x1, y1, r, fill, outline=None, width=0):
            d.rounded_rectangle([x0 * k, y0 * k, x1 * k, y1 * k], radius=r * k, fill=fill, outline=outline,
                                width=int(width * k))

        def E(cx, cy, rx, ry, fill):
            d.ellipse([(cx - rx) * k, (cy - ry) * k, (cx + rx) * k, (cy + ry) * k], fill=fill)

        def Lr(pts, width, fill):
            d.line([(x * k, y * k) for x, y in pts], fill=fill, width=int(width * k), joint="curve")
            for x, y in pts:
                E(x, y, width / 2, width / 2, fill)

        E(200, 462, 105, 13, (0, 0, 0, 70))                                   # ground shadow
        for x in (150, 220):                                                  # legs + feet
            R(x, 380, x + 30, 440, 10, shade + (255,))
            R(x - 12, 428, x + 42, 456, 13, shade + (255,))
        # arms behind torso
        Lr([(128, 305), (92, 345), (100, 384)], 22, shade + (255,))
        E(100, 388, 18, 18, acc + (255,))
        if arm == "point":
            Lr([(272, 305), (322, 292), (352, 246)], 22, shade + (255,))
            E(354, 240, 19, 19, acc + (255,))
        elif arm == "up":
            Lr([(272, 305), (318, 270), (330, 222)], 22, shade + (255,))
            E(331, 214, 19, 19, acc + (255,))
        else:
            Lr([(272, 305), (308, 345), (300, 384)], 22, shade + (255,))
            E(300, 388, 18, 18, acc + (255,))
        R(120, 268, 280, 396, 40, body + (255,))                              # torso
        R(150, 300, 250, 366, 18, light + (255,))
        d.line([(k * x, k * y) for x, y in [(164, 334), (184, 334), (194, 316), (206, 352), (216, 334), (236, 334)]],
               fill=dark + (255,), width=int(5 * k), joint="curve")           # heartbeat line
        R(184, 246, 216, 276, 6, dark + (255,))                               # neck
        d.line([(200 * k, 74 * k), (200 * k, 38 * k)], fill=shade + (255,), width=int(8 * k))  # antenna
        E(200, 28, 26, 26, acc + (60,))
        E(200, 28, 16, 16, acc + (255,))
        for x0, x1 in ((46, 76), (324, 354)):                                 # ears
            R(x0, 132, x1, 204, 12, dark + (255,))
            R(x0 + 8, 158, x1 - 8, 178, 5, acc + (255,))
        R(70, 68, 330, 264, 64, body + (255,))                                # head
        R(86, 80, 250, 112, 16, light + (120,))                               # highlight
        R(98, 102, 302, 234, 46, (10, 16, 34, 255), outline=shade + (255,), width=4)   # visor
        E(124, 204, 16, 9, (255, 120, 150, 110))                              # cheeks
        E(276, 204, 16, 9, (255, 120, 150, 110))

        ey = 152
        for ex in (156, 244):                                                 # eyes
            if blink:
                R(ex - 20, ey - 3, ex + 20, ey + 4, 3, eye + (255,))
            elif expr == "happy":
                d.arc([(ex - 22) * k, (ey - 16) * k, (ex + 22) * k, (ey + 28) * k], 200, 340, fill=eye + (255,),
                      width=int(10 * k))
            elif expr == "surprised":
                E(ex, ey, 21, 27, eye + (255,))
                E(ex, ey, 9, 12, (10, 16, 34, 255))
                E(ex - 7, ey - 10, 5, 5, (255, 255, 255, 255))
            else:
                R(ex - 17, ey - 23, ex + 17, ey + 23, 15, eye + (255,))
                E(ex - 6, ey - 10, 5, 5, (255, 255, 255, 255))
        mx, my = 200, 204                                                     # mouth
        if expr == "surprised" and mouth == 0:
            E(mx, my, 13, 15, eye + (255,))
        elif mouth == 0:
            d.arc([(mx - 26) * k, (my - 22) * k, (mx + 26) * k, (my + 10) * k], 25, 155, fill=eye + (255,),
                  width=int(7 * k))
        else:
            hh = [0, 6, 11, 16, 21][min(mouth, 4)]
            ww = [0, 20, 23, 25, 24][min(mouth, 4)]
            E(mx, my, ww, hh, eye + (255,))
            if mouth >= 2:
                E(mx, my + hh * 0.45, ww * 0.6, hh * 0.45, (255, 120, 150, 255))
        return im.resize((self.w, self.h), Image.LANCZOS)


class Pack:
    """Character from PNG frames."""

    def __init__(self, folder: Path, height: int):
        self.h = int(height)
        self.frames = {}
        for p in Path(folder).glob("*.png"):
            im = Image.open(p).convert("RGBA")
            self.frames[p.stem] = im.resize((int(im.width * self.h / im.height), self.h), Image.LANCZOS)
        if "idle" not in self.frames:
            raise FileNotFoundError(f"{folder}/idle.png is required")
        self.w = self.frames["idle"].width

    def sprite(self, mouth=0, blink=False, expr="normal", arm="idle"):
        f = self.frames
        if mouth:
            return f.get(f"talk_{min(mouth, 3)}") or f.get("talk_1") or f["idle"]
        if blink and "blink" in f:
            return f["blink"]
        if arm == "point" and "point" in f:
            return f["point"]
        return f.get(expr) or f["idle"]


def make(cfg: dict, style: dict, channel_dir: Path, height: int):
    if not cfg.get("enabled", True):
        return None
    if cfg.get("pack"):
        return Pack(channel_dir / cfg["pack"], height)
    return Robot(height, body=cfg.get("color", style.get("accent2", "#4CC9F0")), accent=style.get("accent", "#FFD60A"),
                 dark=cfg.get("dark", "#111A3A"))


def mouth_track(voice: np.ndarray, sr: int, fps: int, n_frames: int) -> np.ndarray:
    """Lip-sync: narration loudness per video frame -> mouth opening 0..4."""
    hop = sr / fps
    rms = np.array([np.sqrt(np.mean(voice[int(i * hop): int((i + 1) * hop)] ** 2) + 1e-9)
                    for i in range(min(n_frames, int(len(voice) / hop)))], np.float32)
    rms = np.pad(rms, (0, max(0, n_frames - len(rms))))
    ref = np.percentile(rms[rms > 1e-4], 92) if (rms > 1e-4).any() else 1.0
    lvl = np.clip(rms / (ref + 1e-9), 0, 1)
    sm = np.copy(lvl)
    for i in range(1, len(sm)):  # fast attack, slower release: mouths do not flicker
        sm[i] = max(lvl[i], sm[i - 1] * 0.55)
    q = np.digitize(sm, [0.10, 0.30, 0.52, 0.78]).astype(np.int8)
    # alternate shapes on sustained vowels so the mouth keeps moving
    for i in range(2, len(q)):
        if q[i] >= 3 and q[i - 1] == q[i] and q[i - 2] == q[i]:
            q[i] -= 1
    return q


def blink_at(frame: int, fps: int, seed: int = 0) -> bool:
    period = int(fps * 3.4)
    off = (seed * 37) % period
    return (frame + off) % period < 4 or (frame + off + int(fps * 1.3)) % (period * 3) < 4


def bob(t: float, s: float) -> int:
    return int(math.sin(t * 2.6) * 7 * s)


_ = (lru_cache, ImageFilter)
