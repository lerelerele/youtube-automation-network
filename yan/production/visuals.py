"""Scene cards rendered with Pillow: original, CPU-only, any orientation.

Each narration line gets one card 10% larger than the frame so FFmpeg can pan across it.
Frame 1080x1920 (Short) or 1920x1080 (long video). Layout: kicker on top, one huge figure/word,
a short line under it; the caption zone is left clear; in Shorts the right edge stays clear of
the player buttons. A background photo (Pexels / Pixabay / ComfyUI, see backgrounds.py) is
optional: it is darkened and tinted with the channel colours so the text always reads.
"""
from __future__ import annotations

import hashlib
import random
import re
import subprocess
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

SHORT = (1080, 1920)
LONG = (1920, 1080)
MARGIN = 1.1  # card = frame * MARGIN


def frame_for(kind: str) -> tuple[int, int]:
    return LONG if kind == "long" else SHORT


def card_size(frame) -> tuple[int, int]:
    return int(frame[0] * MARGIN) // 2 * 2, int(frame[1] * MARGIN) // 2 * 2


def _rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def _font(path: str, size: int):
    return ImageFont.truetype(path, size)


_FALLBACK = {"→": "»", "←": "«", "➜": "»", "▸": "›", "•": "·", "✓": "OK", "×": "x"}
_CMAPS: dict = {}


def _cmap(font_path):
    if font_path not in _CMAPS:
        from fontTools.ttLib import TTFont
        _CMAPS[font_path] = set(TTFont(font_path, fontNumber=0).getBestCmap())
    return _CMAPS[font_path]


def safe_text(text: str, font_path: str) -> str:
    """Replace characters the font cannot draw (verified: Poppins has no '→') instead of
    rendering tofu boxes. Uses fontTools when available, a fixed map otherwise."""
    try:
        cmap = _cmap(font_path)
        return "".join(c if ord(c) in cmap or c.isspace() else _FALLBACK.get(c, "") for c in text)
    except ImportError:
        return "".join(_FALLBACK.get(c, c) for c in text)


CJK = re.compile(r"[　-鿿가-힯＀-￯]")


CJK_TOKEN = re.compile(r"[A-Za-z0-9%+.,:/'’\-]+[，。！？、：；》」）]?\s?|\S[，。！？、：；》」）]?\s?")


def _tokens(text: str) -> list[str]:
    """Words for Latin scripts. For CJK (even mixed with Latin, e.g. 'AI 智能体'): one token per
    character, Latin runs kept whole, trailing punctuation and the original spaces kept inside tokens,
    so tokens are re-joined with '' and the text reads exactly as written."""
    if CJK.search(text):
        return CJK_TOKEN.findall(text.strip())
    return text.split()


def _fit(draw, text, font_path, max_w, start, min_size=40):
    size = start
    while size > min_size:
        f = _font(font_path, size)
        if draw.textbbox((0, 0), text, font=f)[2] <= max_w:
            return f
        size -= 4
    return _font(font_path, min_size)


def _wrap(draw, text, font, max_w):
    toks = _tokens(text)
    joiner = "" if CJK.search(text) else " "
    lines, cur = [], ""
    for w in toks:
        t = (cur + joiner + w) if cur else w.lstrip()
        if draw.textbbox((0, 0), t, font=font)[2] <= max_w or not cur:
            cur = t
        else:
            lines.append(cur.rstrip())
            cur = w.lstrip()
    if cur:
        lines.append(cur.rstrip())
    return lines


def background(style: dict, seed: int, size: tuple[int, int], photo: Path | None = None) -> Image.Image:
    W, H = size
    rnd = random.Random(seed)
    c1, c2 = _rgb(style.get("bg_top", "#0B1026")), _rgb(style.get("bg_bottom", "#1B2A6B"))
    grad = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(grad)
    for y in range(H):
        k = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(c1[i] + (c2[i] - c1[i]) * k) for i in range(3)))
    if photo and Path(photo).exists():
        ph = ImageOps.fit(Image.open(photo).convert("RGB"), (W, H), Image.LANCZOS)
        ph = ImageEnhance.Brightness(ph.filter(ImageFilter.GaussianBlur(2))).enhance(0.55)
        img = Image.blend(ph, grad, float(style.get("photo_tint", 0.45))).convert("RGBA")
    else:
        img = grad.convert("RGBA")
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    acc, sec = _rgb(style.get("accent", "#FFD60A")), _rgb(style.get("accent2", "#4CC9F0"))
    for i in range(5 if not photo else 2):
        r = rnd.randint(int(W * 0.2), int(W * 0.45))
        x, y = rnd.randint(-100, W + 100), rnd.randint(0, H)
        g.ellipse([x - r, y - r, x + r, y + r], fill=(acc if i % 2 else sec) + (rnd.randint(28, 55),))
    img = Image.alpha_composite(img, glow.filter(ImageFilter.GaussianBlur(120)))
    if not photo:
        grid = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grid)
        for x in range(0, W, 66):
            gd.line([(x, 0), (x, H)], fill=(255, 255, 255, 10))
        for y in range(0, H, 66):
            gd.line([(0, y), (W, y)], fill=(255, 255, 255, 10))
        img = Image.alpha_composite(img, grid)
    return img


def card(kind: str, big: str, small: str, kicker: str, style: dict, out: Path, seed: int, index: str = "",
         frame: tuple[int, int] = SHORT, photo: Path | None = None) -> Path:
    fb = style["font_bold"]
    big, small, kicker = (safe_text(x or "", fb) for x in (big, small, kicker))
    fw, fh = frame
    W, H = card_size(frame)
    ox, oy = (W - fw) // 2, (H - fh) // 2
    portrait = fh > fw
    s = fw / 1080 if portrait else fh / 1080          # type scale
    mx = int(90 * s) if portrait else int(140 * s)
    right_pad = int(60 * s) if portrait else 0        # Shorts buttons column
    safe_w = fw - 2 * mx - right_pad
    y_kick = oy + int(fh * (0.156 if portrait else 0.10))
    y_big = oy + int(fh * (0.323 if portrait else 0.27))

    img = background(style, seed, (W, H), photo)
    d = ImageDraw.Draw(img)
    acc, white = _rgb(style.get("accent", "#FFD60A")), (255, 255, 255)

    if kicker:
        f = _fit(d, kicker.upper(), fb, safe_w - int(170 * s), int(62 * s), int(34 * s))
        tw = d.textbbox((0, 0), kicker.upper(), font=f)[2]
        x0 = ox + mx
        d.rounded_rectangle([x0 - 26 * s, y_kick - 18 * s, x0 + tw + 26 * s, y_kick + f.size + 30 * s],
                            radius=int(28 * s), fill=acc + (255,))
        d.text((x0, y_kick), kicker.upper(), font=f, fill=(15, 15, 25))
    yb = y_big
    if big:
        start = int((300 if len(big) <= 6 else 190) * s)
        f = _fit(d, big, fb, safe_w, start, int(90 * s))
        for ln in _wrap(d, big, f, safe_w)[:2]:
            bb = d.textbbox((0, 0), ln, font=f)
            x = ox + mx + (safe_w - bb[2]) / 2
            d.text((x + 8 * s, yb + 10 * s), ln, font=f, fill=(0, 0, 0, 120))
            d.text((x, yb), ln, font=f, fill=acc if kind in ("stat", "compare") else white)
            yb += bb[3] + 10 * s
    if small:
        f = _font(fb, int(64 * s))
        yb += 40 * s
        for ln in _wrap(d, small, f, safe_w)[:3]:
            bb = d.textbbox((0, 0), ln, font=f)
            d.text((ox + mx + (safe_w - bb[2]) / 2, yb), ln, font=f, fill=white)
            yb += bb[3] + 14 * s
    if index:
        f = _font(fb, int(46 * s))
        tw = d.textbbox((0, 0), index, font=f)[2]
        d.text((ox + fw - mx - right_pad - tw, y_kick + 12 * s), index, font=f, fill=white)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, quality=95)
    return out


def _crop_frame(path: Path, frame) -> Image.Image:
    im = Image.open(path)
    W, H = im.size
    ox, oy = (W - frame[0]) // 2, (H - frame[1]) // 2
    return im.crop((ox, oy, ox + frame[0], oy + frame[1]))


def cover(title_text: str, style: dict, out: Path, frame=SHORT, photo: Path | None = None) -> Path:
    """Cover frame in the video's own orientation."""
    tmp = card("statement", title_text, "", style.get("channel_badge", ""), style, out.with_suffix(".tmp.jpg"), 7,
               frame=frame, photo=photo)
    _crop_frame(tmp, frame).save(out, quality=92)
    tmp.unlink()
    return out


def _thumb_words(text: str) -> set[str]:
    folded = unicodedata.normalize("NFKD", (text or "").lower())
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    stop = {"para", "desde", "entre", "sobre", "hacia", "cuando", "donde", "como", "este", "esta",
            "estos", "estas", "tras", "pero", "porque", "todo", "toda", "they", "with", "from", "that",
            "this", "what", "when", "into", "your", "the", "and", "for"}
    return {w for w in re.findall(r"[a-z0-9]+", folded) if len(w) > 2 and w not in stop}


def best_thumbnail_photo(media: list[dict], specs: list[dict], script: dict,
                         cache_dir: Path | None = None) -> Path | None:
    """Choose a relevant still, extracting one from the best matching clip if needed."""
    return best_thumbnail_pick(media, specs, script, cache_dir)[0]


def best_thumbnail_pick(media: list[dict], specs: list[dict], script: dict,
                        cache_dir: Path | None = None) -> tuple[Path | None, int | None]:
    """(still, scene index it comes from) for the thumbnail; (None, None) if there is none."""
    thumb_words = _thumb_words(script.get("thumbnail_text", ""))
    title_words = _thumb_words(script.get("title", ""))
    hook_words = _thumb_words(script.get("hook", ""))
    narration = script.get("narration") or []
    candidates = []
    for i, item in enumerate(media or []):
        if not isinstance(item, dict):
            continue
        raw = item.get("still") or item.get("path")
        if not raw:
            continue
        path = Path(raw)
        if not path.is_file():
            continue
        is_video = path.suffix.lower() in {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
        if not is_video and path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
            continue
        spec = specs[i] if i < len(specs) else {}
        scene_text = " ".join(str(spec.get(k) or "") for k in ("query", "big", "small", "kicker"))
        if i < len(narration):
            scene_text += " " + str(narration[i])
        scene_words = _thumb_words(scene_text)
        score = 4 * len(thumb_words & scene_words) + 2 * len(title_words & scene_words)
        score += len(hook_words & scene_words)
        # A generated still often has a stronger, cleaner subject than a stock frame.
        if item.get("provider") == "ownart":
            score += 0.25
        candidates.append((score, -i, path, is_video))
    for _, neg_i, path, is_video in sorted(candidates, reverse=True):
        if not is_video:
            return path, -neg_i
        if cache_dir is None:
            continue
        try:
            stat = path.stat()
            key = hashlib.sha256(f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode()).hexdigest()[:16]
            still = cache_dir / f"{key}.jpg"
            if still.exists() and still.stat().st_size:
                return still, -neg_i
            cache_dir.mkdir(parents=True, exist_ok=True)
            for at in ("1.0", "0.1"):
                try:
                    subprocess.run(["ffmpeg", "-y", "-ss", at, "-i", str(path), "-frames:v", "1", "-q:v", "2",
                                    str(still)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
                    if still.exists() and still.stat().st_size:
                        return still, -neg_i
                except (OSError, subprocess.SubprocessError):
                    still.unlink(missing_ok=True)
        except OSError:
            continue
    return None, None


THUMB_FONTS = ("C:/Windows/Fonts/impact.ttf",)   # heavy condensed face, closest to the owner's references
THUMB_HIGHLIGHT = "#FFE11A"                        # yellow key line, as in Downloads/miniaturas (06-12-2026)
THUMB_BADGE = "#E3161B"                            # red brand/kicker pill


def _thumb_font(style: dict, text: str) -> str:
    """style["thumb_font"] > Impact (Windows) > the channel's bold font. CJK text or missing glyphs
    keep the channel font so nothing is dropped."""
    fb = style["font_bold"]
    if CJK.search(text or ""):
        return fb
    for cand in ([style["thumb_font"]] if style.get("thumb_font") else []) + list(THUMB_FONTS):
        if cand and Path(cand).is_file():
            try:
                cmap = _cmap(cand)
            except Exception:
                continue
            if all(ord(c) in cmap or c.isspace() for c in text):
                return cand
    return fb


def _thumb_base(style: dict, size: tuple[int, int], photo: Path | None,
                centering: tuple[float, float] = (0.6, 0.5)) -> Image.Image:
    """Full-bleed story image, graded like the references: punchy contrast/saturation, sharp, vignette."""
    W, H = size
    if photo and Path(photo).is_file():
        img = ImageOps.fit(Image.open(photo).convert("RGB"), (W, H), Image.LANCZOS, centering=centering)
        img = ImageEnhance.Contrast(img).enhance(1.18)
        img = ImageEnhance.Color(img).enhance(1.28)
        img = img.filter(ImageFilter.UnsharpMask(radius=2, percent=70, threshold=2))
    else:
        img = background(style, 11, (W, H)).convert("RGB")
    # radial vignette: darker corners pull the eye to the centre subject and frame the text
    mask = Image.new("L", (W // 8, H // 8), 0)
    md = ImageDraw.Draw(mask)
    mw, mh = mask.size
    for i in range(24):
        k = i / 24
        md.ellipse((-mw * 0.35 + mw * 0.3 * k, -mh * 0.35 + mh * 0.3 * k,
                    mw * 1.35 - mw * 0.3 * k, mh * 1.35 - mh * 0.3 * k), fill=int(255 * k))
    mask = mask.resize((W, H), Image.BILINEAR).filter(ImageFilter.GaussianBlur(max(W, H) // 40))
    dark = Image.new("RGB", (W, H), (0, 0, 0))
    return Image.composite(img, Image.blend(img, dark, 0.55), mask)


def _thumbnail_lines(draw: ImageDraw.ImageDraw, text: str, font_path: str, max_w: int,
                     max_h: int | None = None, top: int = 230, bottom: int = 70):
    """(font, lines): each way of splitting the headline into 1-3 lines gets the largest size that fits
    max_w x max_h; the biggest wins. Two lines get a bonus (white line + yellow key line, as in the
    references), three lines a penalty; ties go to the more balanced split."""
    words = _tokens(text)
    if not words:
        return _font(font_path, 160), []
    sep = "" if CJK.search(text) else " "     # CJK tokens already carry their own spacing
    splits = [[sep.join(words)]] + [[sep.join(words[:i]), sep.join(words[i:])] for i in range(1, len(words))]
    if len(words) >= 3:
        splits += [[sep.join(words[:i]), sep.join(words[i:j]), sep.join(words[j:])]
                   for i in range(1, len(words) - 1) for j in range(i + 1, len(words))]
    best = None
    for lines in splits:
        for size in range(top, bottom - 1, -6):
            f = _font(font_path, size)
            ws = [draw.textbbox((0, 0), ln, font=f, stroke_width=max(4, size // 13))[2] for ln in lines]
            hs = sum(draw.textbbox((0, 0), ln, font=f)[3] - draw.textbbox((0, 0), ln, font=f)[1] for ln in lines)
            hs += int(size * 0.08) * (len(lines) - 1)
            if max(ws) <= max_w and (max_h is None or hs <= max_h):
                score = size * {1: 1.0, 2: 1.25, 3: 0.85}[len(lines)]
                key = (score, -(max(ws) - min(ws)))
                if best is None or key > best[0]:
                    best = (key, size, lines)
                break
    if best:
        return _font(font_path, best[1]), best[2]
    f = _font(font_path, bottom)
    return f, _wrap(draw, text, f, max_w)[:3]


def _draw_headline(img: Image.Image, lines: list[str], f, x0: int, y: int, W: int, align: str,
                   hi: tuple, gap: int) -> int:
    """White lines + the last line in the highlight colour; thick black outline and a hard drop shadow."""
    d = ImageDraw.Draw(img)
    sw = max(4, f.size // 13)
    for i, line in enumerate(lines):
        bb = d.textbbox((0, 0), line, font=f, stroke_width=sw)
        x = x0 if align == "left" else (W - (bb[2] - bb[0])) / 2
        color = hi if (i == len(lines) - 1) else (255, 255, 255)
        off = max(4, f.size // 18)
        d.text((x + off, y + off - bb[1]), line, font=f, fill=(0, 0, 0), stroke_width=sw, stroke_fill=(0, 0, 0))
        d.text((x, y - bb[1]), line, font=f, fill=color, stroke_width=sw, stroke_fill=(0, 0, 0))
        y += (bb[3] - bb[1]) + gap
    return y


def _draw_badge(img: Image.Image, badge: str, font_path: str, x: int, y: int, size: int, color: tuple) -> None:
    if not badge:
        return
    d = ImageDraw.Draw(img)
    f = _font(font_path, size)
    bb = d.textbbox((0, 0), badge, font=f)
    pad_x, pad_y = int(size * 0.45), int(size * 0.22)
    d.rounded_rectangle((x + 4, y + 5, x + bb[2] - bb[0] + 2 * pad_x + 4, y + bb[3] - bb[1] + 2 * pad_y + 5),
                        radius=size // 3, fill=(0, 0, 0, 160))
    d.rounded_rectangle((x, y, x + bb[2] - bb[0] + 2 * pad_x, y + bb[3] - bb[1] + 2 * pad_y),
                        radius=size // 3, fill=color + (255,))
    d.text((x + pad_x - bb[0], y + pad_y - bb[1]), badge, font=f, fill=(255, 255, 255))


def _gradient(img: Image.Image, axis: str, stops: list[tuple[float, int]]) -> Image.Image:
    """Dark overlay whose alpha is linearly interpolated between (position 0..1, alpha) stops."""
    W, H = img.size
    n = W if axis == "x" else H
    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    for p in range(n):
        t = p / max(1, n - 1)
        a = stops[-1][1]
        for (t0, a0), (t1, a1) in zip(stops, stops[1:]):
            if t0 <= t <= t1:
                a = int(a0 + (a1 - a0) * (t - t0) / max(1e-6, t1 - t0))
                break
        sd.line((p, 0, p, H) if axis == "x" else (0, p, W, p), fill=(4, 6, 12, a))
    return Image.alpha_composite(img, shade)


def _label(text: str, font_path: str, size: int, max_w: int, bg: tuple, fg: tuple,
           angle: float = 0.0, min_size: int = 20) -> Image.Image | None:
    """A rounded label (the red pill under the headline, or the tilted «¡HISTÓRICO!» tag) as an RGBA
    image with a hard shadow; the font shrinks until it fits max_w. None if there is nothing to draw."""
    text = (text or "").strip()
    if not text:
        return None
    probe = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    for sz in range(size, min_size - 1, -2):
        f = _font(font_path, sz)
        bb = probe.textbbox((0, 0), text, font=f)
        pad_x, pad_y = int(sz * 0.42), int(sz * 0.20)
        w, h = bb[2] - bb[0] + 2 * pad_x, bb[3] - bb[1] + 2 * pad_y
        if w <= max_w or sz == min_size:
            break
    sh = max(4, sz // 9)
    im = Image.new("RGBA", (w + sh, h + sh), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((sh, sh, w + sh - 1, h + sh - 1), radius=max(6, sz // 4), fill=(0, 0, 0, 200))
    d.rounded_rectangle((0, 0, w - 1, h - 1), radius=max(6, sz // 4), fill=bg + (255,))
    d.text((pad_x - bb[0], pad_y - bb[1]), text, font=f, fill=fg)
    return im.rotate(angle, resample=Image.BICUBIC, expand=True) if angle else im


def _block_height(d: ImageDraw.ImageDraw, lines: list[str], f, gap: int) -> int:
    """Height _draw_headline really uses (outline and shadow included)."""
    sw = max(4, f.size // 13)
    boxes = [d.textbbox((0, 0), ln, font=f, stroke_width=sw) for ln in lines]
    return sum(b[3] - b[1] for b in boxes) + gap * max(0, len(lines) - 1) + max(4, f.size // 18)


def _thumb_extras(style: dict, sub: str, tag: str, W: int, max_w: int, sub_size: int, tag_size: int):
    """(sub label, tag label) images; texts are upper-cased and checked against the font's glyphs."""
    red = _rgb(style.get("thumb_badge_color") or THUMB_BADGE)
    hi = _rgb(style.get("thumb_highlight") or THUMB_HIGHLIGHT)
    sub = (sub or "").strip().upper()
    tag = (tag or "").strip().upper()
    fs, ft = _thumb_font(style, sub), _thumb_font(style, tag)
    sub_im = _label(safe_text(sub, fs), fs, sub_size, max_w, red, (255, 255, 255)) if sub else None
    tag_im = _label(safe_text(tag, ft), ft, tag_size, int(W * 0.5), red, hi, angle=6) if tag else None
    return sub_im, tag_im


def thumbnail(text: str, style: dict, out: Path, photo: Path | None = None, sub: str = "", tag: str = "") -> Path:
    """1280x720 thumbnail for NEW long videos, modelled on the owner's references (Downloads/miniaturas,
    06-12-2026): full-bleed vivid image, 1-3 huge condensed uppercase lines (white, last line yellow) with a
    thick black outline, small red channel pill. Optional `sub` = red label under the headline («DE LAS CUEVAS
    AL ADN») and `tag` = tilted red/yellow label above it («¡HISTÓRICO!»). style["thumb_layout"]
    (content/variety.py) only moves the text block: left (photo subject on the right), center, band (bottom).
    style["thumb_font"], ["thumb_highlight"] and ["thumb_badge_color"] override font and colours. JPEG < 2 MB."""
    raw = (text or "").strip().upper()
    fp = _thumb_font(style, raw)
    text = safe_text(raw, fp)
    layout = style.get("thumb_layout", "left")
    W, H = 1280, 720
    img = _thumb_base(style, (W, H), photo, (0.62, 0.45) if layout == "left" else (0.5, 0.45)).convert("RGBA")
    if layout == "band":
        img = _gradient(img, "y", [(0, 0), (0.40, 0), (1, 210)])
    elif layout == "center":
        img = _gradient(img, "y", [(0, 40), (0.5, 90), (1, 40)])
    else:
        img = _gradient(img, "x", [(0, 185), (0.42, 150), (0.66, 0), (1, 0)])
    d = ImageDraw.Draw(img)
    hi = _rgb(style.get("thumb_highlight") or THUMB_HIGHLIGHT)
    max_w = int(W * (0.60 if layout == "left" else 0.92))
    sub_im, tag_im = _thumb_extras(style, sub, tag, W, max_w, 44, 40)
    extra_h = (sub_im.height + 14 if sub_im else 0) + (tag_im.height + 8 if tag_im else 0)
    max_h = int(H * (0.62 if layout == "left" else 0.58)) - extra_h
    f, lines = _thumbnail_lines(d, text, fp, max_w, max(120, max_h), top=230, bottom=72)
    gap = int(f.size * 0.08)
    total = _block_height(d, lines, f, gap) + extra_h
    if layout == "band":
        y, x0, align = H - total - 40, 52, "left"
    elif layout == "center":
        y, x0, align = (H - total) // 2 + 20, 0, "center"
    else:
        y, x0, align = max(100, (H - total) // 2 + 30), 52, "left"
    if tag_im:
        tx = x0 - 6 if align == "left" else (W - tag_im.width) // 2
        img.alpha_composite(tag_im, (int(tx), int(y)))
        y += tag_im.height + 8
    y = _draw_headline(img, lines, f, x0, y, W, align, hi, gap)
    if sub_im:
        sx = x0 if align == "left" else (W - sub_im.width) // 2
        img.alpha_composite(sub_im, (int(sx), int(y - gap + 14)))
    badge = safe_text(style.get("channel_badge", ""), style["font_bold"]).upper().strip()
    _draw_badge(img, badge, style["font_bold"], 40, 34, 30, _rgb(style.get("thumb_badge_color") or THUMB_BADGE))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, quality=92, optimize=True)
    return out


def short_thumbnail(text: str, style: dict, out: Path, photo: Path | None = None, sub: str = "", tag: str = "") -> Path:
    """1080x1920 (9:16) thumbnail for NEW Shorts, same look as the long one (tag, headline, red sub label).
    The text block sits in the upper part (from ~9 % to ~48 % of the height): the Shorts shelf and player
    print the title and buttons over the bottom, so the lower half is left to the image subject."""
    raw = (text or "").strip().upper()
    fp = _thumb_font(style, raw)
    text = safe_text(raw, fp)
    W, H = SHORT
    img = _thumb_base(style, (W, H), photo, (0.5, 0.55)).convert("RGBA")
    img = _gradient(img, "y", [(0, 200), (0.42, 150), (0.58, 0), (0.82, 0), (1, 120)])
    d = ImageDraw.Draw(img)
    hi = _rgb(style.get("thumb_highlight") or THUMB_HIGHLIGHT)
    sub_im, tag_im = _thumb_extras(style, sub, tag, W, int(W * 0.90), 88, 92)
    extra_h = (sub_im.height + 24 if sub_im else 0) + (tag_im.height + 12 if tag_im else 0)
    f, lines = _thumbnail_lines(d, text, fp, int(W * 0.90), max(260, int(H * 0.34) - extra_h), top=300, bottom=110)
    gap = int(f.size * 0.08)
    y = int(H * 0.10)
    if tag_im:
        img.alpha_composite(tag_im, ((W - tag_im.width) // 2, y))
        y += tag_im.height + 12
    y = _draw_headline(img, lines, f, 0, y, W, "center", hi, gap)
    if sub_im:
        img.alpha_composite(sub_im, ((W - sub_im.width) // 2, int(y - gap + 24)))
    badge = safe_text(style.get("channel_badge", ""), style["font_bold"]).upper().strip()
    _draw_badge(img, badge, style["font_bold"], 60, 70, 52, _rgb(style.get("thumb_badge_color") or THUMB_BADGE))
    out.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(out, quality=92, optimize=True)
    return out


def pan_dir(i: int) -> tuple[str, str]:
    """Alternate Ken-Burns directions: ffmpeg crop x/y expressions (D = segment duration)."""
    dirs = [("(iw-ow)*t/D", "(ih-oh)/2"), ("(iw-ow)*(1-t/D)", "(ih-oh)/2"),
            ("(iw-ow)/2", "(ih-oh)*t/D"), ("(iw-ow)/2", "(ih-oh)*(1-t/D)")]
    return dirs[i % len(dirs)]
