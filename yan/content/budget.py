"""How long a long-form video may be, based on the source material — never by padding.

Default range: 90–300 s. The extended path is for videos YouTube can put mid-roll ads in: 8:00 is the
MINIMUM length for that, not a limit (owner, 23-11-2026). It opens only when the evidence itself supports
at least EXTENDED_MIN seconds of distinct content; from there the video is as long as the material
allows, up to EXTENDED_MAX.

supported_seconds is derived from:
  - distinct facts (claims) on the opportunity
  - distinct sources
  - named entities in the evidence
  - and/or the word count of the source article text, when we have it

The writer gets a target equal to min(supported, cap). We never raise the target
above what the sources can fill. If the material does not support 8 minutes, the
cap stays at 300 s and the natural shorter length is used.
"""
from __future__ import annotations

import difflib
import re
from typing import Callable

from .script import _fold, _WORD, _evidence_texts, _nums

DEFAULT_MIN = 90
DEFAULT_MAX = 300
MIDROLL_SECONDS = 480       # YouTube: mid-roll ads need at least 8:00 of REAL video
EXTENDED_MIN = 500          # spoken estimate a script must reach (the real voice ran 3-4 % longer than it on 23-11)
EXTENDED_MAX = 900          # 15:00: only a sanity cap, the material decides
EXTENDED_UNLOCK = EXTENDED_MIN   # seconds of supported content needed to open the extended path
SEC_PER_CHAPTER = 50        # and every chapter needs FACTS_PER_CHAPTER facts of its own
SEC_PER_FACT = 16
SEC_PER_EXTRA_SOURCE = 15
SEC_PER_ENTITY = 5
ARTICLE_WORDS_PER_SEC = 8   # ~8 words of article text justify 1 s of narration
CHAPTER_SECONDS = 45        # one chapter about every 45 s, minimum 3, maximum 12
MAX_FACTS_FROM_ARTICLE = 40

# Entry bar for ANY long video (decided before a single line is written).
# A long 16:9 video is only worth writing when the material can fill ~11 chapters without
# padding: at least 3 independent sources (different sites, not 3 pages of the same one)
# and 2 distinct facts per chapter -> 22 distinct facts. Topics below the bar go straight
# to the normal 30-58 s Short, which is the format that passes the gates today.
LONG_MIN_SOURCES = 3
LONG_CHAPTERS = 11
FACTS_PER_CHAPTER = 2
LONG_MIN_FACTS = LONG_CHAPTERS * FACTS_PER_CHAPTER     # 22


_LIST_GENERIC = {"mejor", "mejo", "juego", "juegos", "premio", "categoria", "de", "del", "la", "el", "los", "las", "a", "y", "en",
                 "para", "por", "con", "best", "game", "videojuego"}


def _parse_list(t: str) -> tuple[set[str], list[set[str]]]:
    head, _, body = t.partition(": ")
    toks = lambda x: set(_WORD.findall(_fold(x)))  # noqa: E731
    return toks(head) - _LIST_GENERIC, [toks(re.sub(r"\(.*?\)", " ", i)) or toks(i) for i in body.rstrip(".").split("; ")]


def _same_list(a, b) -> bool:
    """The same list told by two outlets: nearly the same items, and the same category unless every item matches.
    («Mejor dirección» and «Mejor dirección artística» share nominees but are two facts.)"""
    (ha, ia), (hb, ib) = a, b
    def same(x, y):      # outlets misspell names: "Fortinte", "Dainshattack"
        return (len(x & y) >= 0.5 * max(1, min(len(x), len(y)))
                or difflib.SequenceMatcher(None, " ".join(sorted(x)), " ".join(sorted(y))).ratio() >= 0.8)
    hit = sum(any(same(x, y) for y in ib) for x in ia)
    share = hit / max(len(ia), len(ib))
    return share >= 0.95 or (share >= 0.75 and bool(ha & hb))


def ranked_facts(signals: list[dict]) -> list[str]:
    """Facts in the order a video should tell them: sentences with figures, the top list, sentences, other lists."""
    from ..research.news import is_list_fact
    facts = _unique_facts(signals)
    first = next((f for f in facts if is_list_fact(f) and _parse_list(f)[0] in ({"ano"}, {"year"}, {"goty"})), None)

    def rank(f):
        if f == first:
            return 1
        return 3 if is_list_fact(f) else (0 if _nums(f) else 2)
    return sorted(facts, key=rank)


def _unique_facts(signals: list[dict]) -> list[str]:
    """Distinct claims (not bare headlines). Headlines are a fallback only if there are no claims."""
    from ..research.news import is_list_fact
    seen, out, sigs = set(), [], []

    def add(t: str, src: int = 0):
        k = _fold(t or "")
        if len(k) < 20 or k in seen:
            return
        seen.add(k)
        # the same fact told by another outlet is not a second fact (23-11: three sites, the same list)
        lst = is_list_fact(t)
        toks = {w for w in _WORD.findall(k) if len(w) >= 4}
        nums = _nums(t)
        parsed = _parse_list(t) if lst else None
        for toks2, nums2, parsed2, src2 in sigs:
            if bool(parsed) != bool(parsed2):
                continue
            if parsed:
                if _same_list(parsed, parsed2):
                    return
                continue
            small = min(len(toks), len(toks2))
            if small < 4:
                continue
            over = len(toks & toks2) / small
            if nums == nums2 and over >= 0.75:
                return
            # another site telling it in other words: the same figures, or most of the same words
            if src != src2 and ((len(nums & nums2) >= 2 and over >= 0.3) or (nums == nums2 and nums and over >= 0.45)
                                or (nums == nums2 and over >= 0.6)):
                return
        sigs.append((toks, nums, parsed, src))
        out.append(t)

    for k, s in enumerate(signals):
        for c in (s.get("extra") or {}).get("claims") or []:
            add(c if isinstance(c, str) else c.get("text", ""), k)
    if not out:
        for s in signals:
            add(s.get("title") or "")
    return out


def _article_text(sig: dict) -> str:
    ex = sig.get("extra") or {}
    for k in ("article", "text", "body", "full_text"):
        v = ex.get(k)
        if isinstance(v, str) and len(v.split()) >= 40:
            return v
    return ""


def _entities(signals: list[dict]) -> set[str]:
    from .quality import evidence_specifics
    return {s for s in evidence_specifics(signals) if not s.isdigit()}


def _domain(url: str) -> str:
    from urllib.parse import urlparse
    host = (urlparse(url or "").netloc or "").lower().split("@")[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3 and parts[-2] in {"co", "com", "org", "net", "gov", "edu", "ac"} and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def independent_sources(signals: list[dict]) -> int:
    """Distinct sites among the sources (3 articles from the same site count as 1)."""
    return len({_domain(s.get("url") or "") for s in signals if s.get("url")} - {""})


def long_gate(signals: list[dict], min_sources: int = LONG_MIN_SOURCES,
              min_facts: int = LONG_MIN_FACTS) -> dict:
    """Does this topic have enough material for a long video at all? Decided before writing."""
    n_dom = independent_sources(signals)
    n_facts = len(_unique_facts(signals))
    ok = n_dom >= min_sources and n_facts >= min_facts
    why = (f"{n_dom} fuentes independientes (mínimo {min_sources}), {n_facts} hechos distintos "
           f"(mínimo {min_facts} = {LONG_CHAPTERS} capítulos x {FACTS_PER_CHAPTER}).")
    why += " Entra en vídeo largo." if ok else " No llega: va directo al Short normal de 30-58 s."
    return {"ok": ok, "n_domains": n_dom, "n_facts": n_facts, "min_sources": min_sources,
            "min_facts": min_facts, "reason": why}


def measure(signals: list[dict]) -> dict:
    """Raw counts and the seconds of content those sources can honestly fill."""
    urls = [s.get("url") for s in signals if s.get("url")]
    n_sources = len(dict.fromkeys(urls))
    facts = _unique_facts(signals)
    entities = _entities(signals)
    article_words = sum(len(_article_text(s).split()) for s in signals)
    from_items = int(len(facts) * SEC_PER_FACT
                     + max(0, n_sources - 1) * SEC_PER_EXTRA_SOURCE
                     + min(len(entities), 12) * SEC_PER_ENTITY)
    from_article = int(article_words / ARTICLE_WORDS_PER_SEC) if article_words else 0
    supported = max(from_items, from_article)
    return {
        "n_sources": n_sources,
        "n_facts": len(facts),
        "n_entities": len(entities),
        "article_words": article_words,
        "supported_from_items": from_items,
        "supported_from_article": from_article,
        "supported_seconds": supported,
        "facts": facts,
        "entities": sorted(entities),
    }


def min_chapters(duration_s: float) -> int:
    """Chapters scale with length: at least 3, about one every 45 s, at most 12."""
    if duration_s <= 0:
        return 3
    return max(3, min(12, int(duration_s // CHAPTER_SECONDS)))


def coverage_basis(total_facts: int, target_seconds: int) -> int:
    """How many facts the coverage gate measures against.

    Half of a 100-claim harvest is not a fair bar: the target may only need ~34
    facts for 540 s, and the prompt cannot include every harvested claim.
    """
    needed = max(1, int(int(target_seconds or 0) / SEC_PER_FACT))
    return max(1, min(int(total_facts or 0), needed))


def plan(signals: list[dict],
         default_min: int = DEFAULT_MIN,
         default_max: int = DEFAULT_MAX,
         extended_max: int = EXTENDED_MAX,
         unlock: int = EXTENDED_UNLOCK,
         min_sources: int = LONG_MIN_SOURCES,
         min_facts: int = LONG_MIN_FACTS) -> dict:
    """Choose min / target / max seconds and a human-readable reason."""
    m = measure(signals)
    supported = int(m["supported_seconds"])
    gate = long_gate(signals, min_sources=min_sources, min_facts=min_facts)
    # a chapter without its own facts is padding: the facts also limit how long it can be
    by_facts = m["n_facts"] // FACTS_PER_CHAPTER * SEC_PER_CHAPTER
    extended = min(supported, by_facts) >= unlock and gate["ok"]
    if extended:
        supported = min(supported, by_facts)
    cap = int(extended_max if extended else default_max)
    # never pad: the target cannot exceed what the sources support, or the cap
    target = min(max(supported, 0), cap)
    # a long video still has a default floor of 90 s for the format, but the
    # writer is told to aim at `target` and not to invent filler if target < 90
    min_s = int(default_min)
    max_s = cap
    if target < min_s:
        # material is thinner than the default long range: stay in 90–300,
        # and the filler guard will reject padding if the writer invents lines
        target = min_s
    reason = (
        f"{m['n_facts']} hechos distintos, {m['n_sources']} fuentes, "
        f"{m['n_entities']} nombres, {m['article_words']} palabras de artículo "
        f"→ {supported}s de contenido real."
    )
    if supported >= unlock and not gate["ok"]:
        reason += " " + gate["reason"]
    if extended:
        reason += (
            f" Superado el umbral de {unlock}s: vía 8 min o más (mínimo 8:00, tope {extended_max}s). "
            f"Objetivo {target}s. Sin relleno."
        )
    else:
        reason += (
            f" No llega al umbral de {unlock}s para la vía de 8 min; "
            f"se mantiene el rango {default_min}–{default_max}s. Objetivo {target}s."
        )
    return {
        **{k: v for k, v in m.items() if k not in ("facts", "entities")},
        "extended": extended,
        "long_ok": gate["ok"],
        "n_domains": gate["n_domains"],
        "long_gate": gate["reason"],
        "min_seconds": min_s,
        "max_seconds": max_s,
        "target_seconds": int(target),
        "chapters_min": min_chapters(target),
        "reason": reason,
        "unlock_seconds": unlock,
        "extended_max": extended_max,
        "default_max": default_max,
    }


def plan_for(channel, signals: list[dict]) -> dict:
    """plan() with the overrides a long-video channel carries in memory (teaser.long_channel / make_pair):
    format.extended_max (8-12 min target cap), format.long_min_sources / long_min_facts (evergreen gate)."""
    fmt = (channel.get("format") or {}) if hasattr(channel, "get") else {}
    kw = {}
    if fmt.get("extended_max"):
        kw["extended_max"] = max(EXTENDED_MIN, int(fmt["extended_max"]))
    if fmt.get("long_min_sources"):
        kw["min_sources"] = int(fmt["long_min_sources"])
    if fmt.get("long_min_facts"):
        kw["min_facts"] = int(fmt["long_min_facts"])
    return plan(signals, **kw)


def apply(channel, signals: list[dict]) -> dict:
    """Write the plan onto the in-memory channel format (does not touch channel.toml)."""
    fmt = channel.cfg.setdefault("format", {}) if hasattr(channel, "cfg") else {}
    p = plan_for(channel, signals)
    if fmt:
        fmt["min_seconds"] = p["min_seconds"]
        fmt["max_seconds"] = p["max_seconds"]
        fmt["target_seconds"] = p["target_seconds"]
    return p


def apply_default(channel, signals: list[dict], reason: str | None = None) -> dict:
    """Reset the in-memory channel format to the default 90-300 s range (no 8-min cap).

    Used when the chapter-wise 8-min path fails and we fall back. Does not write channel.toml.
    """
    m = measure(signals or [])
    supported = int(m["supported_seconds"])
    target = min(max(supported, DEFAULT_MIN), DEFAULT_MAX)
    why = (
        f"{m['n_facts']} hechos distintos, {m['n_sources']} fuentes, "
        f"{m['n_entities']} nombres, {m['article_words']} palabras de artículo "
        f"→ {supported}s de contenido real. Fallback al rango {DEFAULT_MIN}–{DEFAULT_MAX}s. "
        f"Objetivo {target}s."
    )
    if reason:
        why += " Motivo: " + str(reason).strip().replace("\n", " ")[:400]
    plan_d = {
        **{k: v for k, v in m.items() if k not in ("facts", "entities")},
        "extended": False,
        "fallback": True,
        "fallback_reason": (str(reason)[:400] if reason else ""),
        "min_seconds": DEFAULT_MIN,
        "max_seconds": DEFAULT_MAX,
        "target_seconds": int(target),
        "chapters_min": min_chapters(target),
        "reason": why,
        "unlock_seconds": EXTENDED_UNLOCK,
        "extended_max": EXTENDED_MAX,
        "default_max": DEFAULT_MAX,
    }
    fmt = channel.cfg.setdefault("format", {}) if hasattr(channel, "cfg") else {}
    if fmt:
        fmt["min_seconds"] = plan_d["min_seconds"]
        fmt["max_seconds"] = plan_d["max_seconds"]
        fmt["target_seconds"] = plan_d["target_seconds"]
        fmt["kind"] = fmt.get("kind") or "long"
    return plan_d


def harvest(signals: list[dict], fetch: Callable[[str], str] | None = None,
            max_pages: int = 6, max_facts: int = MAX_FACTS_FROM_ARTICLE) -> list[dict]:
    """Attach article text when we can, and pull more facts from it (no invention).

    `fetch` is optional: unit tests pass nothing (or a stub). Production may pass
    `yan.research.news.fetch_article`. Existing claims are kept; new ones are appended.
    """
    try:
        from ..research.news import facts_from_text, is_statement
    except Exception:
        return signals
    pages = 0
    for s in signals:
        ex = s.setdefault("extra", {})
        # claims stored before 23-11 may be headlines of other stories: only full statements stay
        ex["claims"] = [c for c in ex.get("claims") or [] if is_statement(c if isinstance(c, str) else c.get("text", ""))]
        if ex.get("harvested"):      # research/moresources.py already read it and kept only what belongs to the story
            continue
        text = _article_text(s)
        url = s.get("url") or ""
        if not text and fetch and url.startswith("http") and pages < max_pages:
            pages += 1
            try:
                text = fetch(url) or ""
            except Exception:
                text = ""
            if text:
                ex["article"] = text
        if not text:
            continue
        have = ex.get("claims") or []
        have_f = {_fold(c if isinstance(c, str) else c.get("text", "")) for c in have}
        extra = []
        for fact in facts_from_text(text, max_facts=max_facts):
            k = _fold(fact)
            if k and k not in have_f:
                have_f.add(k)
                extra.append(fact)
        if extra:
            ex["claims"] = list(have) + extra
    return signals



def assign_chapters(script: dict, duration_s: float) -> int:
    """Spread unique chapter titles across beats so they scale with length.

    Used when the writer reached the 8-min length but left too few "chapter" tags.
    Existing titles are kept; missing section starts get a short label from on-screen
    text or the first words of the beat (never invented facts).
    """
    need = min_chapters(duration_s)
    beats = script.get("beats") or []
    if not beats or need <= 0:
        return 0
    n = len(beats)
    if need == 1:
        idxs = [0]
    else:
        idxs = sorted({min(n - 1, int(round(i * (n - 1) / (need - 1)))) for i in range(need)})
        if 0 not in idxs:
            idxs = [0] + [i for i in idxs if i]
        # fill if rounding collided
        j = 1
        while len(idxs) < need and j < n:
            if j not in idxs:
                idxs.append(j)
            j += 1
        idxs = sorted(idxs)[:need]
    used = set()
    assigned = 0

    def label(i: int) -> str:
        b = beats[i]
        vis = b.get("visual") if isinstance(b.get("visual"), dict) else {}
        cands = [b.get("chapter"), b.get("on_screen"), (vis or {}).get("big"),
                 " ".join((b.get("voice") or "").split()[:4]), f"Parte {i + 1}"]
        for c in cands:
            t = (c or "").strip()
            if t and _fold(t) not in used:
                return t[:60]
        k = 1
        while True:
            t = f"Parte {i + 1}" if k == 1 else f"Parte {i + 1}-{k}"
            if _fold(t) not in used:
                return t
            k += 1

    chosen = set(idxs)
    for i, b in enumerate(beats):
        if i in chosen:
            t = label(i)
            b["chapter"] = t
            used.add(_fold(t))
            assigned += 1
        elif b.get("chapter"):
            # leave leftover tags only if they stay unique; else clear so YouTube marks stay at section starts
            if _fold(b["chapter"]) in used:
                b["chapter"] = ""
            else:
                used.add(_fold(b["chapter"]))
    return assigned


# ------------------------------------------------------------------ fillers and openers (used by quality / finalize)

_SKIP_OPEN = {"y", "o", "pero", "ademas", "además", "entonces", "tambien", "también",
              "pues", "asi", "así", "luego"}


def opener_tokens(line: str, n: int = 3) -> tuple[str, ...]:
    """First 2–3 spoken words, ignoring leading ¿¡ and light conjunctions."""
    words = _WORD.findall(_fold(line or ""))
    while words and words[0] in _SKIP_OPEN:
        words = words[1:]
    if len(words) >= 3:
        return tuple(words[:n])
    return tuple(words[:2]) if len(words) >= 2 else tuple(words)


def repeated_openers(narration: list[str], skip: list[str] | None = None) -> str | None:
    """Reject a run of lines that start with the same phrase (e.g. 'Emerging Risks…')."""
    skip_f = {_fold(x) for x in (skip or []) if x}
    keys = []
    for ln in narration:
        if _fold(ln) in skip_f or len(_WORD.findall(_fold(ln))) < 4:
            keys.append(None)
        else:
            keys.append(opener_tokens(ln, 3))
    # two consecutive lines with the same first 2 words
    for i in range(len(keys) - 1):
        a, b = keys[i], keys[i + 1]
        if a and b and a[:2] == b[:2]:
            return (f"lines {i} and {i + 1} start with the same words «{' '.join(a[:2])}…»; "
                    f"vary the opener (do not begin several beats with the same name or phrase)")
    # the same 2-word opener used 3+ times in the script
    from collections import Counter
    counts = Counter(k[:2] for k in keys if k and len(k) >= 2)
    for op, n in counts.most_common(1):
        if n >= 3:
            idxs = [i for i, k in enumerate(keys) if k and k[:2] == op]
            return (f"{n} lines start with «{' '.join(op)}…» (lines {idxs}); "
                    f"vary the first words of each beat")
    return None


def _line_payload(line: str, fact_index: list[tuple[set[str], str]]) -> set[str]:
    """Evidence tokens (figures, names, fact stems) actually present in this line.

    Only tokens that appear in the sources count — a filler sentence of generic words
    must not look like a 'new fact' just because it uses new adjectives.
    """
    folded = _fold(line or "")
    line_toks = set(_WORD.findall(folded)) | _nums(line)
    ev = set()
    for toks, _src in fact_index:
        ev |= toks
    payload = line_toks & ev
    for toks, _src in fact_index:
        if toks and len(toks & line_toks) >= min(3, max(2, len(toks) // 4)):
            payload |= toks
    return payload


def _fact_index(signals: list[dict]) -> list[tuple[set[str], str]]:
    out = []
    for t in _unique_facts(signals):
        from .quality import GENERIC_NAMES
        toks = {w for w in _WORD.findall(_fold(t)) if len(w) >= 4 and w not in GENERIC_NAMES} | _nums(t)
        out.append((toks, t))
    return out


def filler_lines(narration: list[str], signals: list[dict],
                 skip: list[str] | None = None, allow_opinion: int = 1,
                 lang: str = "es") -> list[int]:
    """Indexes of content lines that add no new fact (CTA/outro in `skip` are ignored)."""
    skip_f = {_fold(x) for x in (skip or []) if x}
    index = _fact_index(signals)
    ev: set[str] = set()
    for toks, _src in index:
        ev |= toks
    opinions_kept = 0
    bad = []
    try:
        from .variety import has_opinion
    except Exception:
        has_opinion = lambda lines, lang: False  # noqa: E731
    for i, ln in enumerate(narration):
        if _fold(ln) in skip_f:
            continue
        if len(_WORD.findall(_fold(ln))) < 4:
            continue
        payload = _line_payload(ln, index)
        if payload or (_nums(ln) & ev):
            continue
        if allow_opinion and opinions_kept < allow_opinion and has_opinion([ln], lang):
            opinions_kept += 1
            continue
        bad.append(i)
    return bad


def fact_coverage(narration: list[str], signals: list[dict]) -> tuple[int, int]:
    """How many distinct evidence facts are actually used in the spoken lines."""
    index = _fact_index(signals)
    used = 0
    line_toks = set(_WORD.findall(_fold(" ".join(narration))))
    for toks, _src in index:
        if toks and len(toks & line_toks) >= min(3, max(2, len(toks) // 4)):
            used += 1
    return used, len(index)
