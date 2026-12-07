"""Motion-graphics engine: every frame is drawn in Python and piped to FFmpeg.

Replaces the static cards. A video is a list of SCENES (one per narration line); each scene picks a
template by the beat's type and content, so consecutive scenes never look the same:

  hook       kinetic title, words slam in one by one, big emoji
  stat       number counts up to its value, glow, underline, label
  card       number inside a tilted accent card (second look for figures)
  compare    "A -> B" chips with an arrow, or two bars when both sides are numbers
  statement  keyword revealed by a highlight wipe, emoji on top
  list       items slide in one by one with check marks
  year       timeline that draws itself up to the year
  question   call to action with bouncing arrow

Behind them: animated gradient (palette shifts per scene), or stock VIDEO / photo / AI image when a
provider is configured. On top: the channel character (lip-synced), progress bar. Every animation emits
sound-effect cues. Works for 1080x1920 and 1920x1080.
"""
from __future__ import annotations

import colorsys
import math
import random
import re
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from ..config import ROOT
from . import character as chmod
from .compose import ffmpeg_bin
from .visuals import CJK, _rgb, _wrap, safe_text

FPS = 30


# ----------------------------------------------------------------------------- easing
def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def out_cubic(x):
    return 1 - (1 - clamp(x)) ** 3


def out_expo(x):
    x = clamp(x)
    return 1.0 if x >= 1 else 1 - 2 ** (-10 * x)


def out_back(x, k=1.9):
    x = clamp(x)
    return 1 + (k + 1) * (x - 1) ** 3 + k * (x - 1) ** 2


# ----------------------------------------------------------------------------- context / sprites
# Emoji whose artwork carries fixed content that can contradict the script (📅/📆 always show "July 17"):
# drawn with a neutral equivalent instead (🗓 spiral calendar, no date).
EMOJI_ALIASES = {"1f4c5": "1f5d3", "1f4c6": "1f5d3"}

class Ctx:
    def __init__(self, frame: tuple[int, int], style: dict):
        self.W, self.H = frame
        self.portrait = self.H > self.W
        self.s = self.W / 1080 if self.portrait else self.H / 1080
        self.style = style
        self.font_path = style["font_bold"]
        self.acc, self.acc2 = _rgb(style.get("accent", "#FFD60A")), _rgb(style.get("accent2", "#4CC9F0"))
        self.ink = (14, 16, 30)
        self._fonts, self._emoji = {}, {}
        W, H, s = self.W, self.H, self.s
        if self.portrait:  # top: content | middle: captions | below: character | bottom 20%: Shorts UI, kept empty
            self.zone = (int(70 * s), int(300 * s), W - int(70 * s), int(900 * s))
            self.kicker_xy = (int(70 * s), int(190 * s))
            self.char_h, self.char_xy = int(480 * s), (int(40 * s), int(1600 * s))      # left, bottom
            self.sticker = (int(780 * s), int(1345 * s), int(270 * s))
            self.caption_margin_v, self.caption_size = H - int(1090 * s), int(122 * s)
        else:
            self.zone = (int(560 * s), int(190 * s), W - int(110 * s), int(800 * s))
            self.kicker_xy = (int(560 * s), int(84 * s))
            self.char_h, self.char_xy = int(520 * s), (int(60 * s), int(1010 * s))
            self.sticker = (int(280 * s), int(260 * s), int(230 * s))
            self.caption_margin_v, self.caption_size = int(64 * s), int(92 * s)

    def font(self, size: int):
        size = max(8, int(size))
        if size not in self._fonts:
            self._fonts[size] = ImageFont.truetype(self.font_path, size)
        return self._fonts[size]

    def emoji(self, char: str, size: int) -> Image.Image | None:
        key = (char, size)
        if key not in self._emoji:
            cps = [f"{ord(c):04x}" for c in char if ord(c) not in (0xFE0F, 0x200D)]
            cps = [EMOJI_ALIASES.get(c, c) for c in cps]
            im = None
            for name in ("_".join(cps), cps[0] if cps else ""):
                p = ROOT / "assets" / "emoji" / f"{name}.webp"
                if name and p.exists():
                    im = Image.open(p).convert("RGBA").resize((size, size), Image.LANCZOS)
                    break
            self._emoji[key] = im
        return self._emoji[key]


def fit_text(ctx: Ctx, text: str, size: int, max_w: int, max_lines: int = 2, min_size: int = 36):
    d = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    size = int(size)
    while True:
        f = ctx.font(size)
        lines = _wrap(d, text, f, max_w)
        if (len(lines) <= max_lines and all(d.textbbox((0, 0), ln, font=f)[2] <= max_w for ln in lines)) or size <= min_size:
            return f, lines[:max_lines]
        size = int(size * 0.93)


def text_sprite(ctx: Ctx, text: str, size: int, fill, max_w: int, max_lines: int = 2, stroke: int = 0,
                stroke_fill=(0, 0, 0), shadow: bool = True, gap: float = 0.12) -> Image.Image:
    text = safe_text(text, ctx.font_path)
    f, lines = fit_text(ctx, text, size, max_w, max_lines)
    d0 = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    boxes = [d0.textbbox((0, 0), ln, font=f, stroke_width=stroke) for ln in lines]
    lh = int(f.size * (1 + gap))
    pad = int(26 * ctx.s) + stroke
    w = max(b[2] - b[0] for b in boxes) + 2 * pad
    h = lh * len(lines) + 2 * pad
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ds = ImageDraw.Draw(sh)
        for i, (ln, b) in enumerate(zip(lines, boxes)):
            ds.text(((w - (b[2] - b[0])) / 2 - b[0], pad + i * lh + int(9 * ctx.s)), ln, font=f, fill=(0, 0, 0, 150),
                    stroke_width=stroke, stroke_fill=(0, 0, 0, 150))
        im = sh.filter(ImageFilter.GaussianBlur(7 * ctx.s))
    d = ImageDraw.Draw(im)
    for i, (ln, b) in enumerate(zip(lines, boxes)):
        d.text(((w - (b[2] - b[0])) / 2 - b[0], pad + i * lh), ln, font=f, fill=tuple(fill) + (255,),
               stroke_width=stroke, stroke_fill=tuple(stroke_fill) + (255,))
    return im


def box_sprite(ctx: Ctx, text: str, size: int, bg, fg, max_w: int, max_lines: int = 2, radius: float = 0.32,
               pad_x: float = 0.5, pad_y: float = 0.26) -> Image.Image:
    """Text on a rounded colour box (highlight / pill / chip)."""
    text = safe_text(text, ctx.font_path)
    f, lines = fit_text(ctx, text, size, max_w - int(size * pad_x * 2), max_lines)
    d0 = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    boxes = [d0.textbbox((0, 0), ln, font=f) for ln in lines]
    lh = int(f.size * 1.14)
    px, py = int(f.size * pad_x), int(f.size * pad_y)
    w = max(b[2] - b[0] for b in boxes) + 2 * px
    h = lh * len(lines) + 2 * py
    m = int(16 * ctx.s)
    im = Image.new("RGBA", (w + 2 * m, h + 2 * m), (0, 0, 0, 0))
    sh = Image.new("RGBA", im.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([m, m + int(8 * ctx.s), m + w, m + h + int(8 * ctx.s)], radius=int(f.size * radius),
                                         fill=(0, 0, 0, 120))
    im = sh.filter(ImageFilter.GaussianBlur(6 * ctx.s))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([m, m, m + w, m + h], radius=int(f.size * radius), fill=tuple(bg) + (255,))
    for i, (ln, b) in enumerate(zip(lines, boxes)):
        d.text((m + (w - (b[2] - b[0])) / 2 - b[0], m + py + i * lh - b[1] * 0.25), ln, font=f, fill=tuple(fg) + (255,))
    return im


def glow_sprite(size: int, color, alpha: int = 110) -> Image.Image:
    n = 96
    y, x = np.mgrid[-1:1:n * 1j, -1:1:n * 1j]
    a = np.clip(1 - np.sqrt(x * x + y * y), 0, 1) ** 1.8 * alpha
    arr = np.zeros((n, n, 4), np.uint8)
    arr[..., :3] = color
    arr[..., 3] = a.astype(np.uint8)
    return Image.fromarray(arr).resize((size, size), Image.BILINEAR)


class El:
    """A sprite with an entrance animation and optional idle float."""

    def __init__(self, sprite: Image.Image, cx: float, cy: float, t0: float = 0.0, anim: str = "pop", dur: float = 0.34,
                 float_amp: float = 0.0, phase: float = 0.0, rot: float = 0.0, wobble: float = 0.0):
        if rot:
            sprite = sprite.rotate(rot, Image.BICUBIC, expand=True)
        self.spr, self.cx, self.cy, self.t0, self.anim, self.dur = sprite, cx, cy, t0, anim, dur
        self.float_amp, self.phase, self.wobble = float_amp, phase, wobble
        self._scaled = {}

    def draw(self, img: Image.Image, t: float):
        if t < self.t0:
            return
        p = (t - self.t0) / self.dur
        spr, dx, dy, alpha = self.spr, 0.0, 0.0, 1.0
        if p < 1:
            if self.anim == "pop":
                sc = max(0.05, out_back(p))
                key = round(sc, 2)
                if key not in self._scaled:
                    self._scaled[key] = spr.resize((max(2, int(spr.width * sc)), max(2, int(spr.height * sc))), Image.BILINEAR)
                spr, alpha = self._scaled[key], clamp(p * 3)
            elif self.anim == "slam":  # starts big, lands
                sc = 1 + 1.6 * (1 - out_expo(p))
                spr, alpha = spr.resize((int(spr.width * sc), int(spr.height * sc)), Image.BILINEAR), clamp(p * 2.5)
            elif self.anim == "up":
                dy, alpha = (1 - out_cubic(p)) * spr.height * 0.6, clamp(p * 1.6)
            elif self.anim == "left":
                dx, alpha = -(1 - out_cubic(p)) * spr.width * 0.7, clamp(p * 1.6)
            elif self.anim == "right":
                dx, alpha = (1 - out_cubic(p)) * spr.width * 0.7, clamp(p * 1.6)
            elif self.anim == "fade":
                alpha = clamp(p)
        if self.float_amp:
            dy += math.sin(t * 2.2 + self.phase) * self.float_amp
        if self.wobble:
            dx += math.sin(t * 1.7 + self.phase) * self.wobble
        if alpha < 0.99:
            spr = spr.copy()
            spr.putalpha(spr.getchannel("A").point(lambda a, k=alpha: int(a * k)))
        img.paste(spr, (int(self.cx - spr.width / 2 + dx), int(self.cy - spr.height / 2 + dy)), spr)


class Wipe:
    """Rounded bar that grows left -> right (underline / highlight / chart bar / timeline)."""

    def __init__(self, x0, y0, x1, y1, color, t0, dur=0.4, radius=None):
        self.b, self.color, self.t0, self.dur, self.r = (x0, y0, x1, y1), tuple(color), t0, dur, radius

    def draw(self, img, t):
        if t < self.t0:
            return
        x0, y0, x1, y1 = self.b
        x = x0 + (x1 - x0) * out_cubic((t - self.t0) / self.dur)
        if x - x0 < 2:
            return
        r = self.r if self.r is not None else (y1 - y0) / 2
        ImageDraw.Draw(img).rounded_rectangle([x0, y0, x, y1], radius=min(r, (x - x0) / 2), fill=self.color)


NUMRE = re.compile(r"^(\D*?)(\d[\d.,]*)(.*)$")


def parse_number(text: str):
    """'+369%' -> ('+', 369.0, '%', formatter). None when there is no number."""
    m = NUMRE.match(text.strip())
    if not m:
        return None
    pre, num, suf = m.groups()
    grouped = re.fullmatch(r"\d{1,3}([.,]\d{3})+", num)
    dec = None if grouped else re.search(r"[.,](\d{1,2})$", num)
    if grouped:
        sep = grouped.group(1)[0]
        val = float(re.sub(r"[.,]", "", num))
        fmt = lambda v: f"{int(round(v)):,}".replace(",", sep)
    elif dec:
        sep, nd = num[-len(dec.group(1)) - 1], len(dec.group(1))
        cut = len(num) - nd - 1  # '1.091.87' -> 1091.87: separators before the decimal one are grouping
        val = float(re.sub(r"[.,]", "", num[:cut]) + "." + dec.group(1))
        fmt = lambda v: f"{v:.{nd}f}".replace(".", sep)
    else:
        val = float(re.sub(r"[.,]", "", num))
        fmt = lambda v: str(int(round(v)))
    return pre, val, suf, fmt


class Counter:
    """Number that counts up to its value."""

    def __init__(self, ctx: Ctx, text: str, cx, cy, size, fill, max_w, t0=0.15, dur=0.95, start=None, stroke=0):
        self.ctx, self.cx, self.cy, self.t0, self.dur, self.fill, self.stroke = ctx, cx, cy, t0, dur, fill, stroke
        self.pre, self.val, self.suf, self.fmt = parse_number(text)
        self.start = 0.0 if start is None else start
        self.final = text_sprite(ctx, text, size, fill, max_w, 1, stroke=stroke, stroke_fill=ctx.ink)
        self.font, _ = fit_text(ctx, safe_text(text, ctx.font_path), size, max_w, 1)

    def draw(self, img, t):
        if t < self.t0:
            return
        p = (t - self.t0) / self.dur
        if p >= 1:
            sc = 1 + 0.07 * max(0.0, 1 - (p - 1) * self.dur / 0.22)  # landing punch
            spr = self.final if sc < 1.004 else self.final.resize((int(self.final.width * sc), int(self.final.height * sc)), Image.BILINEAR)
            img.paste(spr, (int(self.cx - spr.width / 2), int(self.cy - spr.height / 2)), spr)
            return
        v = self.start + (self.val - self.start) * out_expo(p)
        txt = safe_text(f"{self.pre}{self.fmt(v)}{self.suf}", self.ctx.font_path)
        d = ImageDraw.Draw(img)
        b = d.textbbox((0, 0), txt, font=self.font, stroke_width=self.stroke)
        x, y = self.cx - (b[2] - b[0]) / 2 - b[0], self.cy - self.font.size * 0.56
        d.text((x + 6 * self.ctx.s, y + 9 * self.ctx.s), txt, font=self.font, fill=(0, 0, 0), stroke_width=self.stroke,
               stroke_fill=(0, 0, 0))
        d.text((x, y), txt, font=self.font, fill=self.fill, stroke_width=self.stroke, stroke_fill=self.ctx.ink)


# ----------------------------------------------------------------------------- scenes
class Scene:
    name = "base"
    media_ok = False  # may sit on stock video / photo

    def __init__(self, ctx: Ctx, spec: dict, dur: float, rng: random.Random, index: int):
        self.ctx, self.spec, self.dur, self.rng, self.index = ctx, spec, dur, rng, index
        self.els, self.cues = [], []
        x0, y0, x1, y1 = ctx.zone
        self.cover = self._cover_card(spec.get("cover"))     # official game cover (ownart)
        if self.cover is not None and not ctx.portrait:      # the text gives way to the card
            x1 -= self.cover.width + int(50 * ctx.s)
        self.x0, self.y0, self.x1, self.y1 = x0, y0, x1, y1
        self.cx, self.cy, self.zw, self.zh = (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0
        self.build()
        if self.cover is not None:
            x, y = ((ctx.zone[2] - self.cover.width / 2, (y0 + y1) / 2) if not ctx.portrait else
                    (ctx.W - 60 * ctx.s - self.cover.width / 2, 1380 * ctx.s))
            self.add(El(self.cover, x, y, 0.2, "pop", 0.45))

    def _cover_card(self, path):
        if not path or not Path(path).exists():
            return None
        c = self.ctx
        try:
            im = Image.open(path).convert("RGB")
        except OSError:
            return None
        bw, bh = (int(430 * c.s), int(560 * c.s)) if not c.portrait else (int(400 * c.s), int(430 * c.s))
        k = min(bw / im.width, bh / im.height)
        im = im.resize((max(2, int(im.width * k)), max(2, int(im.height * k))), Image.LANCZOS)
        b = max(3, int(8 * c.s))
        card = Image.new("RGBA", (im.width + 2 * b, im.height + 2 * b), (255, 255, 255, 255))
        card.paste(im, (b, b))
        return card

    def cue(self, t, name, gain=1.0):
        self.cues.append((t, name, gain))

    def add(self, el, sfx=None, gain=1.0):
        self.els.append(el)
        if sfx:
            self.cue(getattr(el, "t0", 0), sfx, gain)
        return el

    def kicker(self, t0=0.05):
        k = self.spec.get("kicker")
        if k:
            c = self.ctx
            spr = box_sprite(c, k.upper() if not CJK.search(k) else k, int(46 * c.s), c.acc, c.ink, int(self.zw * 0.8), 1,
                             radius=0.5, pad_x=0.6, pad_y=0.3)
            self.add(El(spr, c.kicker_xy[0] + spr.width / 2 - 16 * c.s, c.kicker_xy[1] + spr.height / 2, t0, "left", 0.35))
        idx = self.spec.get("index")
        if idx:
            c = self.ctx
            spr = text_sprite(c, idx, int(40 * c.s), (255, 255, 255), 300, 1)
            # landscape: at the right edge, where a long label cannot reach it
            right = c.W - c.kicker_xy[0] + 20 * c.s if c.portrait else c.W - 90 * c.s
            self.add(El(spr, right - spr.width / 2, c.kicker_xy[1] + spr.height / 2 - 6 * c.s, 0.1, "fade", 0.3))

    def sticker(self, t0=0.55, size=None):
        e = self.spec.get("emoji")
        if not e or (self.cover is not None and self.ctx.portrait):   # the cover sits where the sticker goes
            return
        c = self.ctx
        x, y, sz = c.sticker
        spr = c.emoji(e, size or sz)
        if spr is not None:
            self.add(El(spr, x, y, t0, "pop", 0.4, float_amp=10 * c.s, phase=self.index, rot=self.rng.choice([-10, -6, 7, 11])), "pop", 0.8)

    def small(self, y, t0, max_lines=2, size=58):
        txt = self.spec.get("small")
        if txt:
            c = self.ctx
            spr = text_sprite(c, txt, int(size * c.s), (255, 255, 255), int(self.zw * 0.94), max_lines)
            self.add(El(spr, self.cx, y + spr.height / 2, t0, "up", 0.4))
            return spr.height
        return 0

    def stack(self, items, top=None, bottom=None, gap=-14):
        """items: (sprite, t0, anim, el_kwargs, sfx). Centred vertically in the content zone; everything is
        scaled down together if it does not fit, so text never runs into the captions."""
        top = self.y0 if top is None else top
        bottom = self.y1 if bottom is None else bottom
        g = gap * self.ctx.s
        total = sum(it[0].height for it in items) + g * (len(items) - 1)
        if total > bottom - top:
            k = (bottom - top) / total
            items = [(it[0].resize((max(2, int(it[0].width * k)), max(2, int(it[0].height * k))), Image.LANCZOS),) + tuple(it[1:])
                     for it in items]
            g, total = g * k, bottom - top
        y = top + (bottom - top - total) / 2
        for spr, t0, anim, kw, sfx in items:
            self.add(El(spr, self.cx, y + spr.height / 2, t0, anim, **kw), sfx)
            y += spr.height + g

    def small_sprite(self, max_lines=2, size=56):
        txt = self.spec.get("small")
        return text_sprite(self.ctx, txt, int(size * self.ctx.s), (255, 255, 255), int(self.zw * 0.94), max_lines) if txt else None

    def build(self):
        pass

    def draw(self, img, t):
        for el in self.els:
            el.draw(img, t)

    def expr(self, t):
        return "normal"

    def arm(self, t):
        return "idle"


class Hook(Scene):
    name, media_ok = "hook", True

    def build(self):
        c, s = self.ctx, self.ctx.s
        text = safe_text(self.spec.get("big", ""), c.font_path)
        words = text.split() if not CJK.search(text) else [text]
        f, lines = fit_text(c, text, int(200 * s), int(self.zw * 0.96), 3, int(90 * s))
        lh = int(f.size * 1.34)
        e = self.spec.get("emoji")
        esz = int(250 * s)
        total_h = lh * len(lines) + (esz * 0.85 if e else 0)
        y = self.cy - total_h / 2
        if e and c.emoji(e, esz) is not None:
            self.add(El(c.emoji(e, esz), self.cx, y + esz * 0.42, 0.05, "slam", 0.35, float_amp=9 * s, rot=-8), "impact")
            y += esz * 0.85
        else:
            self.cue(0.02, "impact")
        d0 = ImageDraw.Draw(Image.new("RGB", (8, 8)))
        i = 0
        for li, ln in enumerate(lines):
            ws = ln.split() if len(words) > 1 else [ln]
            widths = [d0.textbbox((0, 0), w, font=f)[2] for w in ws]
            space = f.size * 0.26
            x = self.cx - (sum(widths) + space * (len(ws) - 1)) / 2
            for w, ww in zip(ws, widths):
                last = (li == len(lines) - 1 and w == ws[-1]) and len(words) > 1
                spr = box_sprite(c, w, f.size, c.acc, c.ink, int(self.zw), 1, radius=0.22, pad_x=0.22, pad_y=0.1) if last \
                    else text_sprite(c, w, f.size, (255, 255, 255), int(self.zw), 1, stroke=int(5 * s), stroke_fill=c.ink)
                self.add(El(spr, x + ww / 2, y + li * lh + lh / 2, 0.16 + i * 0.13, "slam", 0.26,
                            rot=self.rng.choice([-3, -2, 2, 3]) if last else 0), "pop", 0.9)
                x += ww + space
                i += 1
        self.kicker(0.0)

    def expr(self, t):
        return "surprised" if t < 1.1 else "normal"

    def arm(self, t):
        return "up" if t < 1.4 else "idle"


class Stat(Scene):
    name = "stat"

    def build(self):
        c, s = self.ctx, self.ctx.s
        big = self.spec.get("big", "")
        self.kicker()
        cy = self.y0 + self.zh * 0.40
        g = int(min(self.zw, self.zh) * 1.25)
        self.add(El(glow_sprite(g, c.acc, 85), self.cx, cy, 0.0, "fade", 0.5))
        self.t_end = 0.2
        if parse_number(big):
            self.t_end = 0.2 + min(1.05, self.dur * 0.3)
            self.add(Counter(c, big, self.cx, cy, int(330 * s), c.acc, int(self.zw * 0.98), 0.2, self.t_end - 0.2, stroke=int(6 * s)))
            self.cue(0.05, "riser", 0.8)
            for k in range(1, 9):
                self.cue(0.2 + (self.t_end - 0.2) * (k / 9) ** 0.6, "tick", 0.6)
            self.cue(self.t_end, "ding")
        else:
            self.add(El(text_sprite(c, big, int(240 * s), c.acc, int(self.zw * 0.96), 2, stroke=int(6 * s), stroke_fill=c.ink),
                        self.cx, cy, 0.15, "slam", 0.3), "impact", 0.7)
        uy = cy + 170 * s
        self.add(Wipe(self.cx - self.zw * 0.24, uy, self.cx + self.zw * 0.24, uy + 14 * s, (255, 255, 255), self.t_end + 0.05, 0.35))
        self.small(uy + 34 * s, self.t_end + 0.15, 2, 54)
        self.sticker(self.t_end + 0.3)

    def expr(self, t):
        return "surprised" if self.t_end <= t < self.t_end + 1.6 else "normal"

    def arm(self, t):
        return "point" if t < self.t_end + 1.6 else "idle"


class Card(Scene):
    name = "card"

    def build(self):
        c, s = self.ctx, self.ctx.s
        self.kicker()
        big = self.spec.get("big", "")
        spr = box_sprite(c, big, int(250 * s), c.acc, c.ink, int(self.zw * 0.92), 1, radius=0.2, pad_x=0.32, pad_y=0.2)
        spr = spr.rotate(self.rng.choice([-4, -3, 3, 4]), Image.BICUBIC, expand=True)
        items = [(spr, 0.15, "left", dict(dur=0.42), "whoosh")]
        sm = self.small_sprite()
        if sm:
            items.append((sm, 0.6, "up", dict(dur=0.4), None))
        self.stack(items, gap=6)
        self.cue(0.5, "pop")
        self.sticker(0.9)

    def arm(self, t):
        return "point" if 0.3 < t < 2.4 else "idle"


SPLIT = re.compile(r"\s*(?:→|->|»|➜|\bvs\.?\b|\bfrente a\b)\s*", re.I)


class Compare(Scene):
    name = "compare"

    def build(self):
        c, s = self.ctx, self.ctx.s
        self.kicker()
        a, b = SPLIT.split(self.spec.get("big", ""), 1)
        pa, pb = parse_number(a), parse_number(b)
        cy = self.y0 + self.zh * 0.40
        if pa and pb and pa[2].strip() == pb[2].strip() and ":" not in a + b:
            mx = max(pa[1], pb[1], 1e-9)
            bh, gap, x0 = 120 * s, 70 * s, self.x0 + 20 * s
            full = self.zw - 40 * s
            for i, (txt, p, col, t0) in enumerate(((a, pa, (255, 255, 255), 0.25), (b, pb, c.acc, 0.95))):
                y = cy - bh - gap / 2 + i * (bh + gap)
                w = max(full * 0.10, full * p[1] / mx * 0.62)
                self.add(Wipe(x0, y, x0 + w, y + bh, col, t0, 0.6, radius=24 * s))
                lab = text_sprite(c, txt, int(104 * s), col, int(full * 0.36), 1, stroke=int(4 * s), stroke_fill=c.ink)
                self.add(El(lab, x0 + w + 26 * s + lab.width / 2 - 20 * s, y + bh / 2, t0 + 0.45, "pop", 0.3), "pop")
                self.cue(t0, "swish")
            self.t_end = 1.5
            self.cue(1.45, "ding")
            self.small(cy + bh + gap / 2 + 40 * s, 1.6)
        else:
            wmax = int(self.zw * 0.40)
            left = box_sprite(c, a, int(150 * s), (255, 255, 255), c.ink, wmax, 1, radius=0.28)
            right = box_sprite(c, b, int(170 * s), c.acc, c.ink, int(self.zw * 0.46), 1, radius=0.28)
            lx, rx = self.x0 + left.width / 2 - 6 * s, self.x1 - right.width / 2 + 6 * s
            if rx - right.width / 2 - (lx + left.width / 2) < 90 * s:  # keep room for the arrow
                left = box_sprite(c, a, int(120 * s), (255, 255, 255), c.ink, int(self.zw * 0.36), 1, radius=0.28)
                right = box_sprite(c, b, int(136 * s), c.acc, c.ink, int(self.zw * 0.4), 1, radius=0.28)
                lx, rx = self.x0 + left.width / 2 - 6 * s, self.x1 - right.width / 2 + 6 * s
            self.add(El(left, lx, cy, 0.2, "pop", 0.32, rot=-3), "pop")
            ax0, ax1 = lx + left.width / 2 - 4 * s, rx - right.width / 2 + 4 * s
            self.add(Wipe(ax0, cy - 9 * s, ax1, cy + 9 * s, (255, 255, 255), 0.75, 0.3))
            self.cue(0.75, "swish")
            hd = int(34 * s)
            head = Image.new("RGBA", (hd * 2, hd * 2), (0, 0, 0, 0))
            ImageDraw.Draw(head).polygon([(4, 2), (hd * 2 - 4, hd), (4, hd * 2 - 2)], fill=(255, 255, 255, 255))
            self.add(El(head, ax1 - hd * 0.4, cy, 1.0, "pop", 0.2))
            self.add(El(right, rx, cy, 1.1, "slam", 0.3, rot=3), "impact", 0.6)
            self.t_end = 1.25
            self.cue(1.25, "ding", 0.8)
            self.small(cy + max(left.height, right.height) / 2 + 40 * s, 1.5)
        self.sticker(1.9)

    def expr(self, t):
        return "surprised" if self.t_end <= t < self.t_end + 1.3 else "normal"

    def arm(self, t):
        return "point" if 0.2 < t < self.t_end + 1.3 else "idle"


class Statement(Scene):
    name, media_ok = "statement", True

    def build(self):
        c, s = self.ctx, self.ctx.s
        self.kicker()
        items = []
        e = self.spec.get("emoji")
        esz = int(250 * s)
        if e and c.emoji(e, esz) is not None:
            items.append((c.emoji(e, esz), 0.1, "pop", dict(dur=0.42, float_amp=12 * s, phase=self.index), "pop"))
        big = self.spec.get("big", "")
        if self.index % 2:
            spr = box_sprite(c, big, int(190 * s), c.acc, c.ink, int(self.zw * 0.96), 2, radius=0.2, pad_x=0.3, pad_y=0.14)
            items.append((spr.rotate(-2, Image.BICUBIC, expand=True), 0.35, "left", dict(dur=0.4), "whoosh"))
        else:
            spr = text_sprite(c, big, int(210 * s), c.acc, int(self.zw * 0.98), 2, stroke=int(6 * s), stroke_fill=c.ink)
            items.append((spr, 0.35, "slam", dict(dur=0.3), "impact"))
        sm = self.small_sprite()
        if sm:
            items.append((sm, 0.85, "up", dict(dur=0.4), None))
        self.stack(items)

    def arm(self, t):
        return "up" if 0.4 < t < 1.6 else "idle"


class ListScene(Scene):
    name = "list"

    def build(self):
        c, s = self.ctx, self.ctx.s
        self.kicker()
        items = self.spec.get("items") or [x.strip() for x in re.split(r"[·;•|]|,\s", self.spec.get("small", "")) if x.strip()]
        big = self.spec.get("big", "")
        y = self.y0
        if big:
            spr = text_sprite(c, big, int(150 * s), c.acc, int(self.zw * 0.96), 1, stroke=int(5 * s), stroke_fill=c.ink)
            self.add(El(spr, self.cx, y + spr.height / 2, 0.12, "slam", 0.3), "impact", 0.5)
            y += spr.height + 4 * s
        items = items[:3 if big else 4] or [self.spec.get("small", "")]
        step = min(1.0, max(0.45, (self.dur - 1.2) / max(1, len(items))))
        for i, it in enumerate(items):
            row = box_sprite(c, it, int(58 * s), (255, 255, 255), c.ink, int(self.zw * 0.86), 1, radius=0.45)
            t0 = 0.55 + i * step
            ry = y + row.height / 2
            self.add(El(row, self.cx + 34 * s, ry, t0, "right", 0.36), "click")
            dot = Image.new("RGBA", (int(84 * s),) * 2, (0, 0, 0, 0))
            dd = ImageDraw.Draw(dot)
            dd.ellipse([0, 0, dot.width - 1, dot.height - 1], fill=c.acc + (255,))
            n = str(i + 1)
            f = c.font(int(50 * s))
            bb = dd.textbbox((0, 0), n, font=f)
            dd.text(((dot.width - bb[2] - bb[0]) / 2, (dot.height - bb[3] - bb[1]) / 2), n, font=f, fill=c.ink + (255,))
            self.add(El(dot, self.cx + 34 * s - row.width / 2 - 8 * s, ry, t0 + 0.1, "pop", 0.3))
            y += row.height - 6 * s
        self.sticker(0.8)

    def arm(self, t):
        return "point" if 0.5 < t < 2.5 else "idle"


class Year(Scene):
    name = "year"

    def build(self):
        c, s = self.ctx, self.ctx.s
        self.kicker()
        big = self.spec.get("big", "")
        target = int(parse_number(big)[1])
        cy = self.y0 + self.zh * 0.25
        self.t_end = 0.25 + min(1.1, self.dur * 0.3)
        self.add(Counter(c, big, self.cx, cy, int(300 * s), c.acc, int(self.zw * 0.96), 0.25, self.t_end - 0.25,
                         start=target - 6, stroke=int(6 * s)))
        for k in range(6):
            self.cue(0.25 + (self.t_end - 0.25) * (k / 6) ** 0.7, "tick")
        self.cue(self.t_end, "ding")
        ly = cy + 190 * s
        xa, xb = self.x0 + 60 * s, self.x1 - 60 * s
        self.add(Wipe(xa, ly - 5 * s, xb, ly + 5 * s, (255, 255, 255), 0.3, self.t_end - 0.3))
        for k, yr in enumerate((target - 2, target - 1, target)):
            x = xa + (xb - xa) * k / 2
            hot = k == 2
            r = int((30 if hot else 20) * s)
            dot = Image.new("RGBA", (2 * r + 4, 2 * r + 4), (0, 0, 0, 0))
            ImageDraw.Draw(dot).ellipse([2, 2, 2 * r + 2, 2 * r + 2], fill=(c.acc if hot else (255, 255, 255)) + (255,),
                                        outline=c.ink + (255,), width=int(5 * s))
            t0 = 0.3 + (self.t_end - 0.3) * k / 2
            self.add(El(dot, x, ly, t0, "pop", 0.25))
            lab = text_sprite(c, str(yr), int((62 if hot else 48) * s), c.acc if hot else (255, 255, 255), 400, 1)
            self.add(El(lab, x, ly + 62 * s, t0 + 0.05, "up", 0.3))
        self.small(ly + 104 * s, self.t_end + 0.15, 2, 52)
        self.sticker(self.t_end + 0.35)

    def expr(self, t):
        return "surprised" if self.t_end <= t < self.t_end + 1.4 else "normal"

    def arm(self, t):
        return "point" if t < self.t_end + 1.4 else "idle"


class Question(Scene):
    name, media_ok = "question", True

    def build(self):
        c, s = self.ctx, self.ctx.s
        self.kicker()
        big = self.spec.get("big", "?")
        spr = box_sprite(c, big, int(220 * s), c.acc, c.ink, int(self.zw * 0.94), 2, radius=0.22, pad_x=0.3, pad_y=0.14)
        items = [(spr.rotate(-3, Image.BICUBIC, expand=True), 0.1, "pop", dict(dur=0.4, float_amp=8 * s), "question")]
        sm = self.small_sprite(3, 60)
        if sm:
            items.append((sm, 0.5, "up", dict(dur=0.4), None))
        self.stack(items, gap=10)
        self.spec.setdefault("emoji", "👇")
        self.sticker(0.9)

    def expr(self, t):
        return "happy"

    def arm(self, t):
        return "up"


def choose_scene(spec: dict, i: int) -> type:
    t, big = spec.get("type", "statement"), spec.get("big", "")
    num = parse_number(big)
    if t == "hook":
        return Hook
    if t == "question":
        return Question
    if SPLIT.search(big) and len(SPLIT.split(big, 1)) == 2 and all(SPLIT.split(big, 1)):
        return Compare
    if num and re.fullmatch(r"(19|20)\d\d", big.strip()):
        return Year
    if t == "list" or spec.get("items"):
        return ListScene
    if num and t in ("stat", "compare"):
        return Stat if spec.get("_stat_n", 0) % 2 == 0 else Card
    if t == "stat":
        return Stat
    return Statement


EMOJI_BY_TYPE = {"stat": "📈", "compare": "⚖️", "list": "📝", "question": "💬", "statement": "💡", "hook": "🤯"}


# the example of the prompt copied as it is: more than 100 scripts showed a card saying «A → B» (24-11)
_PLACEHOLDER = re.compile(r" *[A-Z] *(?:→|->|»|➜|vs[.]?) *[A-Z] *", re.I)


def _no_placeholder(sp: dict) -> None:
    if not _PLACEHOLDER.fullmatch(sp["big"]):
        return
    items = [str(x).strip() for x in sp.get("items") or [] if str(x).strip()]
    if len(items) == 2 and all(1 < len(x) <= 16 for x in items):
        sp["big"] = f"{items[0]} → {items[1]}"
    else:
        sp["type"], sp["big"] = "statement", sp["kicker"] or sp["small"] or "…"
        if sp["big"] == sp["small"]:
            sp["small"] = ""


def build_specs(script: dict, style: dict) -> list[dict]:
    """One scene spec per narration line: hook, beats..., cta, loop line."""
    q0 = next((b.get("visual", {}).get("query") for b in script["beats"] if b.get("visual", {}).get("query")), "")
    specs = [{"type": "hook", "big": script["thumbnail_text"], "emoji": script.get("hook_emoji", "🤯"),
              "kicker": style.get("channel_badge", ""), "query": q0}]
    n, k = len(script["beats"]), 0
    for i, b in enumerate(script["beats"]):
        v = b.get("visual", {})
        sp = {"type": v.get("type", "statement"), "big": v.get("big", ""), "small": v.get("small", ""),
              "kicker": b.get("on_screen", ""), "index": f"{i + 1}/{n}", "items": v.get("items"),
              "emoji": v.get("emoji") or EMOJI_BY_TYPE.get(v.get("type", "statement")), "query": v.get("query", ""),
              "_stat_n": k}
        sp["big"] = str(sp["big"] or sp["kicker"] or "…")       # never an empty headline (see content/script.sanitize)
        sp["small"], sp["kicker"] = str(sp["small"] or ""), str(sp["kicker"] or "")
        _no_placeholder(sp)
        if parse_number(sp["big"]) and sp["type"] in ("stat", "compare"):
            k += 1
        specs.append(sp)
    outro = script.get("outro") or []
    rest = len(script["narration"]) - len(specs) - len(outro)
    for j in range(rest):
        if j == 0:
            specs.append({"type": "question", "big": style.get("cta_big", "?"), "small": script["cta"], "emoji": "👇",
                          "kicker": style.get("channel_badge", "")})
        else:  # loop line: same picture as the opening so the Short loops cleanly
            specs.append(dict(specs[0], _loop=True))
    for o in outro:   # channel outro ("the source is in the comments"...): its own card, pointing down
        specs.append({"type": "question", "big": o.get("big") or style.get("outro_big", "INFO"), "small": "",
                      "emoji": "💬", "kicker": style.get("channel_badge", ""), "_outro": True})
    return specs


# ----------------------------------------------------------------------------- backgrounds
def _shift(rgb, deg, sat=1.0, val=1.0):
    h, s, v = colorsys.rgb_to_hsv(*(x / 255 for x in rgb))
    r, g, b = colorsys.hsv_to_rgb((h + deg / 360) % 1, clamp(s * sat), clamp(v * val))
    return int(r * 255), int(g * 255), int(b * 255)


HUES = [0, 38, -32, 72, -64, 150]
PATTERNS = ["dots", "grid", "diag", "rings", "plus", "none"]


class GradientBG:
    def __init__(self, ctx: Ctx, index: int, seed: int):
        self.ctx = ctx
        W, H = ctx.W, ctx.H
        self.lw, self.lh = W // 4, H // 4
        rnd = random.Random(seed)
        hue = HUES[index % len(HUES)]
        top, bot = _shift(_rgb(ctx.style.get("bg_top", "#0B1026")), hue), _shift(_rgb(ctx.style.get("bg_bottom", "#22307A")), hue)
        yy = np.linspace(0, 1, self.lh)[:, None, None]
        base = (np.array(top) * (1 - yy) + np.array(bot) * yy) * np.ones((1, self.lw, 1))
        y, x = np.mgrid[-1:1:self.lh * 1j, -1:1:self.lw * 1j]
        vig = 1 - 0.38 * np.clip(x * x * 0.7 + y * y * 0.8, 0, 1)[..., None]
        self.base = Image.fromarray((base * vig).astype(np.uint8))
        self.blobs = []
        for i in range(4):
            col = (ctx.acc, ctx.acc2, _shift(ctx.acc2, 60), _shift(ctx.acc, -30))[i]
            size = int(self.lw * rnd.uniform(0.9, 1.5))
            self.blobs.append((glow_sprite(size, col, rnd.randint(45, 80)), rnd.uniform(0, 6.28), rnd.uniform(0.12, 0.3),
                               rnd.uniform(0.2, 0.8), rnd.uniform(0.15, 0.85)))
        self.pattern = self._pattern(PATTERNS[(index + seed) % len(PATTERNS)], W, H, ctx.s)
        self.dir = rnd.choice([(18, 9), (-14, 12), (10, -16), (-12, -10)])

    @staticmethod
    def _pattern(kind, W, H, s):
        if kind == "none":
            return None
        step = int(72 * s)
        im = Image.new("L", (W + 2 * step, H + 2 * step), 0)
        d = ImageDraw.Draw(im)
        if kind == "dots":
            for yy in range(0, im.height, step):
                for xx in range((yy // step % 2) * step // 2, im.width, step):
                    d.ellipse([xx - 4 * s, yy - 4 * s, xx + 4 * s, yy + 4 * s], fill=34)
        elif kind == "grid":
            for xx in range(0, im.width, step):
                d.line([(xx, 0), (xx, im.height)], fill=16, width=max(1, int(2 * s)))
            for yy in range(0, im.height, step):
                d.line([(0, yy), (im.width, yy)], fill=16, width=max(1, int(2 * s)))
        elif kind == "diag":
            for xx in range(-im.height, im.width, step):
                d.line([(xx, 0), (xx + im.height, im.height)], fill=14, width=int(10 * s))
        elif kind == "rings":
            for r in range(step, int(max(im.size) * 0.9), step * 2):
                d.ellipse([im.width * 0.78 - r, im.height * 0.2 - r, im.width * 0.78 + r, im.height * 0.2 + r], outline=20,
                          width=int(5 * s))
        elif kind == "plus":
            for yy in range(0, im.height, step * 2):
                for xx in range((yy // (step * 2) % 2) * step, im.width, step * 2):
                    d.line([(xx - 10 * s, yy), (xx + 10 * s, yy)], fill=30, width=int(4 * s))
                    d.line([(xx, yy - 10 * s), (xx, yy + 10 * s)], fill=30, width=int(4 * s))
        return im, step

    def frame(self, t: float) -> Image.Image:
        im = self.base.copy()
        for spr, ph, sp, bx, by in self.blobs:
            x = (bx + 0.28 * math.sin(t * sp + ph)) * self.lw
            y = (by + 0.22 * math.cos(t * sp * 0.8 + ph)) * self.lh
            im.paste(spr, (int(x - spr.width / 2), int(y - spr.height / 2)), spr)
        im = im.resize((self.ctx.W, self.ctx.H), Image.BILINEAR)
        if self.pattern:
            pat, step = self.pattern
            ox, oy = int(step + (t * self.dir[0] * self.ctx.s) % step), int(step + (t * self.dir[1] * self.ctx.s) % step)
            im.paste((255, 255, 255), (0, 0), pat.crop((ox - step, oy - step, ox - step + self.ctx.W, oy - step + self.ctx.H)))
        return im

    def close(self):
        pass


def _shade(ctx: Ctx, w: int, h: int, strength: float) -> np.ndarray:
    """Multiply map that darkens media so white text always reads (darker where captions sit)."""
    y = np.linspace(0, 1, h)[:, None]
    m = 1 - strength * (0.55 + 0.45 * np.exp(-((y - 0.5) / 0.38) ** 2))
    return np.repeat(m, w, axis=1)[..., None].astype(np.float32)


class ImageBG:
    def __init__(self, ctx: Ctx, path: Path, index: int):
        self.ctx = ctx
        W, H = ctx.W, ctx.H
        k = 1.16
        im = ImageOps.fit(Image.open(path).convert("RGB"), (int(W * k / 2), int(H * k / 2)), Image.LANCZOS)
        tint = np.array(_shift(_rgb(ctx.style.get("bg_bottom", "#22307A")), HUES[index % len(HUES)]), np.float32)
        arr = np.asarray(im, np.float32) * _shade(ctx, im.width, im.height, 0.5) * 0.82 + tint * 0.18
        self.im = Image.fromarray(arr.clip(0, 255).astype(np.uint8))
        self.mode = index % 4

    def frame(self, t: float, dur: float = 6.0) -> Image.Image:
        W2, H2 = self.ctx.W // 2, self.ctx.H // 2
        p = clamp(t / max(dur, 0.1))
        mx, my = self.im.width - W2, self.im.height - H2
        x, y = [(mx * p, my / 2), (mx * (1 - p), my / 2), (mx / 2, my * p), (mx / 2, my * (1 - p))][self.mode]
        return self.im.crop((int(x), int(y), int(x) + W2, int(y) + H2)).resize((self.ctx.W, self.ctx.H), Image.BILINEAR)

    def close(self):
        pass


class VideoBG:
    """Stock clip decoded by FFmpeg at half resolution, darkened and tinted."""

    def __init__(self, ctx: Ctx, path: Path, index: int, opts: dict | None = None):
        """opts (06-12-2026, own gameplay clips): start = seconds into the clip, bright = no darkening or tint,
        full = full resolution, fit = "blur" shows the whole frame (e.g. 16:9 gameplay in a Short) over a blurred fill."""
        o = opts or {}
        self.ctx = ctx
        div = 1 if o.get("full") else 2
        self.w, self.h = ctx.W // div // 2 * 2, ctx.H // div // 2 * 2
        w, h = self.w, self.h
        if o.get("fit") == "blur":
            vf = (f"split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=20:2,"
                  f"eq=brightness=-0.22[bg];[b]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];"
                  f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps={FPS}")
        else:
            vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS}"
        start = ["-ss", f"{float(o['start']):.2f}"] if o.get("start") else []
        self.proc = subprocess.Popen(
            [ffmpeg_bin(), "-v", "error", "-stream_loop", "-1", *start, "-i", str(path), "-an",
             "-filter_complex" if o.get("fit") == "blur" else "-vf", vf,
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if o.get("bright"):
            self.shade, self.tint = np.float32(1.0), np.float32(0.0)
        else:
            self.shade = _shade(ctx, self.w, self.h, 0.52) * 0.86
            self.tint = np.array(_shift(_rgb(ctx.style.get("bg_bottom", "#22307A")), HUES[index % len(HUES)]), np.float32) * 0.14
        self.last = None

    def frame(self, t: float) -> Image.Image:
        n = self.w * self.h * 3
        buf = self.proc.stdout.read(n)
        if len(buf) == n:
            arr = np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 3).astype(np.float32)
            self.last = Image.fromarray((arr * self.shade + self.tint).clip(0, 255).astype(np.uint8))
        if self.last is None:
            self.last = Image.new("RGB", (self.w, self.h), _rgb(self.ctx.style.get("bg_top", "#0B1026")))
        return self.last.resize((self.ctx.W, self.ctx.H), Image.BILINEAR)

    def close(self):
        try:
            self.proc.kill()
            self.proc.stdout.close()
        except OSError:
            pass


class SlideshowBG(ImageBG):
    """Several pictures of the same thing, one after another with a short dissolve."""
    FADE = 0.6

    def __init__(self, ctx: Ctx, paths: list[Path], index: int):
        self.slides = [ImageBG(ctx, p, index + k) for k, p in enumerate(paths)]

    def frame(self, t: float, dur: float = 6.0) -> Image.Image:
        # at least 3.5 s each: a short scene shows fewer
        n = max(1, min(len(self.slides), int(dur // 3.5)))
        each = dur / n
        k = min(n - 1, int(t / each))
        img = self.slides[k].frame(t - k * each, each + self.FADE)
        into = t - k * each
        if k and into < self.FADE:
            img = Image.blend(self.slides[k - 1].frame(each + into, each + self.FADE), img, into / self.FADE)
        return img


def make_bg(ctx: Ctx, media: dict | None, scene: Scene, index: int, seed: int):
    more = [Path(x) for x in (media or {}).get("more") or [] if Path(x).exists()]
    if media and more and media.get("kind") == "image" and Path(media.get("path", "")).exists():
        try:
            return SlideshowBG(ctx, [Path(media["path"]), *more], index), "image"
        except OSError:
            pass
    if media and media.get("path") and (scene.media_ok or media.get("any_scene")) and Path(media.get("path", "")).exists():
        try:
            if media.get("kind") == "video":
                return VideoBG(ctx, Path(media["path"]), index, media.get("play")), "video"
            return ImageBG(ctx, Path(media["path"]), index), media.get("kind", "image")
        except OSError:
            pass
    return GradientBG(ctx, index, seed), "gradient"


# ----------------------------------------------------------------------------- render
TRANSITIONS = ["cut_flash", "slide_left", "zoom", "slide_up", "slide_right"]
TRANS_DUR = 0.28


def plan(script: dict, lines: list[dict], total: float, ctx: Ctx, seed: int) -> list[dict]:
    """Scene timeline: each scene runs from its line's start to the next line's start."""
    specs = build_specs(script, ctx.style)
    starts = [0.0] + [ln["start"] - 0.12 for ln in lines[1:]]
    ends = starts[1:] + [total]
    out = []
    for i, (sp, a, b) in enumerate(zip(specs, starts, ends)):
        cls = choose_scene(sp, i)
        out.append({"i": i, "start": a, "end": b, "spec": sp, "cls": cls, "template": cls.name})
    return out


def render(script: dict, lines: list[dict], total: float, frame: tuple[int, int], style: dict, voice_wav: Path,
           out_video: Path | None, ffmpeg_args_after_video: list[str] | None = None, media: list[dict | None] | None = None,
           character_cfg: dict | None = None, channel_dir: Path | None = None, seed: int = 0,
           frames_out: dict | None = None, only_plan: bool = False) -> dict:
    """Draw every frame. If out_video is given, frames are piped to FFmpeg (which also receives the audio
    inputs/filters in ffmpeg_args_after_video). frames_out={time_s: path} saves stills (cover, tests)."""
    from .tts.base import read_wav
    ctx = Ctx(frame, style)
    W, H, s = ctx.W, ctx.H, ctx.s
    scenes_plan = plan(script, lines, total, ctx, seed)
    n_frames = int(round(total * FPS))
    rng = random.Random(seed)

    char = chmod.make(character_cfg or {}, style, channel_dir or ROOT, ctx.char_h)
    voice, sr = read_wav(voice_wav)
    mouth = chmod.mouth_track(voice, sr, FPS, n_frames)

    cues, used_bg = [], []
    scenes = []
    for sp in scenes_plan:
        m = media[sp["i"]] if media and sp["i"] < len(media) else None
        if m and m.get("cover"):
            sp["spec"] = dict(sp["spec"], cover=m["cover"])
        sc = sp["cls"](ctx, sp["spec"], sp["end"] - sp["start"], random.Random(seed * 131 + sp["i"]), sp["i"])
        scenes.append(sc)
        trs = [t for t in (style.get("transitions") or []) if t in TRANSITIONS] or TRANSITIONS  # per-video subset
        tr = "none" if sp["i"] == 0 else trs[(sp["i"] + seed) % len(trs)]
        sp["transition"] = tr
        if sp["i"] > 0:
            cues.append((sp["start"], "whoosh", 0.9))
        cues += [(sp["start"] + t, name, g) for t, name, g in sc.cues]

    if only_plan:  # timeline + sound cues without drawing anything
        return {"frames": n_frames, "cues": cues, "scenes": [{"i": p["i"], "template": p["template"],
                                                             "media_ok": p["cls"].media_ok} for p in scenes_plan]}
    proc = None
    if out_video is not None:
        cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
               "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-"] + (ffmpeg_args_after_video or []) + [str(out_video)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    want = {int(round(t * FPS)): p for t, p in (frames_out or {}).items()}
    white = Image.new("RGB", (W, H), (255, 255, 255))
    bar_h = int(12 * s)
    cur, bg, prev_img = -1, None, None
    last_scene_img = None
    try:
        for fi in range(n_frames):
            t = fi / FPS
            while cur + 1 < len(scenes_plan) and t >= scenes_plan[cur + 1]["start"]:
                if bg is not None:
                    bg.close()
                cur += 1
                prev_img = last_scene_img
                sp = scenes_plan[cur]
                bg, kind = make_bg(ctx, (media or [None] * len(scenes))[cur] if media else None, scenes[cur], cur, seed + cur)
                sp["background"] = kind
                used_bg.append(kind)
            sp, sc = scenes_plan[cur], scenes[cur]
            lt = t - sp["start"]
            img = bg.frame(lt, sp["end"] - sp["start"]) if isinstance(bg, ImageBG) else bg.frame(lt)
            sc.draw(img, lt)
            last_scene_img = img
            tr = sp["transition"]
            if lt < TRANS_DUR and prev_img is not None and tr != "none":
                p = out_cubic(lt / TRANS_DUR)
                if tr == "cut_flash":
                    img = Image.blend(img, white, 0.75 * (1 - p))
                elif tr == "zoom":
                    k = 1.18 - 0.18 * p
                    z = img.resize((int(W * k) // 2 * 2, int(H * k) // 2 * 2), Image.BILINEAR)
                    z = z.crop(((z.width - W) // 2, (z.height - H) // 2, (z.width - W) // 2 + W, (z.height - H) // 2 + H))
                    img = Image.blend(prev_img, z, clamp(p * 1.4))
                else:
                    canvas = Image.new("RGB", (W, H))
                    if tr == "slide_left":
                        off = int(W * p)
                        canvas.paste(prev_img, (-off, 0)); canvas.paste(img, (W - off, 0))
                    elif tr == "slide_right":
                        off = int(W * p)
                        canvas.paste(prev_img, (off, 0)); canvas.paste(img, (off - W, 0))
                    else:
                        off = int(H * p)
                        canvas.paste(prev_img, (0, -off)); canvas.paste(img, (0, H - off))
                    img = canvas
            else:
                img = img.copy()  # keep last_scene_img clean (no character / bar) for the next transition
            if char is not None:
                spr = char.sprite(int(mouth[fi]), chmod.blink_at(fi, FPS, seed), sc.expr(lt), sc.arm(lt))
                img.paste(spr, (ctx.char_xy[0], ctx.char_xy[1] - spr.height + chmod.bob(t, s)), spr)
            ImageDraw.Draw(img).rectangle([0, 0, int(W * (fi + 1) / n_frames), bar_h], fill=ctx.acc)
            if fi in want:
                img.save(want[fi], quality=92)
            if proc is not None:
                proc.stdin.write(img.tobytes())
    finally:
        if bg is not None:
            bg.close()
        if proc is not None:
            proc.stdin.close()
            err = proc.stderr.read().decode("utf-8", "replace")
            if proc.wait() != 0:
                raise RuntimeError("ffmpeg failed while encoding:\n" + err[-2500:])
    return {"frames": n_frames, "cues": cues, "caption_margin_v": ctx.caption_margin_v, "caption_size": ctx.caption_size,
            "scenes": [{"i": p["i"], "start": round(p["start"], 2), "end": round(p["end"], 2), "template": p["template"],
                        "transition": p["transition"], "background": p.get("background"),
                        "emoji": p["spec"].get("emoji")} for p in scenes_plan],
            "character": type(char).__name__ if char else None}
