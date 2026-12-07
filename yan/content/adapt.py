"""Reuse an approved script instead of researching from zero.

localize(): the same video for another channel/language. Structure, facts and source URLs are
            kept; the language, tone and audience change. The target channel's fact gate runs again,
            so a translation that drops or alters a figure is rejected.
derive_shorts(): Shorts cut from a long video's script (the yt-shorts method: a span that stands
            on its own, has a turn, ends on a line) with a NEW first line each.
chapters(): YouTube chapters from the script's sections and the real narration timings, validated
            with the rules yt-chapters/chapters.py enforces (00:00 first, >=3 entries, >=10 s each).
"""
from __future__ import annotations

import json

from .llm import LLM, extract_json
from .script import LANG_NAME, SYSTEM, finalize

KEEP = ("claims",)
TRANSLATE_KEYS = ("hooks", "beats", "cta", "loop_line", "titles", "thumbnail_text", "thumbnail_sub", "description", "tags",
                  "hashtags")

LOCALIZE = """Adapt this YouTube script for another channel. Do NOT translate word by word: write it as a native
{lang_name} creator would say it to this audience: {audience}. Tone: {tone}. Never use: {banned}.
Keep EXACTLY the same facts and figures. Keep every "source_url" unchanged. Translate the "text" of each claim.
Keep the same JSON structure and keys; translate hooks, beats (voice, on_screen, visual.big/small; keep
visual.query in English), cta, loop_line, titles, thumbnail_text, description, tags, hashtags (first one #shorts
for Shorts). Return JSON only.

SCRIPT:
{script}"""

DERIVE = """Below is the script of a long YouTube video with its sourced claims. Find {n} Shorts inside it.
Each Short must stand on its own without the long video, contain a turn (a claim, then what complicates or
proves it) and end on a line, not a trail-off. For each, write a NEW opening hook set (5 hooks) because the
long video's lines assume context the Short viewer does not have. Use ONLY facts from the claims.
Language: {lang_name}. 30-55 seconds each.
Return JSON: {{"shorts": [ {{ same keys as a Short script: hooks, beats (4-6, each with voice, on_screen,
visual{{type,big,small,query}}), cta, loop_line, titles, thumbnail_text, description, tags, hashtags, claims }} ]}}

LONG SCRIPT:
{script}"""


def _strip(s: dict) -> dict:
    return {k: s[k] for k in TRANSLATE_KEYS + KEEP if k in s}


def localize(script: dict, target_channel, signals: list[dict], llm: LLM) -> dict:
    p = LOCALIZE.format(lang_name=LANG_NAME.get(target_channel.language, target_channel.language),
                        audience=target_channel.get("channel", "audience", ""),
                        tone=target_channel.get("style", "tone", ""),
                        banned=", ".join(target_channel.get("style", "banned_words", [])),
                        script=json.dumps(_strip(script), ensure_ascii=False, indent=1))
    out = extract_json(llm.complete(p, SYSTEM))
    src_urls = {c["source_url"] for c in script["claims"]}
    if {c.get("source_url") for c in out.get("claims", [])} - src_urls:
        raise ValueError("localized script cites sources that were not in the original")
    return finalize(out, target_channel, signals)


def derive_shorts(long_script: dict, short_channel, signals: list[dict], llm: LLM, n: int = 3) -> list[dict]:
    p = DERIVE.format(n=n, lang_name=LANG_NAME.get(short_channel.language, short_channel.language),
                      script=json.dumps(_strip(long_script), ensure_ascii=False, indent=1))
    raw = extract_json(llm.complete(p, SYSTEM)).get("shorts", [])
    good, errors = [], []
    for s in raw:
        try:
            good.append(finalize(s, short_channel, signals))
        except ValueError as e:
            errors.append(str(e))
    if not good:
        raise ValueError(f"no derived Short passed validation: {errors}")
    return good


MIN_CHAPTER = 10.0


def mmss(t: float) -> str:
    t = int(t)
    h, m, s = t // 3600, (t % 3600) // 60, t % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def chapters(script: dict, lines: list[dict], total: float) -> dict:
    """lines = tts lines with start/end, aligned with script['narration'] (hook, beats..., cta, loop)."""
    marks = [(0.0, script.get("intro_chapter", "Intro"))]
    for i, b in enumerate(script["beats"]):
        if b.get("chapter"):
            t = lines[i + 1]["start"]  # +1: line 0 is the hook
            if t - marks[-1][0] >= MIN_CHAPTER:
                marks.append((t, b["chapter"]))
            else:  # too close to the previous mark: that section takes this title
                marks[-1] = (marks[-1][0], b["chapter"])
    ends = [m[0] for m in marks[1:]] + [total]
    ch = [{"start": round(t, 2), "label": mmss(t), "title": title, "seconds": round(e - t, 2)}
          for (t, title), e in zip(marks, ends)]
    from .budget import min_chapters
    need = min_chapters(total)
    valid = len(ch) >= need and ch[0]["start"] == 0 and all(c["seconds"] >= MIN_CHAPTER for c in ch)
    if not valid and total >= need * MIN_CHAPTER:
        ch = _fit_chapters(script, lines, total, need=need)
        valid = len(ch) >= need and ch[0]["start"] == 0 and all(c["seconds"] >= MIN_CHAPTER for c in ch)
    return {"valid": valid, "chapters": ch, "block": "\n".join(f"{c['label']} {c['title']}" for c in ch)}


def _fit_chapters(script: dict, lines: list[dict], total: float, need: int = 3) -> list[dict]:
    """Build at least `need` YouTube chapters (>=10 s, 00:00 first) by snapping to beat starts."""
    labels = []
    for i, b in enumerate(script.get("beats") or []):
        title = (b.get("chapter") or b.get("on_screen") or " ".join((b.get("voice") or "").split()[:4])).strip()
        labels.append((i + 1, title or f"Parte {i + 1}"))  # +1: line 0 is the hook
    if not labels:
        labels = [(0, script.get("intro_chapter") or script.get("title") or "Inicio")]
    n = max(need, min(len(labels), int(total // MIN_CHAPTER)))
    starts = [0.0] + [float(ln["start"]) for ln in lines[1:]]
    used = [0.0]
    titles = [script.get("intro_chapter") or (labels[0][1] if labels else "Inicio")]
    for k in range(1, n):
        target = total * k / n
        cand = [t for t in starts if t >= used[-1] + MIN_CHAPTER and t <= total - MIN_CHAPTER * (n - k)]
        if not cand:
            break
        t = min(cand, key=lambda x: abs(x - target))
        # title of the beat that starts at/after t
        lab = next((name for idx, name in labels if starts[idx] >= t - 0.05), labels[min(k, len(labels) - 1)][1])
        used.append(t)
        titles.append(lab)
    if len(used) < need and total >= need * MIN_CHAPTER:
        # even spacing if beats are too clumped
        used = [round(total * i / need, 2) for i in range(need)]
        titles = (titles + [f"Parte {i}" for i in range(1, need + 1)])[:need]
    elif len(used) < 3:
        used = [round(total * i / 3, 2) for i in range(3)]
        titles = (titles + [f"Parte {i}" for i in range(1, 4)])[:3]
    ends = used[1:] + [total]
    return [{"start": round(t, 2), "label": mmss(t), "title": title, "seconds": round(e - t, 2)}
            for t, title, e in zip(used, titles, ends)]
