"""Word-timed subtitles without speech recognition.

Each narration line is synthesized separately, so its start/end are exact. Inside a line,
word times are distributed by character length with extra weight after punctuation. That is
accurate to roughly ±120 ms for TTS speech, good enough for 2-4 word captions. If
faster-whisper is installed, `align_with_whisper` refines word times from the audio itself.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Word:
    text: str
    start: float
    end: float


def _is_cjk(t: str) -> bool:
    from .visuals import CJK
    return bool(CJK.search(t))


def distribute(line: str, start: float, end: float) -> list[Word]:
    from .visuals import _tokens
    toks = _tokens(line)
    if not toks:
        return []
    weights = []
    for t in toks:
        w = len(re.sub(r"[^\w%$€]", "", t)) + 1.5
        if re.search(r"[,;:]$", t):
            w += 2.5
        elif re.search(r"[.!?…]$", t):
            w += 4
        weights.append(w)
    total = sum(weights)
    out, t0 = [], start
    for tok, w in zip(toks, weights):
        t1 = t0 + (end - start) * w / total
        out.append(Word(tok, t0, t1))
        t0 = t1
    return out


def group(words: list[Word], max_words: int = 3, max_chars: int = 14) -> list[list[Word]]:
    if words and _is_cjk("".join(w.text for w in words[:5])):
        max_words, max_chars = 10, 16  # CJK: one token per character (+1 counted each), ~8 chars per caption
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or sum(len(x.text) + 1 for x in cur) + len(w.text) > max_chars):
            groups.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.!?,;:，。！？；：]$", w.text):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def _ts(t: float) -> str:
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _esc(t: str) -> str:
    return t.replace("\\", "\\\\").replace("{", "(").replace("}", ")")


def _join(ws) -> str:
    return ("".join(ws) if _is_cjk("".join(ws)) else " ".join(ws)).strip()


def align(line: str, asr_words: list[dict], start: float, end: float, lang: str, lexicon: dict | None = None) -> list[Word] | None:
    """Exact word times from the speech recogniser. Display tokens ("369%") and recognised words are both
    expanded to their spoken form, matched as sequences, and each display token takes the time span of the
    words it matched. Returns None when too little matched (caller falls back to distribute())."""
    import difflib
    from .tts.normalize import comparable
    from .visuals import _tokens
    toks = _tokens(line)
    exp, owner = [], []
    for i, tk in enumerate(toks):
        for w in comparable(tk, lang, lexicon) or ["_"]:
            exp.append(w)
            owner.append(i)
    heard, times = [], []
    for w in asr_words:
        parts = comparable(w["w"], lang, lexicon)
        for j, pz in enumerate(parts):
            d = (w["end"] - w["start"]) / len(parts)
            heard.append(pz)
            times.append((w["start"] + j * d, w["start"] + (j + 1) * d))
    if not exp or not heard:
        return None
    t0, t1 = [None] * len(toks), [None] * len(toks)

    def put(i, a, b):
        t0[i] = a if t0[i] is None else min(t0[i], a)
        t1[i] = b if t1[i] is None else max(t1[i], b)
    matched = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, exp, heard, autojunk=False).get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                put(owner[i1 + k], *times[j1 + k])
                matched += 1
        elif tag == "replace":
            for k in range(i1, i2):
                put(owner[k], *times[j1 + (k - i1) * (j2 - j1) // (i2 - i1)])
    if matched / len(exp) < 0.5:
        return None
    dur = end - start
    known = [(-1, 0.0)] + [(i, t0[i]) for i in range(len(toks)) if t0[i] is not None] + [(len(toks), dur)]
    starts = [0.0] * len(toks)
    for (ia, ta), (ib, tb) in zip(known, known[1:]):  # interpolate tokens the recogniser missed
        for i in range(max(ia, 0), ib):
            starts[i] = ta + (tb - ta) * (i - ia) / (ib - ia) if t0[i] is None else t0[i]
    for i in range(1, len(starts)):
        starts[i] = max(starts[i], starts[i - 1] + 0.04)
    out = []
    for i, tk in enumerate(toks):
        e = starts[i + 1] if i + 1 < len(toks) else max(dur, starts[i] + 0.08)
        out.append(Word(tk, start + min(starts[i], dur), start + min(e, dur + 0.05)))
    return out


def build_ass(words: list[Word], style: dict, uppercase: bool = True, frame=(1080, 1920)) -> str:
    """style["subtitle_style"] (chosen per video by content/variety.py, default "pop"):
    pop   the spoken word grows in the accent colour (original look)
    box   the spoken word gets an accent box behind it, no scaling
    clean no outline box, softer shadow; the spoken word only changes colour"""
    kind = style.get("subtitle_style", "pop")
    font = style.get("font_name", "Poppins")
    size = int(style.get("subtitle_size", 96))
    base = _ass_color(style.get("subtitle_color", "#FFFFFF"))
    hi = _ass_color(style.get("accent", "#FFD60A"))
    outline = _ass_color("#0A0C18")
    margin_v = int(style.get("subtitle_margin_v", 560))
    ol = max(5, int(size * 0.085))
    shadow = 4
    if kind == "clean":
        ol, shadow = max(3, int(size * 0.05)), 6
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {frame[0]}
PlayResY: {frame[1]}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{base},{base},{outline},&H96000000,-1,0,0,0,100,100,0,0,1,{ol},{shadow},2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    ev = []
    for g in group(words):
        for i, w in enumerate(g):
            end = g[i + 1].start if i + 1 < len(g) else w.end
            parts = []
            for k, x in enumerate(g):
                t = _esc(x.text.upper() if uppercase else x.text)
                sp = " " if t.endswith(" ") else ""
                t = t.rstrip()
                if k != i:
                    parts.append(t + sp)
                elif kind == "box":     # marker look: thick accent outline, dark letters
                    parts.append("{\\3c" + hi + "\\c" + outline + "\\bord" + str(max(8, ol + 4)) + "\\shad0}" + t
                                 + "{\\r}" + sp)
                elif kind == "clean":
                    parts.append("{\\c" + hi + "}" + t + "{\\r}" + sp)
                else:
                    # the spoken word pops (scale overshoot) in the accent colour, then settles
                    parts.append("{\\c" + hi + "\\fscx122\\fscy122\\t(0,110,\\fscx108\\fscy108)}" + t + "{\\r}" + sp)
            pop = "{\\fad(30,0)}" if i == 0 else ""
            ev.append(f"Dialogue: 0,{_ts(w.start)},{_ts(end)},Cap,,0,0,0,,{pop}{_join(parts)}")
    return head + "\n".join(ev) + "\n"


def build_srt(words: list[Word]) -> str:
    def ts(t):
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    out = []
    for i, g in enumerate(group(words, 5, 32), 1):
        out.append(f"{i}\n{ts(g[0].start)} --> {ts(g[-1].end)}\n{_join([w.text for w in g])}\n")
    return "\n".join(out)


def align_with_whisper(audio_path: str, lang: str, model: str = "small") -> list[Word] | None:
    """Optional refinement (pip install faster-whisper; model downloads on first use)."""
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    m = WhisperModel(model, device="auto", compute_type="int8")
    segs, _ = m.transcribe(audio_path, language=lang, word_timestamps=True)
    return [Word(w.word.strip(), w.start, w.end) for s in segs for w in (s.words or [])]
