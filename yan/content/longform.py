"""Chapter-by-chapter generation for the 8-min path (local 14B models).

The 14B model cannot reliably emit a 540 s JSON script in one shot. We:
  1. ask for an outline (8-12 chapters, unique harvested facts assigned to each);
  2. write one chapter per call (~40-60 s), carrying the previous last lines plus
     already-used openers and facts;
  3. run the existing quality gates on each chapter (retry only that chapter);
  4. wrap hooks / titles / cta / seo and run the same gates on the assembled script.

If this path still fails, `yan.content.script.generate` falls back to the default
90-300 s range for the same opportunity — it must not crash the farm.
"""
from __future__ import annotations

import http.client
import json
import logging
import re
import time
import urllib.error
from collections import Counter
from pathlib import Path
from typing import Any

from .llm import extract_json
from .script import SYSTEM, WPS, _fold

log = logging.getLogger(__name__)

OUTLINE_MARK = "OUTLINE_FOR_LONG_VIDEO"
CHAPTER_MARK = "CHAPTER_SCRIPT"
WRAP_MARK = "WRAP_LONG_SCRIPT"

MIN_CHAPTERS = 8
MAX_CHAPTERS = 18
AIM_SECONDS = (40, 60)
CHAPTER_RETRIES = 5
OUTLINE_RETRIES = 3
WRAP_RETRIES = 3
EXTENDED_ATTEMPTS = 3

# 06-12-2026 (el dueño: «mantén 8 minutos pero haz que el guion se alargue mejor»): the 8-min floor stays, the way to it changes.
LENGTHEN_MAX_PASSES = 30        # expansion calls per round (was 4-11 and a failed call counted the same as a good one)
LENGTHEN_STALL_PASSES = 8       # consecutive expansions without a gain before the round gives up
LENGTHEN_SECONDS = 1500         # time cap of one expansion round
FINAL_ROUNDS = 4                # expand -> finalize rounds per attempt (finalize drops copied/unsourced sentences)
GROW_FACTS = 3                  # unused real facts that open one NEW chapter when the existing ones cannot grow
EXTRA_FACTS_PER_PASS = 3        # unused real facts offered to the chapter being expanded
LONG_SCRIPT_SECONDS = 3600      # time cap of the whole 8-min path (all attempts)
LLM_CALL_SECONDS = 300          # one model call (a hung call used to cost 10 min and the whole path, 05-12)
LLM_CALL_RETRIES = 1
VOICE_WPS_REAL = 2.48           # measured 06-12 on 7 long videos with the v6 voice (the estimator uses 2.7: real audio runs ~9 % longer)


class LLMTimeout(ValueError):
    """A model call hung or the connection failed: counts as a failed chapter/attempt, never ends the whole path."""


class MaterialInsuficiente(ValueError):
    """The real sources are exhausted before the 8-min floor: do not burn more attempts, the topic becomes a Short."""


_LLM_ERRORS = (TimeoutError, urllib.error.URLError, ConnectionError, http.client.HTTPException)


def _complete(llm, prompt: str, system: str = SYSTEM) -> str:
    """llm.complete with one retry; a model that hangs raises LLMTimeout (a ValueError the callers already handle)."""
    last: Exception | None = None
    for k in range(LLM_CALL_RETRIES + 1):
        try:
            return llm.complete(prompt, system)
        except _LLM_ERRORS as e:
            last = e
            log.warning("LLM call failed (%s: %s)%s", type(e).__name__, str(e)[:120], "; retrying" if k < LLM_CALL_RETRIES else "")
            time.sleep(3)
    raise LLMTimeout(f"LLM call failed: {type(last).__name__}: {str(last)[:160]}")


def _cap_call_timeout(llm) -> None:
    """Per-call cap for the writer (settings [llm.long] timeout = 1800 s would hide a hung call for 30 min)."""
    cfg = getattr(llm, "cfg", None)
    if isinstance(cfg, dict):
        llm.cfg = {**cfg, "timeout": min(int(cfg.get("timeout") or 600), LLM_CALL_SECONDS)}


def chapter_budget(n: int, aim_seconds: float, weights: list[float] | None = None) -> list[float]:
    """Spoken seconds each of n chapters must reach for the whole to add up to aim_seconds, clipped to the 40-60 s
    chapter range; chapters with more facts get a bigger share."""
    n = max(int(n), 1)
    lo, hi = AIM_SECONDS
    w = [max(float(x), 1.0) for x in (weights or [])][:n]
    w += [(sum(w) / len(w)) if w else 1.0] * (n - len(w))
    tot = sum(w)
    return [min(float(hi), max(float(lo), aim_seconds * x / tot)) for x in w]


def n_chapters_for(target_seconds: int) -> int:
    """About 50 s per chapter, clipped to MIN_CHAPTERS-MAX_CHAPTERS."""
    return max(MIN_CHAPTERS, min(MAX_CHAPTERS, int(round(int(target_seconds or 540) / 50))))


def _facts(signals: list[dict]) -> list[str]:
    from .budget import ranked_facts
    return ranked_facts(signals)


def _fold_set(xs: list[str]) -> set[str]:
    return {_fold(x) for x in xs if x}


def validate_outline(outline: dict, facts: list[str], target_seconds: int = 540) -> str | None:
    """Return an error message, or None if the outline is usable."""
    chapters = outline.get("chapters") if isinstance(outline, dict) else None
    if not isinstance(chapters, list):
        return "outline must have a 'chapters' list"
    n = n_chapters_for(target_seconds)
    if not (MIN_CHAPTERS <= len(chapters) <= MAX_CHAPTERS):
        return f"outline needs {MIN_CHAPTERS}-{MAX_CHAPTERS} chapters, got {len(chapters)}"
    if abs(len(chapters) - n) > 3:
        # soft: 8-12 is enough; only complain if wildly off the target count
        pass
    titles, seen_facts = [], set()
    fact_folds = _fold_set(facts)
    for i, ch in enumerate(chapters):
        if not isinstance(ch, dict):
            return f"chapter {i} is not an object"
        title = (ch.get("title") or "").strip()
        if len(title) < 3:
            return f"chapter {i} needs a title"
        if _fold(title) in {_fold(t) for t in titles}:
            return f"duplicate chapter title «{title}»"
        titles.append(title)
        assigned = ch.get("facts") or []
        if not isinstance(assigned, list) or len(assigned) < 2:
            return f"chapter {i} («{title}») must list at least 2 specific facts"
        for f in assigned:
            k = _fold(f if isinstance(f, str) else str(f))
            if not k:
                continue
            if k in seen_facts:
                return f"fact reused across chapters: «{str(f)[:80]}»"
            # must match a harvested fact (substring either way, or shared tokens)
            if fact_folds and k not in fact_folds and not _fact_matches_any(k, facts):
                return f"chapter {i} assigned a fact that is not in the harvest: «{str(f)[:80]}»"
            seen_facts.add(k)
    return None


def _fact_matches_any(folded: str, facts: list[str]) -> bool:
    for f in facts:
        fk = _fold(f)
        if not fk:
            continue
        if folded in fk or fk in folded:
            return True
        a, b = set(folded.split()), set(fk.split())
        if len(a) >= 4 and len(a & b) >= min(4, max(3, len(a) // 3)):
            return True
    return False


def fallback_outline(facts: list[str], target_seconds: int, topic: str = "") -> dict:
    """Deterministic outline used if the model cannot produce a valid one."""
    n = n_chapters_for(target_seconds)
    if not facts:
        facts = [f"Punto {i + 1} de {topic or 'la historia'}" for i in range(n * 2)]
    # spread unique facts, at least 2 per chapter
    need = max(2 * n, min(len(facts), n * 3))
    pool = list(facts[:need]) if len(facts) >= 2 * n else list(facts) * ((2 * n // max(len(facts), 1)) + 1)
    # if we had to repeat because of a short list, unique-ify by index tag — but
    # validate_outline would reject reuse; prefer slicing what we have and drop
    # extra chapters only if we cannot fill 8 with 2 facts each.
    unique = []
    seen = set()
    for f in facts:
        k = _fold(f)
        if k and k not in seen:
            seen.add(k)
            unique.append(f)
    if len(unique) < 2 * MIN_CHAPTERS:
        # not enough distinct facts: still build 8 chapters with what we have (1+ facts)
        n = max(MIN_CHAPTERS, min(n, max(MIN_CHAPTERS, len(unique))))
    chapters = []
    # round-robin leftovers after giving 2+ to each
    base, extra = divmod(len(unique), n) if n else (0, 0)
    base = max(base, 1)
    idx = 0
    for i in range(n):
        take = base + (1 if i < extra else 0)
        take = max(take, 2 if len(unique) - idx >= 2 * (n - i) or len(unique) - idx >= 2 else max(1, take))
        chunk = unique[idx:idx + take] or unique[-1:]
        idx += take
        words = " ".join((chunk[0] or "").split()[:6]) if chunk else f"Parte {i + 1}"
        title = (words[:50] or f"Parte {i + 1}").strip()
        if topic and i == 0:
            title = (topic.split(":")[0])[:50]
        chapters.append({"title": title, "facts": chunk, "aim_seconds": 50})
        if idx >= len(unique):
            # fill remaining chapters by splitting earlier chunks only if we still need titles
            if i + 1 < n:
                # stop if we truly have no more unique facts
                remaining = n - (i + 1)
                if remaining and idx >= len(unique):
                    # don't invent facts; just stop (caller may fail validate)
                    break
    return {"chapters": chapters}


def outline_prompt(channel, opp: dict, signals: list[dict], target_seconds: int) -> str:
    facts = _facts(signals)
    n = n_chapters_for(target_seconds)
    listed = "\n".join(f"{i + 1}. {f}" for i, f in enumerate(facts[:80]))
    lang = getattr(channel, "language", None) or channel.get("channel", "language", "es") if hasattr(channel, "get") else "es"
    return (
        f"{OUTLINE_MARK}\n"
        f"Channel: {getattr(channel, 'name', '')} | language of the titles: {_lang_rule(lang)}\n"
        f"TOPIC: {opp.get('topic', '')}\n"
        f"Target spoken length: {target_seconds} s, in {n} chapters of {AIM_SECONDS[0]}-{AIM_SECONDS[1]} s each "
        f"(allowed range {MIN_CHAPTERS}-{MAX_CHAPTERS} chapters).\n\n"
        f"HARVESTED FACTS (assign each fact to AT MOST one chapter; do not reuse):\n{listed}\n\n"
        "Return JSON only:\n"
        "{ \"chapters\": [ {\"title\": \"short chapter title in the channel language\", "
        "\"facts\": [3, 17], \"aim_seconds\": 50 } ] }\n"
        "Rules: \"facts\" holds the NUMBERS of two or more HARVESTED FACTS that belong together; tell it as a story: the first chapter is the news "
        "itself with its strongest figure, then the background, then what happened in order of time, then its details, and what "
        "comes next at the end; facts about the same thing go in the SAME chapter; a list ranking keeps its own chapter; every chapter title is unique; "
        "no number appears in two chapters; do not invent facts."
    )


def chapter_prompt(channel, opp: dict, chapter: dict, *, index: int, total: int,
                   prev_lines: list[str], used_openers: list[str], used_facts: list[str],
                   lang: str, dates: str = "", aim_seconds: float | None = None) -> str:
    from .script import evidence_block
    prev = "\n".join(f"- {x}" for x in (prev_lines or [])[-3:]) or "(this is the first chapter)"
    openers = ", ".join(used_openers[-24:]) or "(none yet)"
    facts = "\n".join(f"- {f}" for f in (chapter.get("facts") or []))
    lo, hi = AIM_SECONDS
    if aim_seconds:
        wps = WPS.get(lang, 2.6)
        aim_w = int(aim_seconds * wps)
        min_w = max(110, int(aim_seconds * wps * 0.9))
        b_lo = max(3, round(aim_w / 60))
        length = (f"This chapter's budget is about {aim_w} spoken words (~{aim_seconds:.0f} s at {wps} words per second): "
                  f"you MUST write at least {min_w} spoken words, covering EVERY fact below with its own sentences. "
                  f"Use {b_lo} to {max(b_lo + 1, round(aim_w / 45))} beats. ")
    else:
        length = (f"Aim for {lo}-{hi} seconds spoken — you MUST write at least 110 spoken words "
                  f"(about {lo} s at 2.7 words per second). Use 3 to 5 beats. ")
    return (
        f"{CHAPTER_MARK} {index + 1}/{total}\n"
        f"Write chapter {index + 1} of {total} for a long 16:9 YouTube video. Language: {_lang_rule(lang)}.\n"
        f"TOPIC: {opp.get('topic', '')}\n"
        f"CHAPTER TITLE: {chapter.get('title')}\n"
        f"{length}"
        "Each beat's voice field must be 40-70 words (2-4 full sentences), not a headline. "
        "Write every figure, time and percentage in digits (1:30, 90%, 12 nominaciones). "
        "Write years in full (2027, not 2027-28) and only if those exact digits are in the facts. "
        "Use ONLY these facts, explained in your own words (do not copy a sentence):\n"
        f"{facts}\n\n"
        f"{dates} "
        "If a fact is a list (\"Category: A; B; C.\"), say which category it is and name its items. Being on a list is "
        "not leading, dominating or winning: do not rank anything the facts do not rank. Say nothing about what a "
        "product is like, how it plays or sounds, unless a fact says it. Keep names exactly as written, never translate them. "
        "No empty sentences (\"la diversidad refleja...\", \"solo el tiempo dirá\", \"define la experiencia\"): "
        "if the facts run out, write less.\n"
        f"Last lines of the previous chapter (stay coherent, do not repeat them):\n{prev}\n\n"
        f"Do NOT start any line with these already-used openers (first two words): {openers}\n"
        "Vary the first two words of every beat. No restating. "
        "A number may be spoken ONLY if those exact digits appear in the facts or the EVIDENCE "
        "(do not turn a 55th edition into 50 or 54, and do not invent a nearby figure). "
        "The first beat of this chapter MUST include the key \"chapter\" set to the chapter title; "
        "later beats in this chapter omit \"chapter\" or leave it empty.\n"
        "No #shorts. No greeting, no 'in this video'.\n\n"
        "Return JSON only:\n"
        "{ \"beats\": [ {\"voice\": \"2-4 spoken sentences\", \"on_screen\": \"max 5 words\", "
        "\"chapter\": \"title ONLY on the first beat\", "
        "\"visual\": {\"type\": \"stat|statement|list|compare|question\", "
        "\"big\": \"max 3 words or a figure\", \"small\": \"max 8 words\", "
        "\"emoji\": \"ONE emoji\", \"query\": \"2-4 ENGLISH stock keywords\"} } ] }"
    )


def wrap_prompt(channel, opp: dict, signals: list[dict], assembled: dict, lang: str) -> str:
    from .script import evidence_block
    titles = [b.get("chapter") for b in assembled.get("beats") or [] if (b.get("chapter") or "").strip()]
    preview = " | ".join(titles)
    # a short sample of spoken lines so hooks can reference real facts
    voices = [b.get("voice") or "" for b in (assembled.get("beats") or [])[:4]]
    return (
        f"{WRAP_MARK}\n"
        f"Finish the packaging of a long 16:9 YouTube video. Language: {_lang_rule(lang)}. "
        "Do not invent figures. Do not use #shorts in hashtags, tags or the description "
        "(this is NOT a Short).\n"
        f"TOPIC: {opp.get('topic', '')}\n"
        f"CHAPTERS: {preview}\n"
        f"OPENING BEATS (for the hook, quote a real figure from them or from the EVIDENCE):\n"
        + "\n".join(f"- {v}" for v in voices) + "\n\n"
        f"EVIDENCE:\n{evidence_block(signals, limit=8, max_chars=5000)}\n\n"
        + date_rule(signals) + "\n"
        "Return JSON only with keys: hooks (5 opening lines, 9-24 words, prefer a concrete figure, "
        "aim for a hook score of 55+), cta (one short ask, no like-and-subscribe cliché), "
        "titles (3 titles under 60 characters, in the channel language, subject first), "
        "thumbnail_text (max 3 words), thumbnail_sub (2-5 words for a red label under it: context or the open question, not repeating the title), thumbnail_tag (one of '¡HISTÓRICO!', 'RÉCORD', 'OFICIAL', 'CONFIRMADO', 'EXPLICADO', 'MITO', 'POLÉMICA' only if the EVIDENCE supports it, else empty), description (2-3 sentences + source URLs, no #shorts), "
        "tags (8-12 search terms, no shorts), hashtags (3 hashtags, none may be #shorts), "
        "claims ([{\"text\": \"exact figure as spoken\", \"source_url\": \"URL from EVIDENCE\"}]), "
        "hook_emoji, music_mood, loop_line (empty string if the video should not loop)."
    )


def check_chapter(beats: list[dict], channel, signals: list[dict], *,
                  prev_lines: list[str] | None = None,
                  lang: str = "es") -> None:
    """Run the existing gates on one chapter. Raises ValueError if it fails."""
    from . import budget as bud, quality
    from . import script as scr

    if not beats or not (2 <= len(beats) <= 8):
        raise ValueError(f"chapter needs 2-8 beats, got {len(beats or [])}")
    if not ((beats[0].get("chapter") or "").strip()):
        raise ValueError("the first beat of the chapter must carry the chapter title")
    lines = [(b.get("voice") or "").strip() for b in beats]
    if any(not ln for ln in lines):
        raise ValueError("every beat needs a spoken line")
    foreign = quality.foreign_lines([s for ln in lines for s in _sentences(ln)], lang)
    if foreign:
        raise ValueError(f"write everything in {scr.LANG_NAME.get(lang, lang)}; these sentences are in another language: {foreign[:2]}")
    allowed = quality.evidence_figures(signals)
    extra = [b.get("on_screen") or "" for b in beats]
    extra += [((b.get("visual") or {}) if isinstance(b.get("visual"), dict) else {}).get("big") or "" for b in beats]
    bad = quality.unsourced_figure_lines(lines + extra, allowed)
    if bad:
        ln, figs = bad[0]
        raise ValueError(f"figures spoken that are in no source of the EVIDENCE: {figs} (line: {ln[:120]})")
    copied = scr.copied_lines(lines, signals, lang)
    if copied:
        raise ValueError(f"these lines copy a source almost word for word, rewrite them in your own words: {copied[:2]}")
    unknown = scr.ungrounded_names(lines, signals, scr.extra_known(channel), lang)
    tol = int(channel.get("strategy", "max_ungrounded_names", 3)) if hasattr(channel, "get") else 3
    if tol >= 0 and len(unknown) > tol:
        raise ValueError(f"these names are not in the EVIDENCE: {unknown[:8]}")
    filler = bud.filler_lines(lines, signals, lang=lang)
    if filler:
        raise ValueError(
            "beats without a new fact (filler/restating): "
            + " / ".join(f"«{lines[i][:80]}»" for i in filler[:3])
        )
    dups = quality.duplicate_pairs(lines)
    if dups:
        i, j, a, b = dups[0]
        raise ValueError(f"lines {i} and {j} repeat the same idea: «{a[:80]}» / «{b[:80]}»")
    trail = list(prev_lines or [])[-4:] + lines
    opener_err = bud.repeated_openers(trail)
    if opener_err:
        raise ValueError(opener_err)
    words = sum(len(x.split()) for x in lines) if lang not in ("zh", "ja") else sum(len(x) for x in lines)
    est = words / WPS.get(lang, 2.6)
    lo, hi = AIM_SECONDS
    if est < lo * 0.8:
        raise ValueError(f"chapter too short: ~{est:.0f} s spoken, need at least {int(lo * 0.8)} s; write fuller beats")
    if est > hi * 1.25:
        raise ValueError(f"chapter too long: ~{est:.0f} s spoken, the maximum is {int(hi * 1.25)} s")


def _sentences(text: str) -> list[str]:
    from .repair import split_sentences
    return split_sentences(text)


def _lang_rule(lang: str) -> str:
    from .script import LANG_NAME
    return f"{LANG_NAME.get(lang, lang)} ONLY, also when the facts are written in Catalan, English or any other language: translate them"


def _opener_key(line: str) -> str:
    from .budget import opener_tokens
    tok = opener_tokens(line, 3)
    return " ".join(tok[:2]) if tok else ""


def _estimate(lines: list[str], lang: str) -> float:
    if lang in ("zh", "ja"):
        words = sum(len(x) for x in lines)
    else:
        words = sum(len(x.split()) for x in lines)
    return words / WPS.get(lang, 2.6)



def _is_short_error(msg: str) -> bool:
    m = (msg or "").lower()
    return "chapter too short" in m or "too short for the 8-min path" in m


def extended_floor_seconds(target_seconds: int) -> float:
    """Spoken floor of the extended path: the real video must clear 8:00 (mid-roll ads), whatever the target."""
    from . import budget
    return float(budget.EXTENDED_MIN)


def _unused_facts(signals: list[dict], used: list[str]) -> list[str]:
    have = {_fold(f) for f in (used or [])}
    return [f for f in _facts(signals) if _fold(f) not in have]


def _stamp_title(beats: list[dict], title: str) -> list[dict]:
    if not beats:
        return beats
    beats[0]["chapter"] = title or beats[0].get("chapter") or ""
    for b in beats[1:]:
        if (b.get("chapter") or "").strip() == beats[0]["chapter"]:
            b["chapter"] = ""
    return beats


def expand_prompt(channel, opp: dict, chapter: dict, beats: list[dict], *,
                  index: int, total: int, lang: str, need_seconds: float,
                  prev_lines: list[str], used_openers: list[str],
                  extra_facts: list[str] | None = None, reject: str | None = None) -> str:
    lo, hi = AIM_SECONDS
    lines = [(b.get("voice") or "").strip() for b in beats]
    est = _estimate(lines, lang)
    words = sum(len(x.split()) for x in lines)
    need_words = max(int(need_seconds * WPS.get(lang, 2.6)) + 8, 110)
    facts = list(chapter.get("facts") or [])
    new = [f for f in (extra_facts or []) if f not in facts]
    fact_block = "\n".join(f"- {f}" for f in facts + new)
    new_block = ("NEW facts this chapter does not cover yet: write one or two sentences about EACH of them, in your own words:\n"
                 + "\n".join(f"- {f}" for f in new) + "\n\n") if new else ""
    reject_line = (f"Your previous expansion was rejected: {reject}. Fix exactly that.\n") if reject else ""
    current = "\n".join(f"- {ln}" for ln in lines)
    openers = ", ".join(used_openers[-24:]) or "(none yet)"
    prev = "\n".join(f"- {x}" for x in (prev_lines or [])[-3:]) or "(this is the first chapter)"
    return (
        f"EXPAND_CHAPTER {index + 1}/{total}\n"
        f"The chapter «{chapter.get('title')}» is too short: ~{est:.0f} s, {words} words. "
        f"You must reach at least {need_words} spoken words (about {need_seconds:.0f} s, "
        f"target {lo}-{hi} s). Keep every existing sentence. You may lengthen existing beats "
        "and/or add one beat. Each voice field should be 40-70 words.\n"
        "Use ONLY these facts, in your own words (do not copy a source sentence, do not invent figures, "
        "write years in full):\n"
        f"{fact_block}\n\n"
        f"{new_block}"
        f"{reject_line}"
        f"Current beats:\n{current}\n\n"
        f"Last lines of the previous chapter (do not repeat them):\n{prev}\n"
        f"Do NOT start any line with these already-used openers (first two words): {openers}\n"
        "Vary the first two words of every beat. No restating. No #shorts.\n"
        "Return the complete chapter JSON (all beats, including the original ones plus the new text):\n"
        '{ "beats": [ {"voice": "2-4 spoken sentences", "on_screen": "max 5 words", '
        '"chapter": "title ONLY on the first beat", '
        '"visual": {"type": "stat|statement|list|compare|question", '
        '"big": "max 3 words or a figure", "small": "max 8 words", '
        '"emoji": "ONE emoji", "query": "2-4 ENGLISH stock keywords"} } ] }'
    )


def expand_chapter(channel, opp: dict, signals: list[dict], llm, chapter: dict,
                   beats: list[dict], *, index: int, total: int, prev_lines: list[str],
                   used_openers: list[str], lang: str, need_seconds: float,
                   extra_facts: list[str] | None = None, reject: str | None = None) -> list[dict]:
    """One follow-up call that lengthens a chapter which already passed the other gates."""
    prompt = expand_prompt(
        channel, opp, chapter, beats, index=index, total=total, lang=lang,
        need_seconds=need_seconds, prev_lines=prev_lines, used_openers=used_openers,
        extra_facts=extra_facts, reject=reject,
    )
    raw = extract_json(_complete(llm, prompt, SYSTEM))
    new_beats = raw.get("beats") if isinstance(raw, dict) else raw
    if not isinstance(new_beats, list):
        raise ValueError("expand JSON must have a 'beats' list")
    title = chapter.get("title") or (beats[0].get("chapter") if beats else "") or f"Parte {index + 1}"
    return _stamp_title(new_beats, title)


def _voices(group: list[dict]) -> list[str]:
    return [(b.get("voice") or "").strip() for b in group]


def _title_for_facts(llm, facts: list[str], lang: str, taken: list[str]) -> str:
    """A short title for a chapter built from facts no other chapter has (never invents: it only names them)."""
    fallback = " ".join((facts[0] if facts else "Detalle").split()[:6]).strip(" .,:;")[:50] or "Detalle"
    try:
        raw = extract_json(_complete(llm, (
            "CHAPTER_TITLE\nWrite a short chapter title (max 6 words, " + _lang_rule(lang) + ") for these facts. "
            'Return JSON only: {"title": "..."}\n' + "\n".join(f"- {f}" for f in facts)), SYSTEM))
        title = str(raw.get("title") or "").strip(" .\"")[:50]
    except (ValueError, KeyError, json.JSONDecodeError, TypeError, AttributeError):
        title = ""
    folded = {_fold(x) for x in taken}
    for cand in (title, fallback, f"{fallback} (detalle)"):
        if len(cand) >= 3 and _fold(cand) not in folded:
            return cand
    return f"Parte {len(taken) + 1}"


def _grow_chapter(channel, opp: dict, signals: list[dict], llm, outline: dict, groups: list[list[dict]],
                  take: list[str], used_facts: list[str], *, lang: str, budget_s: float) -> None:
    """One NEW chapter written only from facts nobody used yet; it goes before the closing chapter."""
    chapters = outline.setdefault("chapters", [])
    title = _title_for_facts(llm, take, lang, [c.get("title") or "" for c in chapters])
    pos = max(len(groups) - 1, 1)
    ch = {"title": title, "facts": list(take), "aim_seconds": 50}
    prev = _voices(groups[pos - 1]) if pos else []
    openers = [k for g in groups for b in g for k in [_opener_key(b.get("voice") or "")] if k]
    beats = write_chapter(channel, opp, signals, llm, ch, index=pos, total=len(groups) + 1, prev_lines=prev,
                          used_openers=openers, used_facts=used_facts, lang=lang, aim_seconds=budget_s)
    beats = verify_groups([beats], {"chapters": [ch]}, signals, llm, lang=lang, channel=channel, only_wrong=True)[0]
    chapters.insert(pos, ch)
    groups.insert(pos, beats)


def lengthen_groups(channel, opp: dict, signals: list[dict], llm, outline: dict,
                    groups: list[list[dict]], *, lang: str, target_seconds: int,
                    used_facts: list[str], margin: float = 30, deadline: float | None = None,
                    info: dict | None = None, max_passes: int = LENGTHEN_MAX_PASSES,
                    stall_limit: int = LENGTHEN_STALL_PASSES) -> list[list[dict]]:
    """Bring the assembled chapters to the 8-min floor (+ margin) with REAL material only, section by section.

    Each pass expands the chapter furthest below its own budget (chapter_budget) with a few facts nobody used yet,
    repairs it the way a first draft is repaired (copies paraphrased, unsourced figures out) and keeps it only if it
    passes every gate and really grew. If the chapters cannot grow any more, a new chapter is written from the still
    unused facts. A model that fails stops being asked about the same chapter after 3 rejections. The loop ends at
    the aim, at max_passes, after stall_limit passes without a gain, at the time cap, or when the material is out
    (info["exhausted"]). `groups` and `outline` are changed in place."""
    floor = extended_floor_seconds(target_seconds)
    aim = floor + margin
    t_end = time.monotonic() + LENGTHEN_SECONDS
    if deadline:
        t_end = min(t_end, deadline)
    chapters = outline.setdefault("chapters", [])
    unused = _unused_facts(signals, used_facts)
    cap = AIM_SECONDS[1] * 1.25 - 8
    est_of = lambda g: _estimate(_voices(g), lang)   # noqa: E731
    total = lambda: sum(est_of(g) for g in groups)   # noqa: E731
    st = info if info is not None else {}
    st.update({"start": round(total(), 1), "passes": 0, "accepted": 0, "grown": 0, "stop": "", "exhausted": False,
               "aim": round(aim, 1)})
    fails: Counter = Counter()
    last_err: dict[int, str] = {}
    stall = 0
    while total() < aim:
        if st["passes"] >= max_passes:
            st["stop"] = "pasadas"
            break
        if time.monotonic() > t_end:
            st["stop"] = "tiempo"
            break
        if stall >= stall_limit:
            st["stop"] = "sin avance"
            break
        n = len(groups)
        weights = [len((chapters[i] if i < len(chapters) else {}).get("facts") or []) for i in range(n)]
        budgets = chapter_budget(n, aim, weights)
        cands = [i for i in range(n) if est_of(groups[i]) < cap and fails[i] < 3]
        idx = max(cands, key=lambda i: budgets[i] - est_of(groups[i])) if cands else None
        if (idx is None or stall >= 3) and len(unused) >= 2 and n < MAX_CHAPTERS and st["grown"] < GROW_FACTS * 2:
            take, unused = unused[:GROW_FACTS], unused[GROW_FACTS:]
            st["passes"] += 1
            try:
                _grow_chapter(channel, opp, signals, llm, outline, groups, take, used_facts, lang=lang,
                              budget_s=min(AIM_SECONDS[1], max(AIM_SECONDS[0], (aim - total()) / 2)))
            except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
                stall += 1
                log.warning("longform new chapter from %s unused facts failed: %s", len(take), str(e)[:240])
                continue
            used_facts = list(used_facts) + take
            st["grown"] += 1
            stall = 0
            log.info("longform new chapter %s from %s unused facts; assembled now ~%.1fs (floor %.0fs)",
                     len(groups), len(take), total(), floor)
            continue
        if idx is None:
            st["stop"] = "sin hueco"
            break
        ch = chapters[idx] if idx < len(chapters) else {"title": f"Parte {idx + 1}", "facts": []}
        prev = _voices(groups[idx - 1]) if idx else []
        used_openers = [k for g in groups for b in g for k in [_opener_key(b.get("voice") or "")] if k]
        cur = est_of(groups[idx])
        need = min(AIM_SECONDS[1], max(budgets[idx], cur + 15))
        extra = unused[:EXTRA_FACTS_PER_PASS]
        st["passes"] += 1
        try:
            new_beats = expand_chapter(
                channel, opp, signals, llm, ch, groups[idx],
                index=idx, total=n, prev_lines=prev,
                used_openers=used_openers, lang=lang, need_seconds=need,
                extra_facts=extra, reject=last_err.get(idx),
            )
            new_beats = repair_chapter(new_beats, ch, channel, signals, llm, lang=lang, prev_lines=prev, index=idx)
            check_chapter(new_beats, channel, signals, prev_lines=prev, lang=lang)
            gain = est_of(new_beats) - cur
            if gain < 3:
                raise ValueError(f"the chapter only grew {gain:.0f} s: write full sentences for the new facts")
        except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
            fails[idx] += 1
            stall += 1
            last_err[idx] = str(e)[:300]
            if len(unused) > EXTRA_FACTS_PER_PASS:      # try other facts next time
                unused.append(unused.pop(0))
            log.warning("longform lengthen chapter %s failed: %s", idx + 1, str(e)[:240])
            continue
        groups[idx] = new_beats
        st["accepted"] += 1
        stall = 0
        last_err.pop(idx, None)
        if extra:
            used_facts = list(used_facts) + extra
            unused = unused[len(extra):]
        log.info("longform lengthened chapter %s to ~%.0fs; assembled now ~%.1fs (floor %.0fs)", idx + 1, est_of(new_beats),
                 total(), floor)
    st["end"] = round(total(), 1)
    st["unused"] = len(unused)
    st["used_facts"] = used_facts
    st["exhausted"] = bool(total() < aim and st["stop"] in ("sin avance", "sin hueco")
                           and (len(unused) < 2 or len(groups) >= MAX_CHAPTERS))
    return groups


def resolve_facts(outline, facts: list[str]):
    """Fact numbers -> fact texts (the model answers numbers: copying 40 long facts took it minutes)."""
    for ch in (outline.get("chapters") or []) if isinstance(outline, dict) else []:
        if not isinstance(ch, dict) or not isinstance(ch.get("facts"), list):
            continue
        out = []
        for f in ch["facts"]:
            m = re.fullmatch(r"\s*(?:fact\s*)?#?(\d{1,3})\.?\s*", str(f), re.I)
            if m and 1 <= int(m.group(1)) <= len(facts):
                out.append(facts[int(m.group(1)) - 1])
            elif not m:
                out.append(f)
        ch["facts"] = out
    return outline


def repair_outline(outline):
    """A reused fact or a one-fact chapter is no reason to throw a good outline away (23-11: four were, and the fallback
    tells the facts in list order): the first chapter keeps the fact, a thin chapter joins its neighbour."""
    chapters = outline.get("chapters") if isinstance(outline, dict) else None
    if not isinstance(chapters, list):
        return outline
    seen, titles, out = set(), set(), []
    for ch in chapters:
        if not isinstance(ch, dict) or not isinstance(ch.get("facts"), list):
            continue
        mine = []
        for f in ch["facts"]:
            k = _fold(str(f))
            if k and k not in seen:
                seen.add(k)
                mine.append(f)
        title = str(ch.get("title") or "").strip()
        if len(mine) >= 2 and len(title) >= 3 and _fold(title) not in titles:
            titles.add(_fold(title))
            out.append({**ch, "title": title, "facts": mine})
        elif mine and out:
            out[-1]["facts"] += mine
        elif mine:                       # thin first chapter: its facts open the next one
            carry = mine
            out.append({**ch, "title": title or "Inicio", "facts": carry})
            titles.add(_fold(title or "Inicio"))
    if len(out) > 1 and len(out[0]["facts"]) < 2:
        out[1]["facts"] = out[0]["facts"] + out[1]["facts"]
        out = out[1:]
    for k in range(len(out) - 1, -1, -1):           # an overloaded chapter is split: 5+ facts do not fit in a minute
        facts = out[k]["facts"]
        if len(facts) >= 5 and len(out) < MAX_CHAPTERS:
            half = len(facts) // 2
            out[k:k + 1] = [{**out[k], "facts": facts[:half]},
                            {**out[k], "title": f"{out[k]['title']} (parte 2)", "facts": facts[half:]}]
    return {**outline, "chapters": out}


def build_outline(channel, opp: dict, signals: list[dict], llm, target_seconds: int) -> dict:
    facts = _facts(signals)
    last_err = "no outline"
    prompt = outline_prompt(channel, opp, signals, target_seconds)
    for i in range(OUTLINE_RETRIES + 1):
        p = prompt if i == 0 else prompt + f"\n\nYour previous outline was rejected: {last_err}. Fix it."
        try:
            raw = repair_outline(resolve_facts(extract_json(_complete(llm, p, SYSTEM)), facts))
            from .budget import EXTENDED_MIN
            n_ch = len(raw.get("chapters") or []) if isinstance(raw, dict) else 0
            if int(target_seconds or 0) >= EXTENDED_MIN and MIN_CHAPTERS <= n_ch < EXTENDED_MIN / 55:
                raise ValueError(f"only {n_ch} chapters with two facts of their own; write {n_chapters_for(target_seconds)}")
            err = validate_outline(raw, facts, target_seconds)
            if err:
                last_err = err
                log.warning("longform outline rejected: %s", err)
                continue
            return raw
        except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
            last_err = str(e)
            log.warning("longform outline failed: %s", last_err[:240])
    # deterministic safety net — still the 8-min path
    fb = fallback_outline(facts, target_seconds, opp.get("topic") or "")
    err = validate_outline(fb, facts, target_seconds)
    if err:
        # accept a slightly looser deterministic outline (facts may be scarce)
        if fb.get("chapters") and len(fb["chapters"]) >= MIN_CHAPTERS:
            log.warning("using deterministic outline despite: %s", err)
            return fb
        raise ValueError(f"could not build a valid 8-min outline: {err}")
    log.info("longform using deterministic outline (%s chapters)", len(fb["chapters"]))
    return fb


CHAPTER_FIX_ROUNDS = 4      # script-level repeats: rewrite only the offending chapter, up to N times


def repair_chapter(beats: list[dict], chapter: dict, channel, signals: list[dict], llm, *,
                   lang: str, prev_lines: list[str] | None, index: int) -> list[dict]:
    """Local fixes before the chapter gate: unsourced figures out, copies paraphrased,
    repeated beats dropped, repeated openings re-opened, ¿¡ added. Never raises."""
    from . import repair
    title = chapter.get("title") or f"Parte {index + 1}"
    tmp = {"beats": [dict(b) for b in beats if isinstance(b, dict)]}
    try:
        repair.strip_unsourced_figures(tmp, signals, min_beats=2)
        repair.repair_copies(tmp, signals, llm, lang)
        tmp["beats"] = repair.drop_repeated_beats(tmp["beats"], 2, tmp, others=list(prev_lines or [])[-4:])
        tmp["beats"] = repair.repair_openers(tmp["beats"], llm, lang, prev=prev_lines, s=tmp)
        if lang == "es":
            for b in tmp["beats"]:
                b["voice"] = repair.mark_text(b.get("voice") or "")
    except Exception as e:
        log.warning("chapter %s repair failed: %s", index + 1, str(e)[:200])
    for r in tmp.get("repairs") or []:
        log.info("longform chapter %s repair [%s]: %s", index + 1, r["kind"], r["detail"][:160])
    out = _stamp_title(tmp["beats"], title) if tmp["beats"] else beats
    if out:
        out[0].setdefault("repairs", [])
        out[0]["repairs"] = list(out[0].get("repairs") or []) + list(tmp.get("repairs") or [])
    return out


def write_chapter(channel, opp: dict, signals: list[dict], llm, chapter: dict, *,
                  index: int, total: int, prev_lines: list[str], used_openers: list[str],
                  used_facts: list[str], lang: str, avoid_lines: list[str] | None = None,
                  aim_seconds: float | None = None) -> list[dict]:
    prompt = chapter_prompt(
        channel, opp, chapter, index=index, total=total,
        prev_lines=prev_lines, used_openers=used_openers, used_facts=used_facts, lang=lang, dates=date_rule(signals),
        aim_seconds=aim_seconds,
    )
    if avoid_lines:
        prompt += ("\n\nOther chapters already say these lines; do NOT restate them and do not open a beat "
                   "with their first words:\n" + "\n".join(f"- {x[:160]}" for x in avoid_lines[:12]))
    last_err = "no chapter"
    last_draft = None
    last_beats = None
    for i in range(CHAPTER_RETRIES + 1):
        if last_beats is not None and _is_short_error(last_err):
            try:
                need = min(AIM_SECONDS[1], max(AIM_SECONDS[0], aim_seconds or 0, _estimate(
                    [(b.get("voice") or "").strip() for b in last_beats], lang) + 15))
                beats = expand_chapter(
                    channel, opp, signals, llm, chapter, last_beats,
                    index=index, total=total, prev_lines=prev_lines,
                    used_openers=used_openers, lang=lang, need_seconds=need,
                )
                beats = repair_chapter(beats, chapter, channel, signals, llm, lang=lang,
                                       prev_lines=prev_lines, index=index)
                check_chapter(beats, channel, signals, prev_lines=prev_lines, lang=lang)
                log.info("longform chapter %s/%s expanded to ~%.0fs",
                         index + 1, total,
                         _estimate([(b.get("voice") or "") for b in beats], lang))
                return beats
            except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
                last_err = str(e)
                log.warning("longform chapter %s/%s expand failed: %s", index + 1, total, last_err[:240])
                if not _is_short_error(last_err):
                    last_beats = None
                elif isinstance(e, ValueError) and "beats" not in last_err.lower():
                    # keep last_beats (still just short) and also try a full rewrite below
                    pass
        if i and last_draft is not None:
            p = prompt + f"\n\nYour previous JSON was rejected: {last_err}. Return the complete chapter JSON again. Each voice field must be 40-70 words."
        elif i:
            p = prompt + f"\n\nRejected: {last_err}. Fix it. Each voice field must be 40-70 words."
        else:
            p = prompt
        try:
            raw = extract_json(_complete(llm, p, SYSTEM))
            beats = raw.get("beats") if isinstance(raw, dict) else raw
            if not isinstance(beats, list):
                raise ValueError("chapter JSON must have a 'beats' list")
            title = chapter.get("title") or f"Parte {index + 1}"
            beats = _stamp_title(beats, title)
            beats = repair_chapter(beats, chapter, channel, signals, llm, lang=lang,
                                   prev_lines=prev_lines, index=index)
            last_draft = raw
            last_beats = beats
            check_chapter(beats, channel, signals, prev_lines=prev_lines, lang=lang)
            return beats
        except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
            last_err = str(e)
            log.warning("longform chapter %s/%s failed: %s", index + 1, total, last_err[:240])
            if not _is_short_error(last_err):
                last_beats = last_beats if _is_short_error(last_err) else None
    raise ValueError(f"chapter {index + 1} («{chapter.get('title')}») rejected after retries: {last_err}")


VERIFY_MARK = "VERIFY_CHAPTER"


def date_rule(signals: list[dict] | None = None, today=None) -> str:
    """Sources are published before AND after what they tell: without today's date the script mixes «el próximo sábado»
    with «ya llegó» (23-11, BepiColombo)."""
    from datetime import date as _date
    today = today or _date.today()
    pubs = sorted({(s.get("published_at") or "")[:10] for s in (signals or []) if s.get("published_at")})
    span = f" The sources were published between {pubs[0]} and {pubs[-1]}." if pubs else ""
    return (f"Today is {today.isoformat()}.{span} Whatever is dated before today has ALREADY happened (past tense), even if a "
            "source announced it as future. Never use relative dates (hoy, mañana, ayer, este sábado, el próximo sábado, "
            "esta semana) or «pasará / se espera / el próximo 19 de noviembre» for a date that is already past: "
            "say the calendar date (el 19 de noviembre) and use the past tense.")


# relative dates are wrong the day after; "hoy en día" and "hasta hoy" are fine
_RELATIVE = re.compile(r"\b(?:mañana mismo|ayer|anteayer|pasado mañana|(?:este|el próximo|el pasado) (?:lunes|martes|miércoles|jueves|viernes|"
                       r"sábado|domingo)|(?:esta|la próxima) semana|esta (?:noche|tarde|madrugada))\b|(?:^|[.!?¿¡] ?)Hoy,|\b(?:llegan?|entran?|es|a partir de) hoy\b"
                       r"(?! en día)"
                       r"|(?:^|[.!?¿¡] )[Mm]añana(?!\s+y\s+tarde)\b|\b(?:a partir de|desde) mañana\b", re.I)


_MONTHS = {m: k + 1 for k, m in enumerate("enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split())}
_DATE = re.compile(r"\b(\d{1,2}) de (" + "|".join(_MONTHS) + r")(?: (?:de|del) (\d{4}))?", re.I)
# 19/11, 19/11/2026, 19-11-2026, 2026-11-19 (Spain reads day/month)
_DATE_NUM = re.compile(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b")
_DATE_ISO = re.compile(r"\b((?:19|20)\d{2})-(\d{2})-(\d{2})\b")

_FUTURE = re.compile(
    r"\b(?!atrás\b|detrás\b|quizás?\b)[a-záéíóúñ]+(?:rá|rán)\b"
    r"|\bva(?:n)? a [a-záéíóúñ]+r\b"
    r"|\b(?:se espera|se prevé|promete|está a punto de|se perfila|estrena|debuta|saldrá|salen)\b"
    r"|\b(?:el |la |los |las )?pr[oó]xim[oa]s?\b",
    re.I,
)

_ANNOUNCE = re.compile(
    r"\b(?:faltar[áa]n?|pasar[áa]|ser[áa]|llegar[áa]n?|saldr[áa]n?|estren[aá]|se (?:espera|prevé)|"
    r"pr[oó]xim[oa]s?|para el \d|hoy,\s*\d)",
    re.I,
)


def _valid_ymd(y, m, d):
    from datetime import date
    try:
        return date(int(y), int(m), int(d))
    except ValueError:
        return None


def parse_dates(sent: str, today=None) -> list:
    """Calendar dates mentioned in a Spanish sentence (19 de noviembre, 19/11, 2026-11-19)."""
    from datetime import date as _date
    today = today or _date.today()
    found = []
    for m in _DATE.finditer(sent or ""):
        d = _valid_ymd(m.group(3) or today.year, _MONTHS[m.group(2).lower()], m.group(1))
        if d:
            found.append((d, m.group(3) is not None))
    for m in _DATE_ISO.finditer(sent or ""):
        d = _valid_ymd(m.group(1), m.group(2), m.group(3))
        if d:
            found.append((d, True))
    for m in _DATE_NUM.finditer(sent or ""):
        day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
        if month > 12 and day <= 12:
            day, month = month, day
        if month > 12:
            continue
        if year:
            y = int(year)
            if y < 100:
                y += 2000
        else:
            y = today.year
        d = _valid_ymd(y, month, day)
        if d:
            found.append((d, year is not None))
    return found


def _past_date(d, has_year, today):
    # without a year, a date far in the past may be next year's
    return d < today and (has_year or (today - d).days < 45)


def stale_future(sent: str, today=None) -> bool:
    """«El 3 de septiembre de 2026 el módulo se separará», said in November: a past date told as future."""
    from datetime import date as _date
    today = today or _date.today()
    dates = parse_dates(sent, today)
    if not dates or not _FUTURE.search(sent or ""):
        return False
    return any(_past_date(d, has_year, today) for d, has_year in dates)


def stale_announcement(opp: dict, signals: list[dict] | None = None, today=None) -> str | None:
    """Drop a topic that only announced an event which has already happened, with no result in the sources.

    Owner, 25-11-2026: a video said «pasará el 19 de noviembre» on the 25th — the item was chosen on the 18th
    and produced days later. Date-bound announcements must be re-checked at production, not only at selection.
    """
    from datetime import date as _date
    today = today or _date.today()
    srcs = signals
    if srcs is None:
        raw = opp.get("sources") or []
        if isinstance(raw, str):
            import json
            try:
                raw = json.loads(raw)
            except Exception:
                raw = []
        srcs = raw if isinstance(raw, list) else []
    chunks = [opp.get("topic") or "", opp.get("angle") or ""]
    for s in srcs:
        if isinstance(s, dict):
            chunks.append(s.get("title") or "")
            chunks.append(s.get("summary") or "")
    blob = " ".join(chunks)
    dated = parse_dates(blob, today)
    past = [d for d, has_year in dated if _past_date(d, has_year, today)]
    if not past:
        return None
    event = max(past)
    pubs = []
    for s in srcs:
        if not isinstance(s, dict):
            continue
        p = (s.get("published_at") or s.get("published") or s.get("date") or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p):
            d = _valid_ymd(*p.split("-"))
            if d:
                pubs.append(d)
    latest = max(pubs) if pubs else None
    if latest and latest > event:
        return None
    if _ANNOUNCE.search(blob) or re.search(r"\bhoy\b.{0,40}\d", blob, re.I):
        return f"anuncio de un evento ya pasado ({event.isoformat()}); las fuentes no traen el resultado"
    return None


def _ask_labels(sents: list[str], facts: list[str], llm, mark: str, other: list[str] | None = None,
                dates: str = "") -> tuple[list[str], dict[int, str]]:
    """One label per sentence (ok | wrong | empty) and the corrected text of the wrong ones."""
    prompt = (
        f"{mark}\n{dates}\n"
        "You check a Spanish video script against its FACTS. For every numbered SENTENCE answer one label:\n"
        "ok = the facts say it (other words are fine), or it only introduces the next facts;\n"
        "wrong = it says something false or that the facts do not say: a relative date or a past event told as future, a different date, time, name, category or "
        "company, a figure, result or simulation of one study given to another study, a ranking or winner nobody stated (lidera, domina, favorito indiscutible), a quality, mechanic, sound "
        "or story of a product that no fact mentions, a translated or misspelt name, or broken Spanish;\n"
        "empty = it gives no information at all (generic praise, suspense, 'la diversidad refleja...').\n"
        "For every wrong sentence that carries real facts, also give the corrected Spanish sentence: same length or "
        "shorter, only what the FACTS say (never the OTHER FACTS: other chapters tell those), names exactly as in the FACTS, and it must still follow from the sentence before.\n\n"
        "FACTS:\n" + "\n".join(f"- {f}" for f in facts)
        + ("\n\nOTHER FACTS (also true):\n" + "\n".join(f"- {f}" for f in other) if other else "") + "\n\nSENTENCES:\n"
        + "\n".join(f"{i + 1}. {x}" for i, x in enumerate(sents))
        + '\n\nReturn JSON only: {"labels": ["ok", "wrong", ...], "fixes": {"2": "corrected sentence"}} '
          "with exactly one label per sentence, in order."
    )
    raw = extract_json(_complete(llm, prompt, "You are a strict fact checker. Output JSON only."))
    labels = raw.get("labels") if isinstance(raw, dict) else None
    if not isinstance(labels, list) or len(labels) != len(sents):
        raise ValueError("verify: one label per sentence expected")
    fixes = {}
    for k, v in (raw.get("fixes") or {}).items() if isinstance(raw.get("fixes"), dict) else []:
        if str(k).strip().isdigit() and isinstance(v, str) and v.strip():
            fixes[int(k) - 1] = v.strip()
    return [str(x).strip().lower() for x in labels], fixes


# being nominated is not leading: only a sentence with the figure can say it
_OVERCLAIM = re.compile(r"\b(?:lidera\w*|encabeza\w*|domina\w*|favorit\w+ (?:indiscutible|clar)\w*|sin precedentes)\b", re.I)


def _overclaims(sent: str, facts: list[str]) -> bool:
    m = _OVERCLAIM.search(sent)
    if not m or re.search(r"\d|\b(?:dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce)\b", sent):
        return False
    stem = _fold(m.group(0))[:6]
    return not any(stem in _fold(f) for f in facts)


def _usable_fix(fix: str, old: str, channel, signals: list[dict], facts: list[str], lang: str) -> bool:
    from . import quality, script as scr
    return bool(fix and fix != old and len(fix) <= 1.5 * len(old) + 40 and not _overclaims(fix, facts) and not _RELATIVE.search(fix) and not stale_future(fix)
                and not quality.unsourced_figures(fix, quality.evidence_figures(signals))
                and not scr.ungrounded_names([fix], signals, scr.extra_known(channel), lang)
                and not scr.copied_lines([fix], signals, lang))


def verify_groups(groups: list[list[dict]], outline: dict, signals: list[dict], llm, *, lang: str, channel=None,
                  only_wrong: bool = False) -> list[list[dict]]:
    """Correct (or remove) in the written chapters what their facts do not back, and remove the empty sentences while
    the video stays long enough. One call per chapter; a chapter whose check fails is left as it was."""
    from .repair import remove_sentences, split_sentences
    floor = extended_floor_seconds(0) + 15
    chapters = outline.get("chapters") or []
    every = _facts(signals)
    marks = []
    for i, g in enumerate(groups):
        own = [f if isinstance(f, str) else str(f) for f in (chapters[i] if i < len(chapters) else {}).get("facts") or []]
        other, used = [], sum(len(f) for f in own)
        for f in every:
            if f not in own and used + len(f) <= 9000:
                other.append(f)
                used += len(f)
        facts = own + other
        sents = [x for b in g for x in split_sentences(b.get("voice") or "")]
        mark: dict = {"wrong": {}, "empty": {}}        # sentence -> corrected text or None
        try:
            ask = lambda: _ask_labels(sents, own or other, llm, f"{VERIFY_MARK} {i + 1}", other if own else None, date_rule(signals))  # noqa: E731
            try:
                labels, fixes = ask()
            except (ValueError, KeyError):      # a malformed answer (one label missing): ask once more
                labels, fixes = ask()
            for k, (x, lab) in enumerate(zip(sents, labels)):
                if lab == "empty":
                    mark["empty"][x] = None
                elif lab == "wrong" or _overclaims(x, facts) or _RELATIVE.search(x) or stale_future(x):
                    fix = fixes.get(k)
                    mark["wrong"][x] = fix if _usable_fix(fix, x, channel, signals, facts, lang) else None
        except Exception as e:      # the check must never cost the script
            log.warning("longform verify chapter %s failed: %s", i + 1, str(e)[:200])
        marks.append(mark)

    def total():
        return _estimate([b.get("voice") or "" for g in groups for b in g], lang)

    for kind in ("wrong",) if only_wrong else ("wrong", "empty"):
        for i, g in enumerate(groups):
            todo = marks[i][kind]
            if not todo:
                continue
            changes = {(bi, si): todo[x] for bi, b in enumerate(g)
                       for si, x in enumerate(split_sentences(b.get("voice") or "")) if x in todo}
            tmp: dict = {}
            new = [b for b in remove_sentences(g, changes, tmp) if (b.get("voice") or "").strip()]
            if len(new) < 2:
                log.info("longform verify: chapter %s would be left with %s beats; kept", i + 1, len(new))
                continue
            if kind == "empty" and total() - _estimate([b.get("voice") or "" for b in g], lang) + _estimate(
                    [b.get("voice") or "" for b in new], lang) < floor:
                break
            for x, y in todo.items():
                log.info("longform verify [%s] chapter %s: «%s» -> %s", kind, i + 1, x[:160], f"«{y[:160]}»" if y else "quitada")
            if not (new[0].get("chapter") or "").strip():
                new[0] = dict(new[0], chapter=g[0].get("chapter") or "")
            notes = [{"kind": "verify-" + kind, "detail": (f"{x} -> {y}" if y else x)[:240]} for x, y in todo.items()]
            new[0] = dict(new[0], repairs=list(g[0].get("repairs") or []) + notes + list(tmp.get("repairs") or []))
            groups[i] = new
    return groups


def verify_wrap(wrap: dict, channel, signals: list[dict], llm, lang: str) -> dict:
    """The same check for what opens and closes the video: hooks and CTA."""
    hooks = [h for h in wrap.get("hooks") or [] if isinstance(h, str)]
    cta = wrap.get("cta") if isinstance(wrap.get("cta"), str) else ""
    titles = [x for x in wrap.get("titles") or [] if isinstance(x, str)]
    facts, used = [], 0
    for f in _facts(signals):
        if used + len(f) <= 9000:
            facts.append(f)
            used += len(f)
    try:
        labels, fixes = _ask_labels(hooks + titles + ([cta] if cta else []), facts, llm, f"{VERIFY_MARK} HOOKS", None, date_rule(signals))
    except Exception as e:
        log.warning("longform verify wrap failed: %s", str(e)[:200])
        return wrap
    good = []
    for k, h in enumerate(hooks):
        if labels[k] != "wrong" and not _overclaims(h, facts) and not _RELATIVE.search(h) and not stale_future(h):
            good.append(h)
        elif _usable_fix(fixes.get(k, ""), h, channel, signals, facts, lang):
            log.info("longform verify hook: «%s» -> «%s»", h, fixes[k])
            good.append(fixes[k])
    out = dict(wrap)
    if len(good) >= 3:
        out["hooks"] = good
    named = [(k, x) for k, x in enumerate(titles) if not _overclaims(x, facts)]
    fine = [x for k, x in named if labels[len(hooks) + k] != "wrong"] or [x for _, x in named]
    if fine:
        out["titles"] = fine
    if cta and labels[-1] == "wrong" or re.search(r"\besta noche\b|en la descripci[oó]n", cta, re.I):
        log.info("longform verify CTA: «%s»", cta)
        out["cta"] = "¿Y tú qué opinas? Te leo en los comentarios." if lang == "es" else cta
    return out


def write_wrap(channel, opp: dict, signals: list[dict], llm, assembled: dict, lang: str) -> dict:
    prompt = wrap_prompt(channel, opp, signals, assembled, lang)
    last_err = "no wrap"
    for i in range(WRAP_RETRIES + 1):
        p = prompt if i == 0 else prompt + f"\n\nRejected: {last_err}. Return the complete packaging JSON."
        try:
            raw = extract_json(_complete(llm, p, SYSTEM))
            if not isinstance(raw, dict):
                raise ValueError("wrap must be a JSON object")
            for key in ("hooks", "cta", "titles", "thumbnail_text", "description", "tags", "hashtags"):
                if not raw.get(key):
                    raise ValueError(f"missing or empty key '{key}'")
            return raw
        except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
            last_err = str(e)
            log.warning("longform wrap failed: %s", last_err[:240])
    raise ValueError(f"longform wrap rejected after retries: {last_err}")


def assemble(outline: dict, chapter_beats: list[list[dict]], wrap: dict) -> dict:
    beats = []
    for ch, group in zip(outline.get("chapters") or [], chapter_beats):
        for i, b in enumerate(group or []):
            beat = dict(b)
            if i == 0:
                beat["chapter"] = ch.get("title") or beat.get("chapter") or ""
            else:
                if (beat.get("chapter") or "").strip() == (ch.get("title") or ""):
                    beat["chapter"] = ""
            beats.append(beat)
    s = dict(wrap)
    s["beats"] = beats
    s["longform_outline"] = [c.get("title") for c in (outline.get("chapters") or [])]
    s.setdefault("claims", [])
    s.setdefault("loop_line", "")
    s.setdefault("hook_emoji", "")
    s.setdefault("music_mood", "tech")
    return s



_LINES_PAIR = re.compile(r"lines (\d+) and (\d+)")
_LINES_LIST = re.compile(r"lines \[([\d,\s]+)\]")


def chapter_for_error(err: str, narration: list[str], groups: list[list[dict]]) -> tuple[int | None, list[str]]:
    """Which chapter to rewrite for a script-level repeat error, and the lines it must not restate."""
    idx: list[int] = []
    m = _LINES_PAIR.search(err or "")
    if m:
        idx = [int(m.group(1)), int(m.group(2))]
    else:
        m = _LINES_LIST.search(err or "")
        if m:
            idx = [int(x) for x in m.group(1).replace(" ", "").split(",") if x]
    if not idx:
        return None, []
    texts = [narration[i].strip() for i in idx if 0 <= i < len(narration)]

    def where(text: str) -> int | None:
        for gi, g in enumerate(groups):
            for b in g:
                if (b.get("voice") or "").strip() == text:
                    return gi
        return None

    # rewrite the chapter of the LAST offending line that belongs to a chapter
    for text in reversed(texts):
        gi = where(text)
        if gi is not None:
            avoid = [x for x in texts if x != text]
            return gi, avoid
    return None, []


def finalize_with_chapter_fixes(channel, opp: dict, signals: list[dict], llm, outline: dict,
                                groups: list[list[dict]], wrap: dict, *, lang: str,
                                adir: Path | None, used_facts: list[str]) -> dict:
    """Assemble + finalize. A repeated idea/opener across chapters rewrites ONLY that chapter."""
    from . import repair
    from . import script as scr
    chapters = outline.get("chapters") or []
    last_err = None
    for rnd in range(CHAPTER_FIX_ROUNDS + 1):
        s = assemble(outline, groups, wrap)
        s["repairs"] = [r for g in groups for b in g[:1] for r in (b.get("repairs") or [])]
        for g in s["beats"]:
            g.pop("repairs", None)
        scr.sanitize(s)          # lists where text was asked (23-11: a list description cost a whole attempt)
        repair.fill_thumbnail(s)
        repair.strip_unsourced_figures(s, signals, min_beats=len(s.get("beats") or []))
        repair.fill_thumbnail(s)
        try:   # hooks/CTA/beats that the originality gate would reject (23-11: a hook copied the source)
            repair.repair_gate_copies(s, signals, llm, lang, min_beats=scr.BEATS["long"][0])
            repair.strip_ungrounded_names(s, channel, signals, lang, min_beats=scr.BEATS["long"][0])
            repair.drop_echoes(s)
        except Exception as e:
            log.warning("repair_gate_copies failed: %s", str(e)[:200])
        repair.fix_spanish_marks(s, lang)
        try:
            scr.finalize(s, channel, signals)
            return s
        except ValueError as e:
            last_err = str(e)
            gi, avoid = chapter_for_error(last_err, s.get("narration") or [], groups)
            if gi is None or rnd == CHAPTER_FIX_ROUNDS:
                raise
            log.info("longform script-level problem (%s); rewriting only chapter %s", last_err[:160], gi + 1)
            others = [(b.get("voice") or "").strip() for k, g in enumerate(groups) if k != gi for b in g]
            used_openers = [k for k in (_opener_key(x) for x in others) if k]
            prev = [(b.get("voice") or "").strip() for b in groups[gi - 1]] if gi else []
            groups[gi] = write_chapter(
                channel, opp, signals, llm, chapters[gi] if gi < len(chapters) else {"title": f"Parte {gi + 1}"},
                index=gi, total=len(groups), prev_lines=prev, used_openers=used_openers,
                used_facts=used_facts, lang=lang, avoid_lines=avoid + others[-6:],
            )
            groups[gi] = verify_groups([groups[gi]], {"chapters": chapters[gi:gi + 1]}, signals, llm,
                                       lang=lang, channel=channel, only_wrong=True)[0]
            if adir:
                _dump_json(adir / f"chapter-{gi + 1:02d}.json", groups[gi])
    raise ValueError(last_err or "finalize failed")


def _dump_json(path: Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _is_final_short(msg: str) -> bool:
    return "too short for the 8-min path" in (msg or "")


def generate_extended(
    channel, opp: dict, signals: list[dict], llm, retries: int | None = None,
    checkpoint_dir: str | Path | None = None) -> dict:
    """Full 8-min path. Raises ValueError if it cannot produce a valid extended script.

    06-12-2026: an attempt that only falls short is not thrown away. Its chapters stay (`carry`) and the next attempt
    keeps expanding them section by section; finalize drops copied/unsourced sentences, so a script that was long
    enough before finalize is expanded again with the measured loss as extra margin (FINAL_ROUNDS). When the real
    sources run out the path stops at once with MaterialInsuficiente instead of regenerating from scratch."""
    from . import budget as bud
    from . import script as scr

    lang = getattr(channel, "language", None) or "es"
    plan = bud.plan_for(channel, signals)      # 02-12: honours the 8-12 min cap and the evergreen gate
    target = int(plan.get("target_seconds") or 540)
    last_err = "8-min path failed"
    attempts = EXTENDED_ATTEMPTS if retries is None else max(1, retries)
    ckpt_root = Path(checkpoint_dir) if checkpoint_dir else None
    if ckpt_root:
        ckpt_root.mkdir(parents=True, exist_ok=True)
        log.info("longform checkpoint dir %s", ckpt_root)
    _cap_call_timeout(llm)
    deadline = time.monotonic() + LONG_SCRIPT_SECONDS
    carry = None                                   # (outline, groups, used_facts) of an attempt that only fell short
    for attempt in range(attempts):
        if time.monotonic() > deadline:
            last_err = f"time cap of {LONG_SCRIPT_SECONDS // 60} min reached; last: {last_err[:200]}"
            log.warning("longform %s", last_err)
            break
        adir = (ckpt_root / f"attempt-{attempt + 1}") if ckpt_root else None
        if adir:
            adir.mkdir(parents=True, exist_ok=True)
        fail_mark = adir / "failed.json" if adir else None
        ready = adir / "script.json" if adir else None
        if fail_mark and fail_mark.exists():
            try:
                last_err = _load_json(fail_mark).get("error") or last_err
            except (OSError, json.JSONDecodeError, AttributeError):
                pass
            log.info("longform skipping already-failed attempt %s (%s)", attempt + 1, str(last_err)[:200])
            continue
        if ready and ready.exists():
            try:
                s = _load_json(ready)
                scr.finalize(s, channel, signals)
                s.setdefault("budget", plan)
                budg = dict(s.get("budget") or {})
                budg["longform"] = True
                budg["outline_chapters"] = list(s.get("longform_outline") or [])
                s["budget"] = budg
                log.info("longform resumed finished script from %s (%ss)", ready, s.get("estimated_seconds"))
                return s
            except (ValueError, KeyError, json.JSONDecodeError, TypeError, OSError) as e:
                log.warning("saved script unusable (%s); rebuilding wrap/finalize", e)
        state = None
        try:
            floor = extended_floor_seconds(target)
            if carry is not None:
                outline, groups, used_facts = carry
                carry = None
                log.info("longform attempt %s: keeping the best draft (%s chapters, ~%.0fs) and expanding it",
                         attempt + 1, len(groups), _estimate([v for g in groups for v in _voices(g)], lang))
            else:
                outline_path = adir / "outline.json" if adir else None
                outline = None
                if outline_path and outline_path.exists():
                    try:
                        outline = _load_json(outline_path)
                        err = validate_outline(outline, _facts(signals), target)
                        if err:
                            log.warning("saved outline invalid (%s); rebuilding", err)
                            outline = None
                        else:
                            log.info("longform resumed outline (%s chapters)", len(outline.get("chapters") or []))
                    except (ValueError, KeyError, json.JSONDecodeError, TypeError, OSError) as e:
                        log.warning("saved outline unusable (%s); rebuilding", e)
                        outline = None
                if outline is None:
                    outline = build_outline(channel, opp, signals, llm, target)
                    if outline_path:
                        _dump_json(outline_path, outline)
                chapters = outline["chapters"]
                budgets = chapter_budget(len(chapters), floor + 40, [len(c.get("facts") or []) for c in chapters])
                prev_lines: list[str] = []
                used_openers: list[str] = []
                used_facts = []
                groups = []
                for i, ch in enumerate(chapters):
                    ch_path = adir / f"chapter-{i + 1:02d}.json" if adir else None
                    beats = None
                    if ch_path and ch_path.exists():
                        try:
                            loaded = _load_json(ch_path)
                            beats = loaded if isinstance(loaded, list) else loaded.get("beats")
                            if not isinstance(beats, list):
                                raise ValueError("saved chapter is not a beats list")
                            title = ch.get("title") or f"Parte {i + 1}"
                            beats = _stamp_title(beats, title)
                            check_chapter(beats, channel, signals, prev_lines=prev_lines, lang=lang)
                            log.info("longform resumed chapter %s/%s from %s", i + 1, len(chapters), ch_path.name)
                        except (ValueError, KeyError, json.JSONDecodeError, TypeError, OSError) as e:
                            log.warning("saved chapter %s unusable (%s); rewriting", i + 1, e)
                            beats = None
                    if beats is None:
                        beats = write_chapter(
                            channel, opp, signals, llm, ch,
                            index=i, total=len(chapters),
                            prev_lines=prev_lines, used_openers=used_openers,
                            used_facts=used_facts, lang=lang, aim_seconds=budgets[i],
                        )
                        if ch_path:
                            _dump_json(ch_path, beats)
                            log.info("longform saved chapter %s/%s to %s", i + 1, len(chapters), ch_path.name)
                    voices = [(b.get("voice") or "").strip() for b in beats]
                    groups.append(beats)
                    prev_lines = voices
                    used_openers.extend(k for k in (_opener_key(v) for v in voices) if k)
                    used_facts.extend(ch.get("facts") or [])
                groups = verify_groups(groups, outline, signals, llm, lang=lang, channel=channel)
            state = (outline, groups, used_facts)
            wrap_path = adir / "wrap.json" if adir else None
            wrap = None
            margin = 30
            s = None
            for rnd in range(FINAL_ROUNDS):
                est = _estimate([v for g in groups for v in _voices(g)], lang)
                if est < floor + (8 if rnd == 0 else margin):
                    log.info("longform assembled ~%.1fs (~%d words), need at least %.0fs; expanding with real material "
                             "(round %s, margin %ss)", est, int(est * WPS.get(lang, 2.6)), floor, rnd + 1, margin)
                    info: dict = {}
                    groups = lengthen_groups(
                        channel, opp, signals, llm, outline, groups,
                        lang=lang, target_seconds=target, used_facts=used_facts,
                        margin=margin, deadline=deadline, info=info,
                    )
                    used_facts = list(info.get("used_facts") or used_facts)
                    groups = verify_groups(groups, outline, signals, llm, lang=lang, channel=channel, only_wrong=True)     # the new text too
                    est = _estimate([v for g in groups for v in _voices(g)], lang)
                    state = (outline, groups, used_facts)
                    if adir:
                        _dump_json(adir / "outline.json", outline)
                        for i, g in enumerate(groups):
                            _dump_json(adir / f"chapter-{i + 1:02d}.json", g)
                    if info:
                        log.info("longform expansion: %s -> %s s in %s passes (%s accepted, %s new chapters, %s unused facts left); stop: %s",
                                 info.get("start"), info.get("end"), info.get("passes"), info.get("accepted"),
                                 info.get("grown"), info.get("unused"), info.get("stop") or "meta")
                    if est < floor and info.get("exhausted"):
                        raise MaterialInsuficiente(
                            f"material insuficiente: ~{est:.0f} s habladas de {floor:.0f} s (~{int(est * WPS.get(lang, 2.6))} palabras) "
                            f"con {len(_facts(signals))} hechos reales ({info.get('unused', 0)} sin usar) en {len(groups)} capítulos; "
                            f"no se rellena ni se inventa ({info.get('stop')})")
                if wrap_path and wrap is None and wrap_path.exists():
                    try:
                        wrap = _load_json(wrap_path)
                        if not isinstance(wrap, dict) or not wrap.get("hooks"):
                            wrap = None
                    except (ValueError, json.JSONDecodeError, OSError):
                        wrap = None
                if wrap is None:
                    wrap = write_wrap(channel, opp, signals, llm, {"beats": [b for g in groups for b in g]}, lang)
                    wrap = verify_wrap(wrap, channel, signals, llm, lang)
                    if wrap_path:
                        _dump_json(wrap_path, wrap)
                try:
                    s = finalize_with_chapter_fixes(
                        channel, opp, signals, llm, outline, groups, wrap,
                        lang=lang, adir=adir, used_facts=used_facts,
                    )
                    break
                except ValueError as e:
                    if _is_final_short(str(e)) and rnd < FINAL_ROUNDS - 1 and time.monotonic() < deadline:
                        m = re.search(r"~(\d+(?:\.\d+)?) s spoken", str(e))
                        after = float(m.group(1)) if m else est
                        lost = max(0.0, est - after)
                        margin = max(margin + 20, int(lost) + 25)
                        log.info("longform finalize left ~%.0fs (it dropped ~%.0fs of copied/unsourced text); "
                                 "expanding again with a margin of %ss", after, lost, margin)
                        continue
                    raise
            if s is None:
                raise ValueError(f"too short for the 8-min path: finalize never reached {floor:.0f} s")
            s.setdefault("budget", plan)
            budg = dict(s.get("budget") or {})
            budg["longform"] = True
            budg["outline_chapters"] = list(s.get("longform_outline") or [])
            s["budget"] = budg
            if adir:
                _dump_json(adir / "script.json", s)
            log.info("longform script ready: %ss (~%d words), %s chapters, attempt %s",
                     s.get("estimated_seconds"), sum(len((x or "").split()) for x in (s.get("narration") or [])),
                     len(s.get("longform_outline") or []), attempt + 1)
            return s
        except MaterialInsuficiente as e:
            last_err = str(e)
            log.warning("%s", last_err[:400])
            if adir:
                _dump_json(adir / "failed.json", {"error": last_err, "attempt": attempt + 1})
            raise
        except (ValueError, KeyError, json.JSONDecodeError, TypeError) as e:
            last_err = str(e)
            log.warning("longform attempt %s/%s failed: %s", attempt + 1, attempts, last_err[:300])
            if adir:
                _dump_json(adir / "failed.json", {"error": last_err, "attempt": attempt + 1})
            if state is not None and (_is_final_short(last_err) or _is_short_error(last_err)):
                carry = state                       # keep the chapters: the next attempt expands them, it does not start over
            continue
    raise ValueError(f"8-min chapter-wise path failed after {attempts} attempts: {last_err}")
