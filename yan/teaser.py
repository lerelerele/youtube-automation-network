"""Teaser + long video pairs: a ~20 s vertical Short that opens with the news and sends the viewer to a
normal horizontal (16:9) YouTube video that tells the whole story.

    python -m yan teaser -c tech-es --opp 123          # make the pair for one opportunity
    python -m yan teaser -c tech-es --topic "..." --manual signals.json
    python -m yan teaser-link -c tech-es <teaser_id> [--url https://youtu.be/...]

How it works
  1. LONG: same channel, format switched to `kind = "long"` (1920x1080, chapters, custom thumbnail) and a
     longer range ([teaser] long_min_seconds / long_max_seconds). The script is asked to cover the
     complete story: context, what happened, figures, implications and what comes next.
  2. TEASER: a Short of [teaser] short_min_seconds-short_max_seconds (default 15-28 s) written FROM the long
     script (only its sourced claims), 3 short beats, no outro, ending on a call to the long video said by
     the voice and shown on screen ([teaser] cta_big, default "VÍDEO COMPLETO").
  3. The teaser's description starts with "▶ Vídeo completo: {{LONG_VIDEO_URL}}". Once the long video has a
     YouTube id (factory upload, or by hand) `teaser-link` fills it in (from the publications table or
     --url). A teaser with the placeholder is never uploaded (pipeline.publish refuses it). The .txt in
     listos/ also reminds you to set the long video as the Short's "Vídeo relacionado" in YouTube Studio.

channel.toml (all optional):
    [teaser]
    enabled = false             # factory: make pairs instead of single Shorts for this channel
    long_min_seconds = 90
    long_max_seconds = 300      # default cap; budget.py raises it (8:00 minimum, 15:00 cap) when the sources support it
    short_min_seconds = 15
    short_max_seconds = 28
    cta_big = "VÍDEO COMPLETO"
    genclips_teaser = false     # AI shots only in the long video (they take minutes each)
    genclips_long = true
    # 02-12-2026 (owner): long videos are 8+ minutes and evergreen; news and trending topics are Shorts
    long_topics = "any"         # "evergreen" = only evergreen topics (yan/research/evergreen.py) may become long
    long_require_8min = false   # true = a long video is 8:00+ or it is not made (no 90-300 s long): Short instead
    long_target_max_seconds = 900   # cap of the 8-min path (720 = target 8-12 min)
    long_max_per_day = 0        # long videos per day for this channel (0 = no limit); [factory] long_max_per_day_total too
    evergreen_min_sources = 3   # entry bar for an evergreen topic: an encyclopedia article is one source...
    evergreen_min_facts = 22    # ...so ask for more distinct facts instead (e.g. 1 source + 30 facts)
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
from datetime import date
from pathlib import Path

from . import db
from .config import Channel, data_dir, settings

log = logging.getLogger("yan")

PLACEHOLDER = "{{LONG_VIDEO_URL}}"
DEFAULTS = {"enabled": False, "long_min_seconds": 90, "long_max_seconds": 300, "short_min_seconds": 15,
            "short_max_seconds": 28, "cta_big": "VÍDEO COMPLETO", "genclips_teaser": False, "genclips_long": True,
            "link_label": "▶ Vídeo completo:", "long_topics": "any", "long_require_8min": False,
            "long_target_max_seconds": 900, "long_max_per_day": 0, "evergreen_min_sources": 3,
            "evergreen_min_facts": 22}

LONG_ANGLE = {
    "es": "Cuenta la noticia COMPLETA en un vídeo horizontal normal: contexto previo, qué ha pasado exactamente, "
          "los datos clave, a quién afecta, implicaciones y qué viene después (solo lo que dicen las fuentes). "
          "Capítulos distintos (campo chapter) para la descripción, aproximadamente uno cada 45 s. "
          "No uses #shorts (eso es solo del teaser). No rellenes: cada beat aporta un hecho nuevo y empieza distinto. "
          "Si las fuentes no dan para más, escribe la duración honesta; no alargues para llegar a un reloj.",
    "en": "Tell the COMPLETE story in a normal horizontal video: background, exactly what happened, the key figures, "
          "who it affects, implications and what comes next (only what the sources say).",
}

CTAS = {
    "es": ["¿Quieres el resto? La historia completa está en el vídeo largo, enlazado en la descripción.",
           "¡Esto es solo el principio! El vídeo completo está enlazado en la descripción.",
           "¿Te quedas con las ganas? El contexto completo está en el vídeo largo, enlazado en la descripción.",
           "¿Qué viene después? Te lo cuento en el vídeo completo; el enlace está en la descripción.",
           "¡El resto, con todos los datos, está en el vídeo largo enlazado abajo!"],
    "en": ["The full story is in the long video, linked in the description.",
           "This is only the start: the complete video is linked in the description."],
}

TEASER_PROMPT = """Below is the script of a long horizontal YouTube video that tells a news story in full, with its
sourced claims. Write a ~20-second vertical Short (a TEASER) that hooks with the news and makes the viewer want the
long video. Give the headline and ONE striking fact, then make it clear there is more (context, consequences)
WITHOUT telling the whole story and without inventing anything. Use ONLY facts and figures that appear in the long
script's claims (never invent a percentage or number). The 5 hooks must be different, no two lines may paraphrase
each other, titles entirely in {lang_name} (no English prefixes such as "Emerging Risks:"), and the FIRST hook must
hang on a specific figure or named fact (not "did you know" / "lo nuevo de"). In Spanish, use ¿…? and ¡…! naturally.
Language: {lang_name}. 40-55 spoken words in total (hook + beats).
Return JSON with exactly these keys:
{{"hooks": [5 different opening lines, 8-16 words each],
 "beats": [exactly 3 objects {{"voice": "one COMPLETE spoken sentence with a verb, 9-15 words", "on_screen": "max 4 words",
           "visual": {{"type": "stat|statement|question|compare", "big": "max 3 words or a figure", "small": "max 7 words",
           "emoji": "ONE emoji", "query": "2-4 ENGLISH stock-video keywords"}}}}],
 "hook_emoji": "ONE emoji", "music_mood": "tech | upbeat | tension | calm",
 "cta": "", "loop_line": "",
 "titles": [3 titles under 60 characters, subject in the first 3 words],
 "thumbnail_text": "max 3 words",
 "description": "1-2 sentences",
 "tags": [6-10 search terms], "hashtags": [3 hashtags, first one #shorts],
 "claims": [the claims you used, copied from the long script with the same source_url]}}

LONG SCRIPT:
{script}

Now write the JSON of the Short (hooks, beats, titles...). Speak like a person telling it to a friend: the first beat says WHO did or
found WHAT, the second gives the striking fact with its figure, the third leaves open a question the long video answers.
Never telegraphic notes such as "Distancia mínima 200 UA." Say who or what each figure belongs to.
What the long script tells as a possibility or a hypothesis («podría», «hipotético», «posible») stays a possibility in every line and title:
never turn it into a discovery or a fact."""

_WORD = re.compile(r"\w+")


_HEDGE = re.compile(r"hip[oó]t|podr[ií]a|habr[ií]a|ser[ií]a|tendr[ií]a|posible|posibilidad|teor[ií]a|te[oó]ric|plantea|sugier", re.I)
_FOUND = re.compile(r"descubr(en|ieron|e|ió|imiento)|hallan|hallaron|encuentran|encontraron|confirma", re.I)


def overstated(out: dict, long_script: dict) -> list[str]:
    """The long script tells a hypothesis; a Short saying «científicos descubren el planeta» would be false (24-11-2026)."""
    long_text = " ".join(b.get("voice") or "" for b in long_script.get("beats", []))
    if len(re.findall(r"hip[oó]t", long_text, re.I)) < 3:
        return []
    lines = [h for h in (out.get("hooks") or []) if isinstance(h, str)] + [x for x in out.get("titles") or [] if isinstance(x, str)] +             [b.get("voice") or "" for b in (out.get("beats") or []) if isinstance(b, dict)]
    bad = [x for x in lines if _FOUND.search(x) and not _HEDGE.search(x)]
    if not bad and not any(_HEDGE.search(b.get("voice") or "") for b in out.get("beats") or [] if isinstance(b, dict)):
        bad = [lines[-1]] if lines else ["-"]
    return bad


def telegraphic(out: dict) -> list[str]:
    """Spoken lines that are labels, not sentences («Un planeta oculto.», «12 nominaciones para Nintendo.»)."""
    lines = [h for h in (out.get("hooks") or []) if isinstance(h, str)] +             [b.get("voice") or "" for b in (out.get("beats") or []) if isinstance(b, dict)]
    return [x for x in lines if len(_WORD.findall(x)) < 6]



def cfg(channel: Channel) -> dict:
    return {**DEFAULTS, **(channel.get("teaser") or {})}


def _pick(options: list[str], key: str) -> str:
    return options[int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:8], 16) % len(options)]


def long_channel(ch: Channel) -> Channel:
    """The same channel (same folder, voice, style, publish settings) producing a 16:9 long-form video."""
    c, t = copy.deepcopy(ch.cfg), cfg(ch)
    if c.get("outro_long") is not None:       # 03-12: the Short's outro changed; the long keeps its own
        c["outro"] = c["outro_long"]
    c.setdefault("format", {}).update({"kind": "long", "min_seconds": int(t["long_min_seconds"]),
                                       "max_seconds": int(t["long_max_seconds"]), "loop_line": False})
    if t.get("long_require_8min"):
        c["format"]["require_extended"] = True
    if int(t.get("long_target_max_seconds") or 0):
        c["format"]["extended_max"] = int(t["long_target_max_seconds"])
    c.setdefault("genclips", {})
    if not t["genclips_long"]:
        c["genclips"]["enabled"] = False
    return Channel(ch.slug, ch.dir, c)


def teaser_channel(ch: Channel) -> Channel:
    """The same channel making a ~20 s vertical Short with a call to the long video and no outro."""
    c, t = copy.deepcopy(ch.cfg), cfg(ch)
    c.setdefault("format", {}).update({"kind": "short", "min_seconds": int(t["short_min_seconds"]),
                                       "max_seconds": int(t["short_max_seconds"]), "loop_line": False})
    c["outro"] = {}
    c["closing"] = {"enabled": False}      # 03-12: the teaser's own ask is the link to the long video
    c.setdefault("style", {})["cta_big"] = t["cta_big"]
    c.setdefault("genclips", {})
    if not t["genclips_teaser"]:
        c["genclips"]["enabled"] = False
    return Channel(ch.slug, ch.dir, c)


MAX_SCRIPT = 8000        # characters: ~2700 tokens, so that instructions, script and answer fit in the 8192 of the Shorts' model


def compact_script(long_script: dict) -> dict:
    """What a 20 s teaser needs from a long script. A 10-minute one with its visuals is ~8600 tokens: Ollama cut the
    beginning (the instructions) and no 8-minute video could get its Short (24-11-2026)."""
    narration, claims, used = [], [], 0
    for c in long_script.get("claims", []):                        # up to 30 % of the room
        size = len(json.dumps(c, ensure_ascii=False))
        if used + size > MAX_SCRIPT * 0.3 and claims:
            break
        claims.append(c)
        used += size
    for ln in [long_script.get("hook") or ""] + [b.get("voice") or "" for b in long_script.get("beats", [])]:
        if not ln or ln in narration:
            continue
        if used + len(ln) > MAX_SCRIPT:
            break
        narration.append(ln)
        used += len(ln) + 4
    return {"title": long_script.get("title") or (long_script.get("titles") or [""])[0], "narration": narration, "claims": claims}


def teaser_script(long_script: dict, tch: Channel, signals: list[dict], llm, key: str, retries: int = 3) -> dict:
    from .content.llm import extract_json
    from .content.script import LANG_NAME, SYSTEM, finalize
    lang = tch.language
    p0 = TEASER_PROMPT.format(lang_name=LANG_NAME.get(lang, lang),
                              script=json.dumps(compact_script(long_script), ensure_ascii=False, indent=1))
    long_urls = {c["source_url"] for c in long_script.get("claims", [])}
    err = None
    for n in range(retries + 1):
        p = p0 if not err else p0 + f"\n\nYour previous answer was rejected: {err}. Fix it."
        try:
            out = extract_json(llm.complete(p, SYSTEM))
            short_lines = telegraphic(out)
            # on the last try a plain Short is better than none
            if n < retries and any(x in [b.get("voice") for b in out.get("beats") or [] if isinstance(b, dict)] for x in short_lines):
                raise ValueError(f"these lines are notes, not spoken sentences (write 9-15 words with a verb): {short_lines[:4]}")
            bad = overstated(out, long_script)
            if bad:
                raise ValueError(f"the story is a hypothesis: write «podría», «posible» or «hipotético» in the beats and do not say that it was found: {bad[:3]}")
            out["cta"] = _pick(CTAS.get(lang, CTAS["en"]), key)
            out["loop_line"] = ""
            out["beats"] = (out.get("beats") or [])[:4]
            if {c.get("source_url") for c in out.get("claims", []) if isinstance(c, dict)} - long_urls - {None}:
                raise ValueError("the teaser cites sources that are not in the long video")
            try:
                from .content.repair import repair_script
                repair_script(out, tch, signals, llm)
            except Exception:
                pass
            finalize(out, tch, signals)
            from .content.script import ensure_hook
            ensure_hook(out, tch, signals, llm)       # 02-12: hook >= [hooks] min_score, or another teaser
            return out
        except (ValueError, KeyError, json.JSONDecodeError) as e:
            err = str(e)
            log.warning("teaser script attempt failed: %s", err[:300])
    raise ValueError(f"teaser script rejected after retries: {err}")


def media_from_long(run_dir: Path, lines: list[str]) -> list[dict | None]:
    """The moving shots of the long video that go best with each line of its teaser (owner, 24-11: no flat backgrounds)."""
    from .research.base import normalize
    try:
        pair = json.loads((run_dir / "pair.json").read_text(encoding="utf-8"))
        ldir = run_dir.parent / pair["long"]
        media = json.loads((ldir / "visuals.json").read_text(encoding="utf-8"))["media"]
        narr = json.loads((ldir / "script.json").read_text(encoding="utf-8"))["narration"]
    except (OSError, ValueError, KeyError):
        return []
    pool = {}
    for i, m in enumerate(media):
        if m and m.get("kind") == "video" and m.get("path") and Path(m["path"]).exists() and not m.get("cover") and i < len(narr):
            pool.setdefault(m["path"], (set(normalize(narr[i])), m))
    out, free = [], list(pool.values())
    for ln in lines:
        if not free:
            break
        w = set(normalize(ln))
        best = max(free, key=lambda x: len(w & x[0]))       # ties: in the order of the video
        free.remove(best)
        out.append({k: v for k, v in best[1].items() if k != "still"} | {"any_scene": True})
    return out


def make_pair(ch: Channel, opp: dict, llm_cfg: dict | None = None, video_base: str | None = None,
              force_from: str | None = None, teaser_script_obj: dict | None = None,
              script_obj: dict | None = None):
    """-> (long Run, teaser Run). Each part resumes like any video (finished stages are skipped)."""
    from . import pipeline
    from .content.llm import LLM
    lch, tch = long_channel(ch), teaser_channel(ch)
    base = video_base or f"{date.today():%Y%m%d}-{ch.slug}-{opp['fingerprint'][:8]}"
    long_id, teaser_id = base + "-L", base + "-T"
    _evergreen_bar(lch, ch, opp.get("sources"))
    lang = ch.language
    lopp = dict(opp)
    prev = pipeline.Run(lch, long_id).dir / "opportunity.json"
    if prev.exists() and opp.get("topic", "").endswith("· teaser"):    # resuming from the teaser: the long one's topic
        lopp = json.loads(prev.read_text(encoding="utf-8"))
    if LONG_ANGLE.get(lang, LONG_ANGLE["en"]) not in (lopp.get("angle") or ""):
        lopp["angle"] = (LONG_ANGLE.get(lang, LONG_ANGLE["en"]) + " " + (lopp.get("angle") or "")).strip()
    signals = lopp["sources"] if not isinstance(lopp.get("sources"), str) else json.loads(lopp["sources"])
    try:
        from .content import budget as bud
        try:
            from .research.news import fetch_article
            signals = bud.harvest(signals, fetch=fetch_article)
        except Exception:
            signals = bud.harvest(signals)
        lopp["sources"] = signals
        plan = bud.apply(lch, signals)
        log.info("budget %s: target=%ss max=%ss extended=%s — %s",
                 long_id, plan.get("target_seconds"), plan.get("max_seconds"),
                 plan.get("extended"), plan.get("reason"))
    except Exception:
        log.warning("budget apply failed", exc_info=True)
    lrun = pipeline.make(lch, lopp, llm_cfg, video_id=long_id, force_from=force_from, script_obj=script_obj)
    lscript = lrun.read("script.json")
    signals = lopp["sources"] if not isinstance(lopp["sources"], str) else json.loads(lopp["sources"])

    trun_dir = pipeline.Run(tch, teaser_id).dir
    if teaser_script_obj is None and (trun_dir / "script.json").exists() and force_from is None:
        teaser_script_obj = json.loads((trun_dir / "script.json").read_text(encoding="utf-8"))
    if teaser_script_obj is None:
        teaser_script_obj = teaser_script(lscript, tch, signals, LLM(llm_cfg or settings().get("llm", {})), teaser_id)
    teaser_script_obj["teaser_of"] = {"channel": ch.slug, "video_id": long_id, "title": lscript.get("title")}
    t = cfg(ch)
    topp = pipeline._opportunity_for(tch, f"{lopp['topic']} · teaser", lscript.get("hook", ""), signals,
                                     (json.loads(lopp["factors"]) if isinstance(lopp.get("factors"), str)
                                      else lopp.get("factors")) or {}, f"teaser:{ch.slug}/{long_id}")
    pair = {"long": long_id, "teaser": teaser_id, "channel": ch.slug, "long_url": None,
            "link_label": t["link_label"]}
    for d in (lrun.dir, trun_dir):
        p = d / "pair.json"
        old = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        (d / "pair.json").write_text(json.dumps({**pair, **{k: v for k, v in old.items() if v}}, ensure_ascii=False,
                                                indent=1), encoding="utf-8")
    trun = pipeline.make(tch, topp, llm_cfg, video_id=teaser_id, script_obj=teaser_script_obj,
                         force_from="script" if force_from else None)
    return lrun, trun


def fill_link(ch: Channel, teaser_id: str, url: str | None = None) -> dict:
    """Put the long video's URL in the teaser's description. Without --url it is looked up in the
    publications table (filled by the factory's private upload). Re-exports the .txt if it was exported."""
    from . import export, pipeline
    run = pipeline.Run(ch, teaser_id)
    pair = json.loads((run.dir / "pair.json").read_text(encoding="utf-8"))
    if not url:
        with db.connect() as con:
            r = con.execute("SELECT youtube_id FROM publications WHERE video_id=? AND status='uploaded' AND youtube_id "
                            "IS NOT NULL ORDER BY uploaded_at DESC", (pair["long"],)).fetchone()
        if not r:
            return {"ok": False, "reason": f"the long video {pair['long']} has not been uploaded yet (or pass --url)"}
        url = f"https://youtu.be/{r['youtube_id']}"
    seo_p = run.dir / "seo.json"
    seo = json.loads(seo_p.read_text(encoding="utf-8"))
    seo["description"] = seo["description"].replace(PLACEHOLDER, url)
    if seo.get("pinned_comment") is None:
        seo["pinned_comment"] = f"{pair.get('link_label', DEFAULTS['link_label'])} {url}"
    seo_p.write_text(json.dumps(seo, ensure_ascii=False, indent=1), encoding="utf-8")
    s = run.read("script.json")
    s["long_url"] = url
    run.write("script.json", s)
    for vid in (pair["long"], pair["teaser"]):
        p = pipeline.Run(ch, vid).dir / "pair.json"
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            d["long_url"] = url
            p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    with db.connect() as con:
        exported = con.execute("SELECT 1 FROM exports WHERE video_id=?", (teaser_id,)).fetchone()
    if exported:
        export.export_video(ch.slug, teaser_id)
    return {"ok": True, "url": url, "teaser": teaser_id}


def description_block(script: dict, channel) -> str:
    """First lines of a teaser's description (used by pipeline s_seo)."""
    t = cfg(channel)
    return f"{t['link_label']} {script.get('long_url') or PLACEHOLDER}"


# ------------------------------------------------------------------ fallback chain
FALLBACK_SHORT = {"min_seconds": 30, "max_seconds": 58}


def short_channel(ch: Channel) -> Channel:
    """The channel's normal vertical Short (30-58 s): the format that passes the gates today."""
    c = copy.deepcopy(ch.cfg)
    fmt = c.setdefault("format", {})
    if fmt.get("kind") != "short":
        fmt.update({"kind": "short", "min_seconds": FALLBACK_SHORT["min_seconds"],
                    "max_seconds": FALLBACK_SHORT["max_seconds"], "loop_line": False})
    fmt.pop("target_seconds", None)
    return Channel(ch.slug, ch.dir, c)


def _script_failed(run_dir: Path) -> bool:
    """True when the long video never got a script (a content failure, not a render/TTS one)."""
    return not (Path(run_dir) / "script.json").exists()


def _note_fallback(run, steps: list[str]) -> None:
    try:
        p = Path(run.dir) / "fallback.json"
        p.write_text(json.dumps({"chain": steps}, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        log.warning("could not write fallback.json", exc_info=True)


def make_best(ch: Channel, opp: dict, llm_cfg: dict | None = None, video_base: str | None = None,
              force_from: str | None = None):
    """Long video when the material qualifies, otherwise (or if writing fails) the normal Short.

    Chain: long (8 min when the sources support it -> 90-300 s inside script.generate)
           -> final fallback: the channel's 30-58 s Short.
    -> ("pair", (long Run, teaser Run)) | ("long", long Run) | ("short", Run)
    Every call ends with at least one usable video, or raises for a technical (non-content) failure.
    """
    from . import pipeline
    from .content import budget as bud
    base = video_base or f"{date.today():%Y%m%d}-{ch.slug}-{opp['fingerprint'][:8]}"
    signals = opp["sources"] if not isinstance(opp.get("sources"), str) else json.loads(opp["sources"])
    skip = long_policy(ch, signals, base)
    if skip:                                 # news/trending or daily cap: straight to the Short, no long research
        log.info("[%s] %s", ch.slug, skip)
        try:                                 # the article text still feeds the Short (as before)
            from .research.news import fetch_article
            signals = bud.harvest(signals, fetch=fetch_article)
        except Exception:
            log.warning("harvest failed", exc_info=True)
        run = pipeline.make(short_channel(ch), {**opp, "sources": signals}, llm_cfg, video_id=base + "-S",
                            force_from=force_from)
        _note_fallback(run, [skip, "Short 30-58 s"])
        return "short", run
    from .research import moresources       # the same story in more sites, before deciding the format
    signals = moresources.for_long(ch.slug, opp, signals, llm_cfg,
                                   data_dir() / "runs" / ch.slug / (base + "-L") / "opportunity.json")
    try:
        try:
            from .research.news import fetch_article
            signals = bud.harvest(signals, fetch=fetch_article)
        except Exception:
            signals = bud.harvest(signals)
    except Exception:
        log.warning("harvest failed", exc_info=True)
    lch = long_channel(ch)
    _evergreen_bar(lch, ch, signals)
    fmt = lch.cfg["format"]
    gate = bud.long_gate(signals, **{k: int(fmt[f]) for k, f in (("min_sources", "long_min_sources"),
                                                                  ("min_facts", "long_min_facts")) if fmt.get(f)})
    steps = [f"barra de entrada: {gate['reason']}"]
    log.info("[%s] %s", ch.slug, gate["reason"])
    opp2 = {**opp, "sources": signals}
    if gate["ok"] and fmt.get("require_extended"):
        p8 = bud.plan_for(lch, signals)
        if not p8.get("extended"):
            gate = {**gate, "ok": False}
            steps.append("no llega a 8 min con material real")
            log.info("[%s] no llega a 8 minutos sin relleno (%s s de contenido real): Short", ch.slug,
                     p8.get("supported_seconds"))

    def short(reason: str):
        steps.append(f"Short 30-58 s ({reason})")
        sch = short_channel(ch)
        run = pipeline.make(sch, opp2, llm_cfg, video_id=base + "-S", force_from=force_from)
        _note_fallback(run, steps)
        return "short", run

    if not gate["ok"]:
        return short("el tema no tiene material para un vídeo largo")
    lrun = None
    try:
        lrun, trun = make_pair(ch, opp2, llm_cfg, video_base=base, force_from=force_from)
        try:
            sc = lrun.read("script.json") or {}
            if (sc.get("budget") or {}).get("fallback"):
                steps.append("largo 8 min falló -> largo 90-300 s")
        except Exception:
            pass
        steps.append("largo + teaser listos")
        _note_fallback(lrun, steps)
        return "pair", (lrun, trun)
    except (KeyboardInterrupt, SystemExit):
        raise
    except (ValueError, KeyError) as e:
        long_dir = pipeline.Run(long_channel(ch), base + "-L").dir
        if not _script_failed(long_dir):
            # the long video has a script; if the long render finished, keep it even if the teaser failed
            if (long_dir / "final.mp4").exists() or any(long_dir.glob("*.mp4")):
                log.warning("[%s] el Short que anuncia el vídeo largo ha fallado: %s", ch.slug, str(e)[:300])
                steps.append(f"teaser falló ({str(e)[:120]}); se entrega solo el largo")
                lr = pipeline.Run(long_channel(ch), base + "-L")
                _note_fallback(lr, steps)
                return "long", lr
            raise
        steps.append(f"largo (8 min y 90-300 s) falló: {str(e)[:160]}")
        log.warning("[%s] long script failed (%s); final fallback: 30-58 s Short", ch.slug, str(e)[:200])
        return short("el guion largo no pasó los filtros")


# ------------------------------------------------------------------ 02-12-2026: evergreen 8-min long videos
def _evergreen_bar(lch: Channel, ch: Channel, sources) -> None:
    """An evergreen topic (encyclopedia article) has ONE site but many facts: its own entry bar."""
    from .research.evergreen import is_evergreen
    sigs = json.loads(sources) if isinstance(sources, str) else (sources or [])
    if not is_evergreen(sigs):
        return
    t = cfg(ch)
    lch.cfg.setdefault("format", {}).update({"long_min_sources": int(t["evergreen_min_sources"]),
                                             "long_min_facts": int(t["evergreen_min_facts"])})


def longs_today(slug: str | None = None, exclude: str | None = None) -> int:
    """Long videos started today (finished or in progress), for one channel or all."""
    import time as _t
    midnight = _t.mktime(date.today().timetuple())
    q = ("SELECT count(*) FROM videos v WHERE v.id LIKE '%-L' AND v.created_at>=? AND (v.status='ready' OR "
         "(v.status='producing' AND NOT EXISTS (SELECT 1 FROM stages s WHERE s.video_id=v.id AND s.status='failed')))")
    args: list = [midnight]
    if slug:
        q += " AND v.channel=?"
        args.append(slug)
    if exclude:
        q += " AND v.id<>?"
        args.append(exclude)
    with db.connect() as con:
        return int(con.execute(q, args).fetchone()[0])


def long_policy(ch: Channel, signals: list[dict], base: str) -> str | None:
    """None = the topic may become a long video; otherwise why it goes straight to the Short.
    A long video already started (script on disk) is always finished."""
    if (data_dir() / "runs" / ch.slug / (base + "-L") / "script.json").exists():   # (Run() would create the folder)
        return None
    t = cfg(ch)
    from .research.evergreen import is_evergreen
    if str(t.get("long_topics", "any")).lower() == "evergreen" and not is_evergreen(signals):
        return "tema de actualidad: va a Short (los vídeos largos son solo de temas atemporales)"
    cap = int(t.get("long_max_per_day") or 0)
    if cap and longs_today(ch.slug, exclude=base + "-L") >= cap:
        return f"ya hay {cap} vídeo(s) largo(s) hoy en {ch.slug}: este tema va a Short"
    total = int((settings().get("factory") or {}).get("long_max_per_day_total") or 0)
    if total and longs_today(None, exclude=base + "-L") >= total:
        return f"tope global de {total} vídeos largos al día alcanzado: este tema va a Short"
    return None
