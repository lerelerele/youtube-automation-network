"""Anti-template controls: every channel rotates script formats, hook styles, section order, length and
closing, and every video gets its own visual variant (caption style, transitions, thumbnail layout)
inside the channel identity. Similar or impersonal drafts are retained for review, but held out of
automatic publishing. These controls reduce repetition; they do not certify YPP eligibility.

channel.toml (all optional; defaults shown):
    [variety]
    enabled = true
    formats = ["noticia", "comparativa", "nadie_cuenta", "ranking", "por_que", "opinion"]
    avoid_last = 2                 # a format used in the last N videos of the channel is not repeated
    similarity_max = 0.25          # word 3-gram overlap with any of the last `compare_last` scripts
    compare_last = 30
    require_opinion = true         # one line with a personal take / context (rewrites; see hold_without_opinion)
    hold_without_opinion = false   # true: a script still without it is held for review instead of a warning
    max_template_share = 0.70      # higher concentration of one scene template requires review
    subtitle_styles = ["pop", "box", "clean"]
    thumb_layouts = ["center", "left", "band"]
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import unicodedata
from pathlib import Path

FORMATS = {
    "noticia": "NEWS: what happened, who is involved, the key figure, and why it matters now.",
    "comparativa": "COMPARISON: set the subject against a rival, a previous version or an alternative that appears in "
                   "the evidence; finish with who comes out ahead and for whom.",
    "nadie_cuenta": "WHAT NOBODY TELLS YOU: open with the overlooked detail in the evidence, then the context that "
                    "makes it matter.",
    "ranking": "RANKING: 3-4 points from the evidence, ordered from least to most surprising; say the position "
               "of each one.",
    "por_que": "EXPLAINER 'WHY': start from a 'why...?' question and answer it step by step with the evidence.",
    "opinion": "OPINION: give the facts briefly, then a clear, reasoned personal take (said as an opinion) and the "
               "strongest counter-argument.",
}
HOOK_STYLES = ["question", "statistic", "contradiction", "'you are doing X wrong'", "consequence", "bold claim",
               "mini-story in one sentence"]
ORDERS = ["chronological", "most surprising fact first, then context", "problem -> cause -> consequence",
          "claim -> evidence -> counterpoint", "zoom out: detail first, big picture at the end"]
CLOSINGS = ["a direct question to the viewer about their own case", "a practical takeaway the viewer can use",
            "what to watch for next (only what the evidence supports)", "a one-line personal verdict",
            "an open prediction, clearly said as a guess"]
SUBTITLE_STYLES = ["pop", "box", "clean"]
THUMB_LAYOUTS = ["center", "left", "band"]
TRANSITIONS = ["cut_flash", "slide_left", "zoom", "slide_up", "slide_right"]

OPINION_MARKERS = {
    "es": r"\b(creo|para m[ií]|en mi opini[oó]n|me parece|ojo|personalmente|a mi juicio|yo (lo )?(veo|apostar[ií]a|esperar[ií]a)|"
          r"sinceramente|lo que me llama|lo curioso|mi (apuesta|consejo|lectura))\b",
    "en": r"\b(i think|in my view|i'd|personally|to me|my take|honestly|i believe|i bet)\b",
    "pt": r"\b(acho|para mim|na minha opini[aã]o|pessoalmente|olha)\b",
    "it": r"\b(credo|secondo me|personalmente|a mio parere)\b",
    "de": r"\b(ich finde|meiner meinung|ich glaube|pers[oö]nlich)\b",
}

# the channel's fixed "source" outro line, said in different words from video to video
OUTRO_SOURCE_ES = [
    "Para más detalles, la información completa la tienes en su fuente, en la descripción del vídeo.",
    "Si quieres el dato exacto, la fuente está enlazada en la descripción.",
    "Te dejo la fuente original en la descripción, por si quieres leerla entera.",
    "Todo lo que te he contado sale de la fuente que tienes abajo, en la descripción.",
    "La noticia original la tienes enlazada en la descripción; échale un ojo.",
]


def cfg(channel) -> dict:
    c = {"enabled": True, "formats": list(FORMATS), "avoid_last": 2, "similarity_max": 0.25, "compare_last": 30,
         "require_opinion": True, "hold_without_opinion": False, "max_template_share": 0.70,
         "subtitle_styles": SUBTITLE_STYLES, "thumb_layouts": THUMB_LAYOUTS}
    try:
        c.update(channel.get("variety") or {})
    except Exception:
        pass
    return c


def enabled(channel) -> bool:
    return bool(cfg(channel).get("enabled", True))


def _rng(*parts) -> random.Random:
    return random.Random(int(hashlib.sha1("|".join(map(str, parts)).encode("utf-8")).hexdigest()[:12], 16))


def _fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


# ------------------------------------------------------------------ recent scripts of the channel
def recent_scripts(channel, n: int = 30, exclude: str | None = None) -> list[dict]:
    from ..config import data_dir
    d = data_dir() / "runs" / channel.slug
    if not d.exists():
        return []
    files = sorted((p for p in d.glob("*/script.json") if not (exclude and exclude in p.parent.name)),
                   key=lambda p: p.stat().st_mtime, reverse=True)[:n]
    out = []
    for p in files:
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
            s["_id"] = p.parent.name
            out.append(s)
        except (OSError, ValueError):
            continue
    return out


# ------------------------------------------------------------------ plan for one script
def plan(channel, topic: str, recent: list[dict] | None = None) -> dict:
    c = cfg(channel)
    recent = recent if recent is not None else recent_scripts(channel, 10)
    rng = _rng(channel.slug, topic)
    used = [((s.get("variety") or {}).get("format")) for s in recent[: int(c["avoid_last"])]]
    fmts = [f for f in c["formats"] if f in FORMATS] or list(FORMATS)
    choices = [f for f in fmts if f not in used] or fmts
    fmt = rng.choice(choices)
    last_hooks = {(s.get("variety") or {}).get("hook_style") for s in recent[:2]}
    hook = rng.choice([h for h in HOOK_STYLES if h not in last_hooks] or HOOK_STYLES)
    f = channel.get("format") or {}
    lo, hi = float(f.get("min_seconds", 30)), float(f.get("max_seconds", 55))
    if f.get("target_seconds"):
        t = float(f["target_seconds"])
        a, b = max(lo, t * 0.85), min(hi, max(t * 1.1, t + 5))
        if b < a:
            a, b = lo, hi
    else:
        a = lo + (hi - lo) * rng.uniform(0.0, 0.55)
        b = min(hi, a + (hi - lo) * rng.uniform(0.3, 0.6))
    return {"format": fmt, "hook_style": hook, "order": rng.choice(ORDERS), "closing": rng.choice(CLOSINGS),
            "target_seconds": [int(a), int(max(a + 5, b))]}


def prompt_addendum(v: dict, require_opinion: bool = True) -> str:
    t = [f"\nFORMAT OF THIS VIDEO: {FORMATS[v['format']]}",
         f"The FIRST hook must use the '{v['hook_style']}' formula (the others may vary).",
         f"Section order: {v['order']}.",
         f"Aim for {v['target_seconds'][0]}-{v['target_seconds'][1]} seconds spoken.",
         f"The cta closes with {v['closing']}. Do not use stock openings or closings ('hoy te traigo', "
         "'en este vídeo', 'no olvides', 'y tú qué opinas' word for word); say it in a fresh way."]
    if require_opinion:
        t.append("One beat must include ONE short line of personal context or opinion in first person (e.g. 'para mí "
                 "lo importante es...', 'ojo, porque...'), clearly an opinion, with no new figures or names.")
    return "\n".join(t)


def has_opinion(narration: list[str], lang: str) -> bool:
    pat = OPINION_MARKERS.get(lang)
    if not pat:
        return True
    return any(re.search(pat, _fold(x)) for x in narration)


# ------------------------------------------------------------------ similarity with recent scripts
def _grams(lines: list[str], n: int = 3) -> set:
    w = re.findall(r"[a-z0-9ñ]+", _fold(" ".join(lines)))
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


def similarity(a: list[str], b: list[str], n: int = 3) -> float:
    ga, gb = _grams(a, n), _grams(b, n)
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / min(len(ga), len(gb))


def too_similar(narration: list[str], recent: list[dict], limit: float = 0.25, skip_lines: list[str] | None = None
                ) -> tuple[bool, float, str | None]:
    """Overlap of word 3-grams with each recent script (fixed outro lines excluded), and the same opening
    4 words as any of the last 5 hooks."""
    skip = {(_fold(x)) for x in (skip_lines or [])}
    mine = [x for x in narration if _fold(x) not in skip]
    best, who = 0.0, None
    for s in recent:
        other = [x for x in s.get("narration", []) if _fold(x) not in skip]
        sim = similarity(mine, other)
        if sim > best:
            best, who = sim, s.get("_id")
    if best > limit:
        return True, round(best, 3), who
    head = " ".join(re.findall(r"[a-z0-9ñ]+", _fold(narration[0] if narration else ""))[:4])
    for s in recent[:5]:
        h = " ".join(re.findall(r"[a-z0-9ñ]+", _fold((s.get("narration") or [""])[0]))[:4])
        if head and h == head and len(head.split()) >= 4:
            return True, round(best, 3), f"{s.get('_id')} (same opening words)"
    return False, round(best, 3), who


# ------------------------------------------------------------------ visual variant
def style_variant(style: dict, seed_text: str, channel) -> dict:
    """Pick caption style, transitions, thumbnail layout and small size/colour changes for this video,
    always inside the channel's own palette and fonts."""
    c = cfg(channel)
    if not c.get("enabled", True):
        return style
    rng = _rng("style", seed_text)
    st = dict(style)
    subs = [x for x in c.get("subtitle_styles", SUBTITLE_STYLES) if x in SUBTITLE_STYLES] or ["pop"]
    lays = [x for x in c.get("thumb_layouts", THUMB_LAYOUTS) if x in THUMB_LAYOUTS] or ["center"]
    st.setdefault("subtitle_style", rng.choice(subs))
    st.setdefault("thumb_layout", rng.choice(lays))
    if "transitions" not in style:
        st["transitions"] = rng.sample(TRANSITIONS, k=rng.randint(2, 4))
    st["caption_scale"] = round(float(style.get("caption_scale", 1.0)) * rng.choice([0.92, 1.0, 1.0, 1.08]), 2)
    if style.get("accent2") and rng.random() < 0.3:      # highlight colour from the channel's second accent
        st["accent"], st["accent2"] = style["accent2"], style.get("accent")
    if style.get("music_moods"):
        st["music_mood"] = rng.choice(list(style["music_moods"]))
    return st


def vary_outro(outro: list[dict], lang: str, seed_text: str) -> list[dict]:
    if lang != "es":
        return outro
    rng = _rng("outro", seed_text)
    out = []
    for o in outro:
        if "fuente" in _fold(o.get("say", "")) and "descripcion" in _fold(o.get("say", "")):
            o = {**o, "say": rng.choice(OUTRO_SOURCE_ES)}
        out.append(o)
    return out
