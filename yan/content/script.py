"""Opportunity -> structured Short script (JSON), following the yt-script method:
five hooks scored, the best one kept, beats with ON SCREEN text, one payoff, one ask.

Hard rule enforced in code (not only in the prompt): every figure spoken in the video must
come from a claim whose source URL is in the research evidence. Otherwise validation fails.
"""
from __future__ import annotations

import hashlib
import logging
import json
import re
from datetime import date

from .hooks import lint_title, rank_hooks
from .llm import LLM, extract_json

log = logging.getLogger(__name__)

WPS = {"es": 2.7, "en": 2.6, "pt": 2.7, "it": 2.7, "de": 2.3, "fr": 2.7, "zh": 4.5}  # words(chars)/s

SYSTEM = """You write YouTube scripts for a faceless explainer channel (a vertical Short or a horizontal
long video, whichever the prompt asks for). Hit the target spoken length: a long video must not read like a
Short. You never invent facts, figures, quotes, testimonials or events. Every number or percentage you use
must be copied from the EVIDENCE list (the fact sentences, not just a source URL) and cited in "claims".
Inventing a figure and hanging it from a real URL is still inventing. If the evidence does not support a
line, do not write the line. Name only people, companies and products that appear in the EVIDENCE. Never
copy a sentence from the evidence: explain it in your own words. Do not repeat the same idea in two lines.
Output JSON only."""

PROMPT = """Channel: {channel_name} | language: {lang} | audience: {audience}
Voice and style: {style}
Words the channel never uses: {banned}
Target length: {min_s}-{max_s} seconds spoken (~{min_w}-{max_w} words in total). {length_note}

TOPIC: {topic}
ANGLE: {angle}

EVIDENCE (the only facts you may use):
{evidence}

Write in {lang_name}. Return JSON with exactly these keys:
{{
 "hooks": [5 different opening lines, 9-24 words each, each using a different hook formula:
           question, statistic, contradiction, "you are doing X wrong", consequence],
 "beats": [{beats_rule} objects {{"voice": "{voice_rule}", "on_screen": "max 5 words, different from voice",
            "visual": {{"type": "stat|statement|list|compare|question", "big": "max 3 words or a figure",
            "small": "max 8 words", "emoji": "ONE emoji that pictures this beat (different in every beat)",
            "items": ["only for type list: 2-4 items of max 4 words"],
            "query": "2-4 ENGLISH stock-video keywords, no brands, no real people"}}{chapter_rule}}}],
 "hook_emoji": "ONE emoji for the opening",
 "music_mood": "tech | upbeat | tension | calm  (what the story needs)",
 "cta": "{cta_rule}",
 "loop_line": {loop_rule},
 "titles": [{titles_rule}],
 "thumbnail_text": "max 3 words, NOT repeating the title",
 "thumbnail_sub": "2-5 words for a red label under the thumbnail headline: context, contrast or the open question (e.g. 'DE LAS CUEVAS AL ADN', '¿ACTIVISMO O DELITO?'); not repeating title or thumbnail_text; a figure only if it is in the EVIDENCE",
 "thumbnail_tag": "ONE of {thumb_tags} or \"\" (empty). HISTÓRICO / RÉCORD / OFICIAL / CONFIRMADO only if the EVIDENCE says so literally",
 "description": "2-3 sentences, then the sources as plain URLs",
 "tags": [8-12 search terms],
 "hashtags": [3 hashtags{hashtag_rule}],
 "claims": [{{"text": "the exact figure/fact as spoken", "source_url": "URL from EVIDENCE"}}]
}}
Visual rules: use at least 4 different visual types across the beats; "stat" needs a figure in "big" (e.g. "+369%"),
"compare" needs "A → B" or "A vs B" in "big", a year alone in "big" draws a timeline. Never repeat the same type twice in a row.
No channel intro, no "in this video", no greeting. The first beat starts doing what the hook promised.
{dates}
Hard rules:
- A number or percentage may be spoken only if it appears in the EVIDENCE facts. Never invent one.
- No two spoken lines may say the same thing (no near-paraphrases either).
- Anything dated before today has already happened: past tense. Never say «pasará», «próximo», «se espera» or «este jueves» of a date that is already past; say the calendar date.
- Titles entirely in {lang_name}: no English prefixes such as "Emerging Risks:". Product names may stay.
- The FIRST hook is built on a specific figure or named fact from the EVIDENCE, not a generic opener
  ("did you know", "hoy te traigo", "lo nuevo de…").
- Of the 5 hooks, one or two may follow the patterns «Todos quieren X, pero pocos saben cómo conseguirlo» (only when
  the beats really explain how) or «¿Crees que X cuesta más de N €?» (figure from the EVIDENCE); only where natural.
- A Short does not end by pointing to the description or the source, and does not repeat the headline: it ends on
  the closing question (cta) right after the last fact.
- For a long video: at least 3 different "chapter" titles (more on a longer video: about one every 45 s),
  each on the first beat of a section.
- In Spanish, use ¿…? and ¡…! wherever a question or exclamation is natural (at least one in the spoken lines;
  the voice is expressive and reads them well).
- Do not start two spoken lines with the same first words (vary the opener; do not begin several beats
  with the same name, e.g. "Emerging Risks…").
- Every beat must add a NEW fact from the EVIDENCE. No filler, no restating. If the sources do not
  support a longer runtime, write the shorter honest length — never pad to hit a clock.
- The opening hook should be specific and high-stakes enough to score 55+ (a concrete fact, a clear cost
  or consequence, addressed to the viewer)."""

# 03-12-2026 (dueño, muestra de Shorts atípicos): title patterns for Shorts only (yan/content/titles.py).
TITLE_RULE_SHORT = ("3 titles under 60 characters, subject in the first 3 words. Prefer, only where TRUE and natural "
                    "(never false clickbait, never abusive ALL CAPS, never invent a fact the EVIDENCE does not support): "
                    "(1) a direct curiosity or hypothesis question in simple language: «¿Por qué…?», «¿Qué pasaría si…?», "
                    "«¿Sabían los romanos…?»; (2) an unusual fact or unexpected finding stated plainly, copied from the "
                    "EVIDENCE: «El ser vivo más antiguo del mundo está en España»; (3) a visual promise of a demonstration "
                    "(«Así es como…», «Observa cómo…», «Filmó el Sol durante 3 años») ONLY if the story has a real process "
                    "the video can show — do not use this pattern for a still photo or an AI image")
TITLE_RULE_LONG = "3 titles under 60 characters, subject in the first 3 words"

# 03-12-2026 (dueño, YouTube Studio): a Short ends right after the key fact with a short opinion question.
CTA_RULE_SHORT = ("the LAST spoken line: ONE short question (6-14 words) that invites an opinion or a debate about this "
                  "very topic, e.g. «¿Pagarías 1.000 euros por ella o te pasas a PC? Te leo». It must NOT mention the "
                  "description, the source or a link, must NOT ask to subscribe or like, and must NOT repeat the headline "
                  "or summarise the story")

LONGFORM_MAX_BEATS = 150   # chapter-wise 8-min scripts (23-11: 51-53 beats were rejected by the 50 cap)
BEATS = {"short":(3, 7, "4-6", ""), "long": (6, 50, "10-40",
         ', "chapter": "short chapter title ONLY on the first beat of each section (about one section every 45 s)"')}

LANG_NAME = {"es": "Spanish (Spain)", "en": "English", "pt": "Brazilian Portuguese", "de": "German",
             "it": "Italian", "zh": "Simplified Chinese", "fr": "French"}


def evidence_block(signals: list[dict], limit: int = 12, max_chars: int = 9000) -> str:
    """Evidence for the prompt. Signals that carry facts go first; the block is capped so it fits the
    context window of a local model together with the instructions."""
    ranked = sorted(signals, key=lambda s: -len((s.get("extra") or {}).get("claims") or []))
    rows, used = [], 0
    for s in ranked[:limit]:
        claims = " ".join(f"({i + 1}) {c}" for i, c in enumerate((s.get("extra") or {}).get("claims") or []))
        m = ", ".join(f"{k}={v}" for k, v in (s.get("metrics") or {}).items() if v is not None)
        row = f"- [{s.get('published_at','')}] {s['title']} | FACTS: {claims or 'none, headline only'} | {m} | URL: {s.get('url','')}"
        if used + len(row) > max_chars and rows:
            break
        rows.append(row)
        used += len(row)
    return "\n".join(rows)


def pick_outro(channel, seed_text: str) -> list[dict]:
    """[outro] in channel.toml: every line in `always`, plus one of `extras` in ~`extra_chance` of the videos.
    The draw depends only on the hook, so re-rendering a video gives the same outro."""
    cfg = channel.get("outro") or {}
    norm = lambda o: {"say": o, "big": ""} if isinstance(o, str) else {"say": o.get("say", ""), "big": o.get("big", "")}
    out = [norm(o) for o in cfg.get("always", [])]
    extras = [norm(o) for o in cfg.get("extras", [])]
    if extras:
        h = int(hashlib.sha1(seed_text.encode("utf-8")).hexdigest()[:8], 16)
        if (h % 1000) / 1000 < float(cfg.get("extra_chance", 0.1)):
            out.append(extras[(h // 1000) % len(extras)])
    return [o for o in out if o["say"].strip()]


def _base55(r: dict) -> float:
    """The 55 'workable' bar is the scorer's own score: pattern points only rank, they never lift a hook over it."""
    return float((r.get("base_verdict") if r.get("pattern") else None) or r.get("verdict", 0) or 0)


def loop_enabled(channel) -> bool:
    """[format] loop_line = false: no closing sentence that repeats/sets up the hook (default: on)."""
    return bool(channel.get("format").get("loop_line", True))


def _date_rule(signals):
    from .longform import date_rule
    return date_rule(signals)


def build_prompt(channel, opp: dict, signals: list[dict]) -> str:
    lang = channel.language
    fmt = channel.get("format")
    min_s, max_s = fmt.get("min_seconds", 30), fmt.get("script_max_seconds") or fmt.get("max_seconds", 55)   # 06-12: script_max_seconds leaves room for a spoken song line (promo)
    wps = WPS.get(lang, 2.6)
    kind = "long" if fmt.get("kind") == "long" else "short"
    _, _, beats_rule, chapter_rule = BEATS[kind]
    target_s = int(fmt.get("target_seconds") or min_s)
    if kind == "long":
        from .budget import min_chapters
        length_note = (f"Aim for about {target_s} s — that is what the sources support. "
                       "Do not pad with restating or empty lines to hit the clock. "
                       f"Write about {min_chapters(target_s)} chapters.")
        if target_s >= 420:
            beats_rule = "16-40"
            length_note = (
                f"Aim for about {target_s} s (at least {_long_floor(target_s)} s) — "
                "that is what the sources support. Write 16-40 beats of 2-4 spoken sentences, "
                "each with a NEW fact. Do not stop around 4 minutes, and do not pad with restating. "
                f"Write about {min_chapters(target_s)} chapters."
            )
        hashtag_rule = ", none may be #shorts (this is a long 16:9 video, not a Short)"
        voice_rule = ("2-4 spoken sentences; this is a long 16:9 video, NOT a Short — "
                      "write enough beats to cover the distinct facts, without padding")
    else:
        length_note = ""
        hashtag_rule = ", first one #shorts"
        voice_rule = "1-2 spoken sentences"
    loop_rule = ('"last sentence that sets up the first line so the Short loops"' if loop_enabled(channel)
                 else '"" (leave empty: the video ends on the cta, it does not go back to the opening line)')
    cta_rule = ("one short ask, no 'like and subscribe' cliché" if kind == "long" else CTA_RULE_SHORT)
    titles_rule = (TITLE_RULE_LONG if kind == "long" else TITLE_RULE_SHORT)
    thumb_tags = (" / ".join(f"'{t}'" for t in THUMB_TAGS_ES.values()) if lang == "es" else "(none for this language)")
    return PROMPT.format(thumb_tags=thumb_tags, cta_rule=cta_rule, titles_rule=titles_rule, beats_rule=beats_rule, chapter_rule=chapter_rule, voice_rule=voice_rule, loop_rule=loop_rule,
        length_note=length_note, hashtag_rule=hashtag_rule,
        channel_name=channel.name, lang=lang, lang_name=LANG_NAME.get(lang, lang),
        audience=channel.get("channel", "audience", ""), style=channel.get("style", "tone", ""),
        banned=", ".join(channel.get("style", "banned_words", [])), min_s=min_s, max_s=max_s,
        min_w=int(min_s * wps), max_w=int(max_s * wps), topic=opp["topic"], angle=opp.get("angle", ""),
        evidence=evidence_block(signals, limit=(16 if kind=='long' else 12), max_chars=(14000 if kind=='long' else 9000)),
        dates=_date_rule(signals))


def _long_floor(target_s: int) -> int:
    from .budget import EXTENDED_MIN
    return EXTENDED_MIN if target_s >= EXTENDED_MIN else int(target_s * 0.9)


def _repair_prompt(draft: dict, err: str, channel, figures=None, signals=None) -> str:
    """Shorter follow-up: the full original prompt often fails to get a 14B model to fix a gate."""
    fmt = channel.get("format") or {}
    min_s, max_s = fmt.get("min_seconds", 30), fmt.get("script_max_seconds") or fmt.get("max_seconds", 55)
    wps = WPS.get(channel.language, 2.6)
    min_w, max_w = int(min_s * wps), int(max_s * wps)
    kind = "long" if fmt.get("kind") == "long" else "short"
    draft = {k: draft.get(k) for k in ("hooks", "beats", "cta", "titles", "thumbnail_text", "thumbnail_sub", "thumbnail_tag",
                                       "description", "tags", "hashtags", "claims", "hook_emoji",
                                       "music_mood", "loop_line") if k in draft}
    target_s = int(fmt.get("target_seconds") or min_s)
    if kind == "long" and target_s >= 420:
        aim_w = int(target_s * wps)
        floor_w = int(_long_floor(target_s) * wps)
        length = (
            f"You MUST write about {aim_w} spoken words (~{target_s} s) and at least {floor_w} words; "
            "16-40 beats of 2-4 sentences each, each with a NEW fact from the evidence. "
            "Do not stop around 4 minutes. Do not pad with restating. "
        )
    elif kind == "long":
        length = (f"You MUST have at least 10 beats and {min_w}-{max_w} spoken words ({min_s}-{max_s} seconds); "
                  "this is a long 16:9 video, not a Short. ")
    else:
        length = f"Keep the spoken length in {min_s}-{max_s} seconds ({min_w}-{max_w} words). "
    extra = ""
    if err and any(x in err.lower() for x in ("start with", "vary the first", "same words", "same idea")):
        extra = (
            "CRITICAL: do not repeat a sentence or an opener. "
            "The first two words of every spoken line must be different from the others. "
            "If a phrase like «la demanda» or a whole sentence appeared more than once, rewrite those lines "
            "so each one starts with a new subject, a figure, a name, or a question. "
        )
    if figures:
        shown = ", ".join(str(x) for x in list(figures)[:40])
        extra += (
            "Use ONLY these figures from the EVIDENCE (do not invent a nearby number, and do not write $199B "
            f"if the source says $200B): {shown}. "
        )
    if err and "missing or empty key" in err.lower():
        extra += "The previous JSON was incomplete; return EVERY required key, including cta, titles, hashtags and thumbnail_text. "
    return (
        "You already drafted this JSON script:\n"
        + json.dumps(draft, ensure_ascii=False, indent=1)
        + f"\n\nIt was rejected: {err}\n\n"
        "Return the COMPLETE JSON again (same keys). Fix the rejection; keep what is already valid. "
        + length + extra +
        "Rewrite any line that copies a source almost word for word (use your own words). "
        "No invented figures, no repeated ideas, titles in the channel language, "
        "and in Spanish use ¿…? and ¡…! naturally. Output JSON only. "
        + _date_rule(signals or [])
    )


def generate(channel, opp, signals, llm: LLM, *args, **kw):
    """Generate a script, enforce the hook floor, and flag weak originality/variety for editorial review."""
    s = _generate(channel, opp, signals, llm, *args, **kw)
    # Keep the configured hook floor as a real gate for Shorts and both long-form paths.
    # A topic with no usable hook after bounded rewrites must not reach rendering/upload.
    ensure_hook(s, channel, signals, llm)
    editorial_review(s, channel, opp)
    try:
        from . import closing
        closing.apply_series(s, channel, opp)
    except Exception as e:                    # never cost a script
        log.warning("series CTA skipped: %s", str(e)[:200])
    try:                                      # 06-12-2026 (el dueño): the Short ends suggesting one of his songs
        from . import promo
        promo.apply_promo(s, channel, opp)
    except Exception as e:
        log.warning("song suggestion skipped: %s", str(e)[:200])
    return s


# 06-12-2026 (dueño, referencias de Downloads/miniaturas): red label under the headline + an optional tag.
# The tag comes from a closed list; the strong ones need the EVIDENCE to say so (no misleading clickbait).
THUMB_TAGS_ES = {"historico": "¡HISTÓRICO!", "record": "RÉCORD", "oficial": "OFICIAL", "confirmado": "CONFIRMADO",
                 "explicado": "EXPLICADO", "mito": "MITO", "polemica": "POLÉMICA"}
THUMB_TAG_PROOF = {"historico": ("historic", "por primera vez", "nunca antes", "first time", "first ever", "record"),
                   "record": ("record",), "oficial": ("oficial", "official", "anuncia", "confirm"),
                   "confirmado": ("confirm",)}


def clean_thumbnail_extras(s: dict, signals: list[dict], lang: str) -> dict:
    """Validate the optional thumbnail_sub / thumbnail_tag; anything doubtful is emptied, never invented."""
    from . import quality
    head = _fold(s.get("thumbnail_text") or "").strip()
    sub = re.sub(r"\s+", " ", str(s.get("thumbnail_sub") or "")).strip().strip(".")
    if sub:
        words = sub.split()
        figs = quality.unsourced_figure_lines([sub], quality.evidence_figures(signals)) if _nums(sub) else []
        if (len(words) > 6 or len(sub) > 34 or figs or _fold(sub) == head
                or _fold(sub) in _fold(s.get("title") or "") or quality.foreign_lines([sub], lang)):
            log.info("thumbnail_sub descartado: %s", sub[:60])
            sub = ""
    s["thumbnail_sub"] = sub
    tag, raw = "", _fold(str(s.get("thumbnail_tag") or "")).strip(" ¡!¿?.")
    if lang == "es" and raw:
        key = next((k for k in THUMB_TAGS_ES if k == raw or raw.startswith(k)), None)
        if key:
            proof = THUMB_TAG_PROOF.get(key)
            ev = _fold(" ".join(_evidence_texts(signals)))
            if not proof or any(p in ev for p in proof):
                tag = THUMB_TAGS_ES[key]
            else:
                log.info("thumbnail_tag %s descartado: las fuentes no lo respaldan", key)
    s["thumbnail_tag"] = tag
    return s


EVERGREEN_ADDENDUM = (
    "\nEVERGREEN TOPIC: the source is a reference article, not news. The video must still be worth watching in a "
    "year. Build it around the question people actually SEARCH about this subject (how it works, why it happens, "
    "what went wrong, X vs Y, the myth most people believe) and answer it. Titles start with the concrete subject or "
    "that searched question; no 'hoy', 'esta semana', 'acaba de' or other news framing, and no dates relative to "
    "today. Do not narrate the article in order: pick the 3-5 most surprising facts.")


def evergreen_addendum(signals: list[dict]) -> str:
    """06-12-2026: evergreen topics arrive as bare Wikipedia titles («Placa base»); steer them to a search angle."""
    try:
        from ..research.evergreen import is_evergreen
        return EVERGREEN_ADDENDUM if is_evergreen(signals) else ""
    except Exception:
        return ""


def editorial_review(s: dict, channel, opp: dict) -> dict:
    """Flag scripts that miss the originality checks; pipeline.mark_hold blocks their auto-upload."""
    try:
        from . import variety
        if not variety.enabled(channel):
            s.pop("editorial_hold", None)
            return s
        if not getattr(channel, "slug", None):
            return s
        vcfg = variety.cfg(channel)
        recent = variety.recent_scripts(
            channel, int(vcfg["compare_last"]),
            exclude=(opp.get("fingerprint") or "")[:8] or None,
        )
        problems = _variety_problems(s, channel, recent, vcfg)
        existing = s.get("variety") or {}
        plan = {k: existing[k] for k in ("format", "hook_style", "order", "closing", "target_seconds")
                if k in existing}
        if not plan:
            plan = variety.plan(channel, opp.get("topic", ""), recent)
        s["variety"] = {**plan, **problems["info"]}
        # 06-12-2026: only real repetition (similarity with recent scripts) holds the upload. A missing
        # personal-take line is a warning: on the last 90 scripts it would have held 50 (0 for similarity),
        # halving output. [variety] hold_without_opinion = true makes it a hold too.
        strict = bool(vcfg.get("hold_without_opinion", False))
        blocking = [e for e in problems["errors"] if strict or not e.startswith("no line gives a personal take")]
        if problems["errors"]:
            s["variety"]["warnings"] = problems["errors"]
        if blocking:
            s["editorial_hold"] = {
                "reason": "El guion necesita una revisión editorial.",
                "reasons": blocking,
            }
        else:
            s.pop("editorial_hold", None)
    except Exception as e:
        # If the originality check cannot run, preserve the draft but keep it out of auto-publishing.
        log.warning("editorial variety check failed; holding for review: %s", str(e)[:200])
        s["editorial_hold"] = {
            "reason": "No se pudo completar la revisión editorial automática.",
            "reasons": [f"Error de revisión: {type(e).__name__}"],
        }
    return s


def _generate(channel, opp, signals, llm: LLM, retries: int | None = None,
             checkpoint_dir=None) -> dict:
    """Script for one video. With [variety] on (default), the prompt gets this video's format / hook style
    / order / length / closing (content/variety.py), and a script that passes the gates but has no personal
    line or is too close to one of the channel's recent scripts is rewritten. If every retry still fails
    the variety checks, the best draft is kept for editorial review and cannot be auto-published.

    If the format is long and the budget unlocks the 8-min path, the script is written chapter by
    chapter (`yan.content.longform`). If that path still fails, we fall back automatically to the
    default 90-300 s range for the same opportunity so the farm is never blocked by the 8-min path.

    06-12-2026: this wrapper was shadowed by a second `def _generate` (merge of 03-12), so [llm.long] (Qwen3.6-27B, 23-11)
    was never used for long scripts and the 14B ran them with the default 600 s timeout. The core is now `_generate_core`.
    The configured hook floor is applied by `generate()` after this shared short/long path returns.
    """
    if (channel.get("format") or {}).get("kind") == "long":
        from .llm import long_writer
        writer = long_writer(llm)
        if writer is not llm:
            try:
                return _generate_core(channel, opp, signals, writer, retries, checkpoint_dir)
            finally:
                writer.unload()
    return _generate_core(channel, opp, signals, llm, retries, checkpoint_dir)


def _generate_core(channel, opp, signals, llm, retries: int | None = None, checkpoint_dir=None) -> dict:
    if (channel.get("format") or {}).get("kind") == "long":
        try:
            from . import budget as bud
            try:
                from ..research.news import fetch_article
                signals = bud.harvest(signals, fetch=fetch_article)
            except Exception:
                signals = bud.harvest(signals)
            plan = bud.apply(channel, signals)
        except Exception:
            log.warning("budget plan failed", exc_info=True)
            plan = {}
        strict = bool((channel.get("format") or {}).get("require_extended"))
        if strict and not plan.get("extended"):
            # 02-12 (owner): a long video is 8 minutes or more, or it is not made (the topic becomes a Short)
            raise ValueError("the material does not support an 8-minute video: " + str(plan.get("reason") or "")[:300])
        if plan.get("extended"):
            try:
                from .longform import generate_extended
                return generate_extended(channel, opp, signals, llm, retries=retries,
                                         checkpoint_dir=checkpoint_dir)
            except Exception as e:
                if isinstance(e, (KeyboardInterrupt, SystemExit)):
                    raise
                if strict:          # no 90-300 s long video: the caller falls back to the Short
                    raise ValueError(f"8-min path failed: {str(e)[:400]}") from None
                log.warning("8-min path failed; falling back to 90-300 s: %s", str(e)[:400])
                try:
                    from . import budget as bud
                    fb_plan = bud.apply_default(channel, signals, reason=str(e))
                except Exception:
                    fb_plan = {"fallback": True, "fallback_reason": str(e)[:400],
                               "extended": False, "min_seconds": 90, "max_seconds": 300,
                               "target_seconds": 300}
                    fmt = channel.cfg.setdefault("format", {}) if hasattr(channel, "cfg") else {}
                    if fmt:
                        fmt["min_seconds"] = 90
                        fmt["max_seconds"] = 300
                        fmt["target_seconds"] = 300
                try:
                    s = _generate_standard(channel, opp, signals, llm, retries=6)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except Exception as fb_err:
                    log.warning("fallback 90-300 s also failed: %s", str(fb_err)[:400])
                    raise fb_err from None
                merged = dict(s.get("budget") or {})
                merged.update(fb_plan)
                merged["fallback"] = True
                merged["fallback_reason"] = str(e)[:400]
                merged["extended"] = False
                reason = merged.get("reason") or ""
                if "Fallback" not in reason:
                    merged["reason"] = (reason + " Fallback al rango 90-300s.").strip()
                s["budget"] = merged
                s["budget_fallback"] = True
                return s
    return _generate_standard(channel, opp, signals, llm, retries=retries)


def _generate_standard(channel, opp, signals, llm: LLM, retries: int | None = None) -> dict:
    """Single-shot JSON script (Shorts, and long videos in the default 90-300 s range)."""
    if retries is None:
        fmt = channel.get("format") or {}
        if fmt.get("kind") == "long":
            retries = 10 if int(fmt.get("target_seconds") or 0) >= 420 else 6
        else:
            retries = 2
    try:
        from .llm import tune_for_long_script
        target = int((channel.get("format") or {}).get("target_seconds") or 0)
        if hasattr(llm, "cfg"):
            llm.cfg = tune_for_long_script(llm.cfg, target)
    except Exception:
        pass
    prompt = build_prompt(channel, opp, signals)
    prompt += evergreen_addendum(signals)
    try:                                   # 06-12-2026: episodes of a guided series (yan/guide.py)
        from ..guide import guide_addendum
        prompt += guide_addendum(signals)
        from ..research.sequels import sequel_addendum
        prompt += sequel_addendum(signals)
    except Exception:
        pass
    var_plan, recent, vcfg = None, [], {}
    try:
        from . import variety
        if variety.enabled(channel) and getattr(channel, "slug", None):
            vcfg = variety.cfg(channel)
            recent = variety.recent_scripts(channel, int(vcfg["compare_last"]),
                                            exclude=(opp.get("fingerprint") or "")[:8] or None)
            var_plan = variety.plan(channel, opp.get("topic", ""), recent)
            prompt += variety.prompt_addendum(var_plan, bool(vcfg["require_opinion"]))
    except Exception:
        var_plan = None
    last_err, fallback, last_draft = None, None, None
    for _ in range(retries + 1):
        if last_err and last_draft:
            try:
                from .quality import evidence_figures
                figs = evidence_figures(signals)
            except Exception:
                figs = None
            p = _repair_prompt(last_draft, last_err, channel, figures=figs, signals=signals)
        elif last_err:
            p = prompt + "\n\nYour previous answer was rejected: " + last_err + ". Fix it."
        else:
            p = prompt
        try:
            s = extract_json(llm.complete(p, SYSTEM))
            last_draft = s
            try:
                from .repair import repair_script
                repair_script(s, channel, signals, llm)
            except Exception as rep_err:          # a repair problem must never cost the draft
                log.warning("repair step failed: %s", str(rep_err)[:200])
            finalize(s, channel, signals)
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            last_err = str(e)
            log.warning("script attempt failed: %s", last_err[:300])
            continue
        if s.get("hook_warning"):
            if fallback is None or hook_verdict(s) > hook_verdict(fallback):
                fallback = s                       # 02-12: the best hook of every attempt, not the first one
            last_err = s["hook_warning"]
            continue
        if var_plan is None:
            return s
        problems = _variety_problems(s, channel, recent, vcfg)
        s["variety"] = dict(var_plan)
        s["variety"].update(problems["info"])
        if not problems["errors"]:
            return s
        s["variety"]["warnings"] = problems["errors"]
        fallback = fallback or s
        last_err = "; ".join(problems["errors"])
    if fallback is not None:
        return fallback
    raise ValueError(f"script rejected after retries: {last_err}")


def _variety_problems(s: dict, channel, recent: list[dict], vcfg: dict) -> dict:
    from . import variety
    errors, info = [], {}
    if vcfg.get("require_opinion", True) and not variety.has_opinion(s["narration"], channel.language):
        errors.append("no line gives a personal take or context in first person (e.g. 'para mí...', 'ojo, porque...')")
    fixed = [o["say"] for o in s.get("outro", [])]
    bad, sim, who = variety.too_similar(s["narration"], recent, float(vcfg.get("similarity_max", 0.25)), fixed)
    info["similarity"] = {"max": sim, "closest": who}
    if bad:
        errors.append(f"too similar to the channel's recent video {who} (overlap {sim}): change the structure, "
                      "the opening words and the phrasing")
    return {"errors": errors, "info": info}


NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _nums(t: str) -> set[str]:
    return {n.replace(".", "").replace(",", "") for n in NUM.findall(t)}


def _fold(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", t.lower())
    return "".join(c for c in t if not unicodedata.combining(c))


_WORD = re.compile(r"[^\W_]+(?:[-'’][^\W_]+)*")


def _evidence_texts(signals: list[dict]) -> list[str]:
    out = []
    for x in signals:
        out.append(x.get("title", ""))
        ex = x.get("extra") or {}
        out += [c if isinstance(c, str) else c.get("text", "") for c in ex.get("claims") or []]
        out += [n.get("title", "") for n in ex.get("news") or []]
    return out


def copied_lines(narration: list[str], signals: list[dict], lang: str, n: int = 10) -> list[str]:
    """Lines sharing `n` consecutive words with a source sentence (same language only, by construction)."""
    if lang in ("zh", "ja"):
        n, tok = 18, (lambda t: [c for c in _fold(t) if not c.isspace() and c.isalnum()])
    else:
        tok = lambda t: _WORD.findall(_fold(t))  # noqa: E731
    grams = set()
    from ..research.news import is_list_fact
    for t in _evidence_texts(signals):
        if is_list_fact(t):      # a list of names is not prose: saying it in the same order is not copying
            continue
        w = tok(t)
        grams |= {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}
    bad = []
    for line in narration:
        w = tok(line)
        if any(tuple(w[i:i + n]) in grams for i in range(len(w) - n + 1)):
            bad.append(line)
    return bad


# words a script may capitalise without them being a claim about the world
_GENERIC = set("""internet ia ai pc usb wifi wi-fi web app apps online tv hd europa europe españa spain eeuu
estados unidos usa united states china asia américa america latinoamérica méxico mexico argentina brasil brazil
portugal italia italy alemania germany deutschland francia france reino uk japón japan india corea korea taiwán
taiwan rusia russia monday tuesday wednesday thursday friday saturday sunday january february march april may
june july august september october november december english spanish chinese european american""".split())


def extra_known(channel) -> set[str]:
    words = [channel.name, channel.get("channel", "niche", ""), channel.get("style", "channel_badge", "")]
    words += channel.get("research", "keywords", []) + channel.get("research", "seed_topics", [])
    words += list((channel.get("voice", "lexicon", {}) or {}).keys())
    return {w for t in words for w in _WORD.findall(_fold(str(t)))}


def ungrounded_names(narration: list[str], signals: list[dict], known: set[str], lang: str) -> list[str]:
    """Capitalised words (names, brands, acronyms) spoken in the video that appear in no source.
    Sentence-initial words are ignored. Not applied to German (every noun is capitalised) or CJK."""
    if lang in ("de", "zh", "ja"):
        return []
    ev = set(known) | {_fold(g) for g in _GENERIC}
    for t in _evidence_texts(signals):
        for x in _WORD.findall(_fold(t)):      # "Counter-Strike" and "Man’s" in the source also give their parts
            ev |= {x, *(p for p in re.split(r"[-'’]", x) if len(p) > 1)}
    out = []
    for line in narration:
        for sent in re.split(r"(?<=[.!?…:])\s+|^[¿¡\"'«“(]+", line):
            words = _WORD.findall(sent)
            for w in words[1:]:
                if len(w) < 3 or not w[0].isupper():
                    continue
                if re.fullmatch(r"[A-Z]{2,}s", w):      # RPGs -> RPG
                    w = w[:-1]
                parts = [p for p in re.split(r"[-'’]", _fold(w)) if len(p) > 1]   # "Baldur's" -> baldur
                if not all(p in ev or p.isdigit() for p in parts) and w not in out:
                    out.append(w)
    return out


VISUAL_TYPES = ("stat", "statement", "list", "compare", "question")
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2190-\u2BFF\u3030\u303D\u3297\u3299\u00A9\u00AE\u203C\u2049\u2122\u2139]")


def _text(x) -> str:
    if x is None:
        return ""
    if isinstance(x, (list, tuple)):
        return " ".join(_text(i) for i in x)
    if isinstance(x, dict):
        return _text(x.get("text") or x.get("voice") or "")
    return re.sub(r"\s+", " ", str(x)).strip()


def _list(x, sep=r"[,;\n]") -> list[str]:
    if isinstance(x, str):
        x = re.split(sep, x)
    if not isinstance(x, (list, tuple)):
        return []
    return [t for t in (_text(i) for i in x) if t]


def _emoji(x) -> str:
    """The first emoji of the field (with its modifiers), or '' when the model wrote words instead."""
    t = _text(x)
    m = _EMOJI.search(t)
    if not m:
        return ""
    end = m.end()
    while end < len(t) and (t[end] in "\ufe0f\u200d" or 0x1F3FB <= ord(t[end]) <= 0x1F3FF or (t[end - 1] == "\u200d" and _EMOJI.match(t[end]))):
        end += 1
    return t[m.start():end]


def sanitize(s: dict) -> dict:
    """Coerce a model's answer into the schema the renderer expects. Local models return a string where a
    list was asked, null for an empty field or an unknown visual type; none of that may crash a render
    at 3 a.m. Missing REQUIRED content is not invented here: finalize() rejects it."""
    if not isinstance(s, dict):
        raise ValueError("the answer is not a JSON object")
    s["hooks"] = _list(s.get("hooks"), r"\n")
    s["titles"] = _list(s.get("titles"), r"\n")
    s["tags"] = _list(s.get("tags"))
    s["hashtags"] = [h if h.startswith("#") else "#" + h for h in _list(s.get("hashtags"), r"[,;\s]+")]
    for k in ("cta", "thumbnail_text", "thumbnail_sub", "thumbnail_tag", "description", "loop_line"):
        if k in s:
            d = s[k]
            if k == "description" and isinstance(d, (list, tuple)):     # the model answered paragraphs as a list
                d = "\n".join(_text(x) for x in d)
            s[k] = _text(d) if k != "description" else str(d or "").strip()
    beats = []
    for b in s.get("beats") if isinstance(s.get("beats"), list) else []:
        if isinstance(b, str):
            b = {"voice": b}
        if not isinstance(b, dict) or not _text(b.get("voice")):
            continue
        v = b.get("visual")
        v = {"type": v} if isinstance(v, str) else (v if isinstance(v, dict) else {})
        vis = {"type": _text(v.get("type")).lower() if _text(v.get("type")).lower() in VISUAL_TYPES else "statement",
               "big": _text(v.get("big"))[:40], "small": _text(v.get("small"))[:90], "query": _text(v.get("query"))[:80]}
        if _emoji(v.get("emoji")):
            vis["emoji"] = _emoji(v.get("emoji"))
        items = [i[:40] for i in _list(v.get("items"))][:4]
        if items:
            vis["items"] = items
        nb = {"voice": _text(b["voice"]), "on_screen": _text(b.get("on_screen"))[:60], "visual": vis}
        if not vis["big"]:    # a scene needs something to show: the on-screen text, else the first words spoken
            vis["big"] = " ".join(nb["on_screen"].split()[:4]) or " ".join(nb["voice"].split()[:3]).strip(" .,;:¿?¡!")
            vis["type"] = "list" if items else "statement"
        if _text(b.get("chapter")):
            nb["chapter"] = _text(b["chapter"])
        beats.append(nb)
    s["beats"] = beats
    if "hook_emoji" in s:
        s["hook_emoji"] = _emoji(s["hook_emoji"]) or "🤯"
    s["claims"] = [{"text": _text(c.get("text")), "source_url": _text(c.get("source_url"))}
                   for c in (s.get("claims") if isinstance(s.get("claims"), list) else []) if isinstance(c, dict)]
    return s


def finalize(s: dict, channel, signals: list[dict]) -> dict:
    """Validate, pick hook + title with the vendored scorers, compute narration. Raises ValueError."""
    lang = channel.language
    sanitize(s)
    for k in ("hooks", "beats", "cta", "titles", "thumbnail_text", "description", "tags", "hashtags"):
        if not s.get(k):
            raise ValueError(f"missing or empty key '{k}'")
    lo, hi, _, _ = BEATS["long" if channel.get("format").get("kind") == "long" else "short"]
    if s.get("longform_outline"):
        hi = max(hi, LONGFORM_MAX_BEATS)   # 8-min path: 8-12 chapters x ~5 beats can exceed the 90-300 s cap of 50
    if len(s["hooks"]) < 3 or not (lo <= len(s["beats"]) <= hi):
        raise ValueError(f"need >=3 hooks and {lo}-{hi} beats")

    from . import closing
    closing.fix_cta(s, channel)
    from . import quality
    if lang == "es":
        s["titles"] = quality.polish_titles(s["titles"], lang)
        if s.get("thumbnail_text"):
            s["thumbnail_text"] = quality.strip_english_prefix(s["thumbnail_text"])
    clean_thumbnail_extras(s, signals, lang)

    ranked = rank_hooks(s["hooks"], lang, channel_slug=getattr(channel, "slug", None))
    s["hook_scores"] = ranked
    hook_err = None
    s["hook"] = ranked[0]["hook"]
    valid, first_err = [], None
    for r in ranked:
        err = quality.hook_problems(r["hook"], signals, lang)
        if err:
            first_err = first_err or err
        else:
            valid.append(r)
    if valid:
        # prefer a hook that does not restate the first beat (line 0 vs line 1)
        voices = [(b.get("voice") or "") for b in (s.get("beats") or []) if (b.get("voice") or "").strip()]
        if voices:
            fresh = [r for r in valid if not any(quality.duplicate_pairs([r["hook"], v]) for v in voices)]
            if fresh:
                valid = fresh
        # prefer a hook that reaches the workable score of 55 when one exists
        good = [r for r in valid if _base55(r) >= 55]
        chosen = (good or valid)[0]
        s["hook"] = chosen["hook"]
        s["hook_choice"] = {"chosen": chosen.get("verdict"), "top_candidate": ranked[0].get("verdict"),
                            "skipped": [{"hook": r["hook"][:120], "verdict": r.get("verdict"),
                                         "why": quality.hook_problems(r["hook"], signals, lang) or "repite la primera frase"}
                                        for r in ranked if r.get("verdict", 0) > chosen.get("verdict", 0)][:5]}
        if _base55(chosen) < 55:
            s["hook_warning"] = (
                f"the hook scores {chosen['verdict']} (aim for 55+ if feasible); "
                "write a more specific, higher-stakes opening around a concrete fact from the EVIDENCE")
        else:
            s.pop("hook_warning", None)
    else:
        hook_err = first_err
        s.pop("hook_warning", None)
    # if every hook is generic we still keep the top-scored one, then raise after the
    # duration check so "too short" stays the error that test_script_too_short expects
    # chapter titles are checked after we know the spoken duration (they scale with length)

    kind_now = "long" if channel.get("format").get("kind") == "long" else "short"
    if kind_now == "short":
        from . import titles as titlepat
        titles = titlepat.rank_titles(s["titles"], s.get("thumbnail_text"), lang,
                                      evidence={"signals": signals, **s})
    else:
        titles = [lint_title(t, s["thumbnail_text"], lang) for t in s["titles"]]
        titles.sort(key=lambda r: -r["score"])
    s["title_scores"] = titles
    s["title"] = titles[0]["title"][:100]

    lines = [s["hook"]] + [b["voice"] for b in s["beats"]] + [s["cta"]]
    if s.get("loop_line") and loop_enabled(channel):
        lines.append(s["loop_line"])
    s["narration"] = [ln.strip() for ln in lines if ln and ln.strip()]

    # --- fact gate: every spoken figure must appear in the EVIDENCE text itself (titles + fact list).
    # A claim that cites a real URL but invents a figure (the «50%» case) is dropped, and the line is rejected.
    # A figure the writer forgot to list is tied automatically to the source that actually states it.
    from . import quality
    urls = {x.get("url") for x in signals if x.get("url")}
    s["claims"] = [c for c in s["claims"] if isinstance(c, dict) and c.get("source_url") in urls and c.get("text")]
    allowed = quality.evidence_figures(signals)
    invented = quality.claims_with_invented_figures(s["claims"], allowed)
    s["claims"] = [c for c in s["claims"] if c not in invented]
    extra_lines = [s.get("title") or "", s.get("thumbnail_text") or "", s.get("description") or ""]
    extra_lines += [b.get("on_screen") or "" for b in s.get("beats") or []]
    extra_lines += [(b.get("visual") or {}).get("big") or "" for b in s.get("beats") or []]
    bad = quality.unsourced_figure_lines(s["narration"] + extra_lines, allowed)
    if bad:
        ln, figs = bad[0]
        raise ValueError(f"figures spoken that are in no source of the EVIDENCE: {figs} (line: {ln[:120]})")
    # tie any evidence figure that is spoken but not yet listed in claims
    claimed = set().union(*(_nums(c["text"]) for c in s["claims"])) if s["claims"] else set()
    spoken = set().union(*(_nums(x) for x in s["narration"]))
    missing = {n for n in (spoken & allowed) - claimed if len(n) > 1 or n not in "0123456789"}
    for x in signals:
        if not missing or not x.get("url"):
            continue
        ex = x.get("extra") or {}
        for fact in [c if isinstance(c, str) else c.get("text", "") for c in ex.get("claims") or []] + [x.get("title", "")]:
            hit = _nums(fact) & missing
            if hit:
                s["claims"].append({"text": fact[:200], "source_url": x["url"], "auto": True})
                missing -= hit

    # --- language gate: a source in Catalan or English must not leak into a Spanish voice-over
    from .quality import foreign_lines
    from .repair import split_sentences
    foreign = foreign_lines([x for ln in s["narration"] for x in split_sentences(ln)], lang)
    if foreign:
        raise ValueError(f"write everything in {LANG_NAME.get(lang, lang)}; these sentences are in another language: {foreign[:2]}")

    # --- originality gate: no spoken line may reuse a run of words from a source
    copied = copied_lines(s["narration"], signals, lang)
    if copied:
        raise ValueError(f"these lines copy a source almost word for word, rewrite them in your own words: {copied[:2]}")

    # --- grounding gate: names that are in no source are probably invented
    unknown = ungrounded_names(s["narration"], signals, extra_known(channel), lang)
    s["grounding"] = {"names_not_in_evidence": unknown}
    tol = int(channel.get("strategy", "max_ungrounded_names", 3))
    if tol >= 0 and len(unknown) > tol:
        raise ValueError(f"these names are not in the EVIDENCE, remove them or use the names the evidence uses: {unknown[:8]}")

    # --- channel outro: fixed lines (e.g. "the source is in the comments") + now and then one extra
    s["outro"] = pick_outro(channel, s["hook"])
    if getattr(channel, "language", None) == "es" and getattr(channel, "slug", None):
        from . import variety           # the fixed "source in the description" line, in other words each time
        if variety.enabled(channel):
            s["outro"] = variety.vary_outro(s["outro"], "es", s["hook"])
    s["narration"] += [o["say"] for o in s["outro"]]

    from . import budget as bud
    kind = channel.get("format").get("kind", "short")
    skip_fixed = [s.get("cta") or ""] + [o["say"] for o in s.get("outro") or []]
    if kind == "long":
        filler = bud.filler_lines(s["narration"], signals, skip=skip_fixed, lang=lang)
        # hook is index 0; beats follow; drop filler beats when enough would remain
        lo, hi, _, _ = BEATS["long"]
        drop = [i for i in filler if 1 <= i <= len(s["beats"])]
        if drop:
            keep = [j for j in range(len(s["beats"])) if (j + 1) not in drop]
            lines = [s["hook"]] + [s["beats"][j]["voice"] for j in keep] + [s["cta"]]
            if s.get("loop_line") and loop_enabled(channel):
                lines.append(s["loop_line"])
            new_narr = [ln.strip() for ln in lines if ln and ln.strip()]
            new_narr += [o["say"] for o in s["outro"]]
            wps = WPS.get(lang, 2.6)
            nwords = sum(len(x.split()) for x in new_narr) if lang not in ("zh", "ja") else sum(len(x) for x in new_narr)
            est = nwords / wps
            min_s = float((channel.get("format") or {}).get("min_seconds", 30))
            if len(keep) < lo or est < min_s * 0.8:
                raise ValueError(
                    "beats without a new fact (filler/restating): "
                    + " / ".join(f"«{s['narration'][i][:80]}»" for i in drop[:3])
                    + "; rewrite them with a NEW fact from the EVIDENCE, do not pad")
            s["beats"] = [s["beats"][j] for j in keep]
            s["narration"] = new_narr
            s["budget_trimmed"] = len(drop)

    words = sum(len(x.split()) for x in s["narration"]) if lang not in ("zh", "ja") else sum(len(x) for x in s["narration"])
    s["estimated_seconds"] = round(words / WPS.get(lang, 2.6), 1)
    fmt = channel.get("format")
    if s["estimated_seconds"] > fmt.get("max_seconds", 55) * 1.15:
        raise ValueError(f"too long: ~{s['estimated_seconds']} s spoken, the maximum is {fmt.get('max_seconds', 55)} s")
    if s["estimated_seconds"] < fmt.get("min_seconds", 30) * 0.8:
        raise ValueError(f"too short: ~{s['estimated_seconds']} s spoken, the minimum is {fmt.get('min_seconds', 30)} s; "
                         "write fuller beats")
    if hook_err:
        raise ValueError(hook_err)

    if kind == "long":
        plan = bud.plan_for(channel, signals)
        # honor an in-memory cap already applied (the 90-300 fallback must not
        # be re-opened just because the sources could have unlocked 8 min)
        fmt_now = channel.get("format") or {}
        cap_now = int(fmt_now.get("max_seconds") or 0)
        if cap_now and cap_now <= bud.DEFAULT_MAX and plan.get("extended"):
            plan = dict(plan)
            plan["extended"] = False
            plan["max_seconds"] = cap_now
            plan["target_seconds"] = int(fmt_now.get("target_seconds") or min(plan.get("target_seconds") or cap_now, cap_now))
        used, total = bud.fact_coverage(s["narration"], signals)
        basis = bud.coverage_basis(total, plan.get("target_seconds") or 540)
        plan = {**plan, "facts_used": used, "facts_total": total, "facts_basis": basis,
                "estimated_seconds": s["estimated_seconds"]}
        s["budget"] = plan
        if plan.get("extended") and used / basis < 0.5:
            need_n = max(1, (basis + 1) // 2)
            raise ValueError(
                f"only {used} of {total} evidence facts appear in the script "
                f"(need at least {need_n} of the {basis} the target requires); "
                "cover more of them (do not pad with restating)")
        if plan.get("extended"):
            floor = bud.EXTENDED_MIN      # 8:00 real is the minimum for mid-roll ads, never 90 % of it
            if s["estimated_seconds"] < floor:
                raise ValueError(
                    f"too short for the 8-min path: ~{s['estimated_seconds']} s spoken, "
                    f"the sources support {plan['target_seconds']} s "
                    f"(need at least {int(floor)} s). "
                    "Write fuller beats (2-4 sentences) that cover MORE unused facts from the EVIDENCE; "
                    "do not pad with restating or empty lines")
        if plan.get("extended") and not s.get("longform_outline"):
            bud.assign_chapters(s, s["estimated_seconds"])
        ch_err = quality.chapter_problems(s, "long", s["estimated_seconds"])
        if ch_err:
            raise ValueError(ch_err)
        s["hashtags"] = _scrub_shorts(s.get("hashtags") or [])
        s["tags"] = _scrub_shorts(s.get("tags") or [])
        if s.get("description"):
            s["description"] = _SHORTS_TAG_RE.sub("", s["description"]).strip()

    # --- no repeated / near-duplicate spoken lines (after the outro is attached)
    from . import quality
    dups = quality.duplicate_pairs(s["narration"], skip=[o["say"] for o in s.get("outro") or []])
    if dups:
        i, j, a, b = dups[0]
        raise ValueError(f"lines {i} and {j} repeat the same idea; rewrite one of them: «{a[:80]}» / «{b[:80]}»")
    opener_err = bud.repeated_openers(s["narration"], skip=skip_fixed)
    if opener_err:
        raise ValueError(opener_err)
    punct = quality.punctuation_problems(s["narration"], lang)
    if punct:
        raise ValueError(punct)
    return s


_SHORTS_RE = re.compile(r"(?i)#?shorts\b")
_SHORTS_TAG_RE = re.compile(r"(?i)#shorts\b")


def _scrub_shorts(items: list[str]) -> list[str]:
    """#shorts belongs on vertical teasers, never on a long 16:9 video."""
    out = []
    for x in items:
        if _SHORTS_RE.fullmatch((x or "").strip().lstrip("#")) or _fold(x or "") in {"shorts", "short", "youtubeshorts"}:
            continue
        if _SHORTS_RE.search(x or ""):
            x = _SHORTS_RE.sub("", x).strip()
            if not x:
                continue
        out.append(x)
    return out


# ------------------------------------------------------------------ hook gate (02-12-2026, owner)
# «Elegir siempre el mejor gancho y descartar los de menos de 45»: the best usable hook is always the
# one spoken; if it scores below [hooks] min_score, only the hooks are written again (bounded); if no
# usable hook reaches it, the script is rejected (ValueError -> the factory retries the topic once,
# then drops it). The score compared with the minimum is the scorer's own (before Analytics points).
HOOK_DEFAULTS = {"min_score": 45, "regen_attempts": 3, "candidates": 6,   # set min_score = 0 explicitly to disable
                 # 06-12-2026: opening rotation. 159 of the last 240 hooks were questions and «¿Crees que…» opened
                 # 7 of motor-es' last 40: an opening (first two words) used >= opening_max_repeats times in the
                 # channel's last opening_window hooks is rewritten (only the hook; the video is never dropped for it).
                 "rotate_openings": True, "opening_window": 10, "opening_max_repeats": 2}

HOOK_PROMPT = """You write the FIRST spoken line (the hook) of a YouTube video in {lang_name}. The rest of the video is
already written. Title: {title}
First lines of the video:
{lines}
FACTS you may use (only these figures and names; never invent a number):
{facts}
These hooks were rejected (too weak or breaking a rule), do not repeat them:
{tried}
Write {n} NEW, different hooks. Every hook must:
- be ONE sentence of 10-22 words in {lang_name};
- hang on ONE concrete figure or name from the FACTS;
- speak to the viewer: «tú», «te» or «tu» within the first six words;
- say what is at stake for the viewer: what it costs, what they pay, lose or risk, what changes before/after
  (words such as «pagas», «cuesta», «pierdes», «riesgo», «antes de», «nunca»);
- open a curiosity gap the video closes, without answering it. Vary the FORM across the {n} hooks: a question
  («¿Por qué…?», «¿Cómo…?», «¿Qué…?»), a surprising figure stated flat, a contradiction («X, pero Y»), a consequence
  («Si…, pagas…») or, where it fits naturally, one of the two PATTERNS below;
- not start with «¿Sabías que», «Hoy», «Lo nuevo de», and not repeat the first line of the video;
- not start with these openings, already overused in this channel's recent videos: {avoid}.
PATTERNS (for some of the {n} hooks, only if they fit the FACTS and sound natural spoken; never clickbait that the
video does not deliver; the minimum score still applies):
- SECRET + USE: «Todos quieren el baile de Vicky, pero pocos saben cómo conseguirlo» (the video explains how).
- DIRECT QUESTION WITH A FIGURE OR PRICE: «¿Crees que la próxima consola cuesta más de 1.000 €?» (figure from FACTS).
Return JSON only: {{"hooks": ["...", "..."]}}"""


def hook_cfg(st: dict | None = None) -> dict:
    if st is None:
        from ..config import settings
        st = settings()
    return {**HOOK_DEFAULTS, **(st.get("hooks") or {})}


def _base(r: dict | None) -> float:
    r = r or {}
    return float(r.get("base_verdict", r.get("verdict", 0)) or 0)


def _chosen_row(s: dict) -> dict | None:
    return next((r for r in s.get("hook_scores") or [] if r.get("hook") == s.get("hook")), None)


def hook_verdict(s: dict) -> float:
    """Score of the hook a script actually speaks (scorer's own, without Analytics points)."""
    return _base(_chosen_row(s))


def usable_hooks(cands: list[str], s: dict, channel, signals: list[dict]) -> list[dict]:
    """Ranked candidates that pass the same rules as a hook chosen by finalize()."""
    from . import quality
    lang = channel.language
    voices = [(b.get("voice") or "") for b in s.get("beats") or [] if (b.get("voice") or "").strip()]
    allowed = quality.evidence_figures(signals)
    known = extra_known(channel)
    tol = int(channel.get("strategy", "max_ungrounded_names", 3))
    already = set((s.get("grounding") or {}).get("names_not_in_evidence") or [])
    out = []
    for r in rank_hooks(cands, lang, channel_slug=getattr(channel, "slug", None)):
        h = r["hook"]
        n = len(h.split())
        if not 6 <= n <= 30:
            continue
        if quality.hook_problems(h, signals, lang) or quality.unsourced_figure_lines([h], allowed):
            continue
        if any(quality.duplicate_pairs([h, v]) for v in voices):
            continue
        if quality.foreign_lines([h], lang) or copied_lines([h], signals, lang):
            continue
        if tol >= 0 and len(already | set(ungrounded_names([h], signals, known, lang))) > tol:
            continue
        if lang == "es" and quality.punctuation_problems([h, "¿Y tú?"], lang):
            continue
        out.append(r)
    return out


def _swap_hook(s: dict, row: dict, channel) -> None:
    old = s.get("hook")
    s["hook"] = row["hook"]
    nar = s.get("narration") or []
    if nar and nar[0] == old:
        nar[0] = row["hook"]
    elif nar:
        nar.insert(0, row["hook"])
    s["hook_scores"] = sorted([r for r in s.get("hook_scores") or [] if r.get("hook") != row["hook"]] + [row],
                              key=lambda r: -r.get("verdict", 0))
    lang = channel.language
    words = sum(len(x.split()) for x in nar) if lang not in ("zh", "ja") else sum(len(x) for x in nar)
    s["estimated_seconds"] = round(words / WPS.get(lang, 2.6), 1)
    if _base55(row) >= 55:
        s.pop("hook_warning", None)


def _opening(hook: str) -> str:
    """First two words of a hook, folded (accents, case, ¿¡ dropped): «¿Crees que…» -> «crees que»."""
    return " ".join(_WORD.findall(_fold(hook or ""))[:2])


def overused_openings(channel, s: dict | None = None, st: dict | None = None) -> set[str]:
    """Openings used >= opening_max_repeats times in the channel's last opening_window scripts (this script
    excluded). Empty when rotation is off, for zh/ja, or when the history cannot be read."""
    c = hook_cfg(st)
    if not c.get("rotate_openings", True) or channel.language in ("zh", "ja") or not getattr(channel, "slug", None):
        return set()
    try:
        from . import variety
        mine = (s or {}).get("hook")
        recent = [x for x in variety.recent_scripts(channel, int(c.get("opening_window", 10)) + 1)
                  if x.get("hook") and x.get("hook") != mine][: int(c.get("opening_window", 10))]
    except Exception as e:
        log.warning("hook opening history unavailable: %s", str(e)[:160])
        return set()
    from collections import Counter
    counts = Counter(_opening(x["hook"]) for x in recent)
    return {o for o, k in counts.items() if o and k >= int(c.get("opening_max_repeats", 2))}


def _hook_prompt(s: dict, channel, signals: list[dict], tried: list[str], n: int,
                 avoid: set[str] | None = None) -> str:
    facts = [c.get("text", "") for c in s.get("claims") or [] if isinstance(c, dict) and c.get("text")]
    if len(facts) < 6:
        for x in signals:
            ex = x.get("extra") or {}
            facts += [c if isinstance(c, str) else c.get("text", "") for c in ex.get("claims") or []]
            facts.append(x.get("title", ""))
    facts = [f.strip()[:220] for f in dict.fromkeys(facts) if f and f.strip()][:14]
    lines = (s.get("narration") or [])[1:4]
    return HOOK_PROMPT.format(lang_name=LANG_NAME.get(channel.language, channel.language),
                              title=s.get("title", ""), lines="\n".join(f"- {x}" for x in lines),
                              facts="\n".join(f"- {f}" for f in facts) or "- (see the lines)",
                              tried="\n".join(f"- {h}" for h in tried[-12:]) or "- (none)", n=n,
                              avoid=", ".join(f"«{o}…»" for o in sorted(avoid or ())) or "(none)")


def ensure_hook(s: dict, channel, signals: list[dict], llm, st: dict | None = None) -> dict:
    """Best usable hook >= [hooks] min_score, or ValueError. Only hooks are rewritten (cheap).
    A hook whose opening is overused in the channel's recent videos is also rewritten; if no fresh opening
    reaches the minimum, the original hook stays (repetition alone never drops a video)."""
    c = hook_cfg(st)
    floor = float(c.get("min_score") or 0)
    if floor <= 0 or channel.language in ("zh", "ja"):
        # These cases do not use the scorer; discard a possibly stale result copied from another script.
        s.pop("hook_gate", None)
        return s
    cur = _chosen_row(s)
    start = _base(cur)
    avoid = overused_openings(channel, s, st)
    stale = lambda r: bool(r) and _opening(r["hook"]) in avoid   # noqa: E731
    gate = {"min_score": floor, "start": start, "regenerations": 0}
    if avoid:
        gate["overused_openings"] = sorted(avoid)
        gate["opening_repeated"] = stale(cur)
    if start < floor or stale(cur):
        tried = [r["hook"] for r in s.get("hook_scores") or []]
        for k in range(max(0, int(c.get("regen_attempts", 3)))):
            gate["regenerations"] = k + 1
            try:
                out = extract_json(llm.complete(_hook_prompt(s, channel, signals, tried, int(c.get("candidates", 6)),
                                                             avoid), SYSTEM))
                new = [h.strip() for h in (out.get("hooks") if isinstance(out, dict) else None) or []
                       if isinstance(h, str) and h.strip()]
            except Exception as e:                     # a broken answer costs one attempt, not the video
                log.warning("hook regeneration %s failed: %s", k + 1, str(e)[:200])
                continue
            new = [h for h in dict.fromkeys(new) if h not in tried]
            tried += new
            ok = usable_hooks(new, s, channel, signals)
            fresh = [r for r in ok if not stale(r)]
            best = max(fresh, key=_base) if fresh else None
            if best is None and _base(cur) < floor:
                best = max(ok, key=_base) if ok else None   # below the floor, any better hook helps
            if best and ((_base(best) > _base(cur)) or (stale(cur) and _base(best) >= floor)):
                _swap_hook(s, best, channel)
                s["hooks"] = list(dict.fromkeys(list(s.get("hooks") or []) + [best["hook"]]))
                cur = best
                log.info("gancho rehecho (%s -> %s): %s", start, _base(best), best["hook"][:120])
            if _base(cur) >= floor and not stale(cur):
                break
    gate["final"] = _base(cur)
    gate["passed"] = gate["final"] >= floor
    if avoid:
        gate["opening_repeated"] = stale(cur)
    s["hook_gate"] = gate
    if not gate["passed"]:
        raise ValueError(f"hook below the minimum score {floor:.0f}: the best usable hook scores {gate['final']:.0f} "
                         f"after {gate['regenerations']} hook rewrites («{(s.get('hook') or '')[:100]}»)")
    return s
