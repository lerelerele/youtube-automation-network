"""Resumable pipeline.

RESEARCH -> SELECT -> SCRIPT -> TTS -> CAPTIONS -> PRECHECK -> GENCLIPS -> VISUALS -> MUSIC -> COMPOSE -> QA -> SEO
-> PUBLISH

PRECHECK stops a video whose voice-over is outside the format's length range BEFORE the expensive AI shots.
TTS reuses the takes of a previous run that are still valid and only re-synthesises the missing/flagged lines.
repair() re-runs only the stages a failed QA points at (see repair_plan()).

Every stage writes its artifact into data/runs/<channel>/<video_id>/ and a row in `stages`.
Re-running the same video skips every stage whose status is 'done' and whose artifact still
exists, so an interrupted run resumes where it stopped.
"""
from __future__ import annotations

import json
import re
import logging
import time
import traceback
import zlib
from collections import Counter
from datetime import date
from pathlib import Path

from . import db
from .config import Channel, ROOT, data_dir, settings
from .research.base import Signal, fingerprint
from .research.collectors import REGISTRY, Manual
from .research.scoring import explain, score

log = logging.getLogger("yan")


def strip_model_links(text: str) -> str:
    """Drop the links a model wrote in its description (sources come only from the evidence) and the
    "Fuente:" label it left in front of them."""
    text = re.sub(r"\s*https?://\S+", "", text).strip()
    return re.sub(r"[ \t]*\b(fuentes?|sources?|fontes?|fonti|quellen?)\s*:\s*(?=\n|$)", "", text, flags=re.I).strip()


# ------------------------------------------------------------------ research + selection
def research(channel: Channel, manual: Path | None = None, mock: bool = False,
             skip: set[str] | None = None, report_out: dict | None = None) -> list[dict]:
    st = settings()
    signals: list[Signal] = []
    report = {"collectors": []}
    if manual:
        sigs = Manual(channel, st, manual).collect()
        signals += sigs
        report["collectors"].append({"name": "manual", "ok": True, "signals": len(sigs), "file": str(manual)})
    for name in channel.get("research", "collectors", []):
        if skip and name in skip:
            report["collectors"].append({"name": name, "ok": False, "reason": "skipped: failed recently"})
            continue
        if name not in REGISTRY:
            log.warning("colector desconocido %r; lo salto (¿falta un reinicio de la fábrica?)", name)
            report["collectors"].append({"name": name, "ok": False, "reason": "unknown collector (not in REGISTRY)"})
            continue
        col = REGISTRY[name](channel, st)
        ok, why = col.available()
        if not ok:
            report["collectors"].append({"name": name, "ok": False, "reason": why})
            continue
        try:
            sigs = col.collect(mock=mock) if name == "last30days" else col.collect()
            signals += sigs
            entry = {"name": name, "ok": True, "signals": len(sigs)}
            if getattr(col, "status", None):
                entry["feeds"] = col.status
            report["collectors"].append(entry)
        except Exception as e:  # one broken source must not stop the others
            report["collectors"].append({"name": name, "ok": False, "reason": f"{type(e).__name__}: {e}"[:300]})

    by_topic: dict[str, list[Signal]] = {}
    for s in signals:
        if s.topic.startswith("mostPopular:"):   # YouTube's trending chart: a mix of unrelated videos, not one topic
            continue                              # (it kept winning with 69/100 and failing for lack of facts)
        by_topic.setdefault(s.topic, []).append(s)
    from .research.outliers import attach
    by_topic = attach(by_topic)               # small-channel outliers raise the topics they match

    with db.connect() as con:
        for s in signals:
            con.execute("INSERT OR IGNORE INTO signals(channel,collector,topic,title,url,metrics,published_at,"
                        "collected_at,evidence) VALUES(?,?,?,?,?,?,?,?,?)",
                        (channel.slug, s.collector, s.topic, s.title, s.url or f"nourl:{s.title}", db.j(s.metrics),
                         s.published_at, db.now(), s.evidence))
        past = [r["topic"] for r in con.execute(
            "SELECT o.topic FROM opportunities o WHERE o.channel=? AND o.status IN ('selected','produced')",
            (channel.slug,))]
        opps = []
        manual_meta = json.loads(Path(manual).read_text(encoding="utf-8")) if manual else {}
        model = _feedback_model()
        for topic, sigs in by_topic.items():
            res = score(topic, sigs, channel.cfg, past)
            if model is not None and res["score"] > 0:
                res = apply_learned(channel, topic, res, model, sources=[s.to_dict() for s in sigs])
            angle = manual_meta.get("angle", "") if manual_meta.get("topic") == topic else ""
            fp = fingerprint(topic)
            con.execute("INSERT INTO opportunities(channel,topic,angle,score,factors,sources,fingerprint,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(channel,fingerprint) DO UPDATE SET score=excluded.score, "
                        "factors=excluded.factors, sources=excluded.sources",
                        (channel.slug, topic, angle, res["score"], db.j(res), db.j([s.to_dict() for s in sigs]), fp,
                         db.now()))
            oid = con.execute("SELECT id, status FROM opportunities WHERE channel=? AND fingerprint=?",
                              (channel.slug, fp)).fetchone()
            opps.append({"id": oid["id"], "status": oid["status"], **res, "explain": explain(res)})
    try:                                       # 06-12-2026: second parts of the channel's own hits ([sequels])
        from .research import sequels
        report["sequels"] = sequels.queue(channel)
    except Exception as e:
        log.warning("secuelas fallaron, sigue sin ellas: %s", str(e)[:200])
    report["opportunities"] = sorted(opps, key=lambda o: -o["score"])
    out = data_dir() / "research" / channel.slug
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{time.strftime('%Y%m%d-%H%M%S')}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1),
                                                               encoding="utf-8")
    if report_out is not None:
        report_out.update(report)
    return report["opportunities"]


def _feedback_model():
    from .analytics import feedback
    try:
        return feedback.load_model()
    except Exception as e:                     # learning is a bonus: research works without it
        log.warning("feedback no disponible: %s", e)
        return None


def apply_learned(channel: Channel, topic: str, res: dict, model: dict, sources: list | None = None) -> dict:
    """Adjust a score with what the owner's folders and YouTube views taught (analytics/feedback.py)."""
    from .analytics import feedback
    adj = feedback.learned_adjust(channel.slug, topic, channel.cfg, model=model)
    res = {**res, "learned": adj}
    if adj["reject"]:
        res["score"] = 0.0
        return res
    if adj["points"]:
        res["score"] = round(max(0.0, min(100.0, res["score"] + adj["points"])), 1)
    try:
        from .analytics.learner import analytics_topic_adjust
        aadj = analytics_topic_adjust(channel.slug, topic, sources=sources)
        if aadj.get("active") and aadj.get("points"):
            res["analytics_learned"] = aadj
            res["score"] = round(max(0.0, min(100.0, res["score"] + aadj["points"])), 1)
    except Exception as e:
        log.warning("analytics feedback no disponible: %s", e)
    return res


def covered_by_siblings(con, channel: Channel) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Topics and source URLs already selected/produced by the OTHER channels of the same language.
    [factory] dedupe_across_channels = false turns it off (e.g. each niche on its own YouTube channel)."""
    if not settings().get("factory", {}).get("dedupe_across_channels", True):
        return [], {}
    from .config import load_channel
    langs: dict[str, str] = {}
    topics, urls = [], {}
    for r in con.execute("SELECT channel, topic, sources FROM opportunities WHERE channel<>? AND "
                         "status IN ('selected','produced')", (channel.slug,)):
        if r["channel"] not in langs:
            try:
                langs[r["channel"]] = load_channel(r["channel"]).language
            except Exception:                  # channel folder removed: compare anyway
                langs[r["channel"]] = channel.language
        if langs[r["channel"]] != channel.language:
            continue
        topics.append((r["channel"], r["topic"]))
        for x in json.loads(r["sources"] or "[]"):
            if x.get("url") and not x["url"].startswith("nourl:"):
                urls.setdefault(x["url"], r["channel"])
    return topics, urls


class StaleAnnouncement(ValueError):
    """The topic only announced an event that has already happened, and the sources have no result."""


def check_freshness(opp: dict, signals: list | None = None, today=None) -> str | None:
    """Why this date-bound topic should not be produced today, or None. Used at selection AND at production."""
    from .content.longform import stale_announcement
    srcs = signals
    if srcs is None:
        raw = opp.get("sources") or []
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = []
        srcs = raw
    return stale_announcement(opp, srcs, today=today)


def evergreen_wanted(channel: Channel) -> bool:
    """The evergreen quota is not met and there is no evergreen topic waiting: research should run now
    (the factory otherwise researches only when it runs out of topics, and news never run out)."""
    from .research.evergreen import is_evergreen
    share = float(channel.get("strategy", "evergreen_share", 0) or 0)
    if share <= 0:
        return False
    ev_min = float(channel.get("strategy", "evergreen_min_score", 45))
    with db.connect() as con:
        recent = [is_evergreen(json.loads(r["sources"] or "[]")) for r in con.execute(
            "SELECT sources FROM opportunities WHERE channel=? AND status IN ('selected','produced') "
            "ORDER BY id DESC LIMIT 10", (channel.slug,))]
        if recent and sum(recent) / len(recent) >= share:
            return False
        waiting = any(is_evergreen(json.loads(r["sources"] or "[]")) for r in con.execute(
            "SELECT sources FROM opportunities WHERE channel=? AND status='new' AND score>=?", (channel.slug, ev_min)))
    return not waiting


def select(channel: Channel, min_score: float | None = None, max_age_days: float | None = None) -> dict | None:
    """Best opportunity not produced yet. Every candidate is re-checked against the channel as it is
    NOW: niche keywords, what has been produced since it was scored (no repeats) and, when
    `max_age_days` is given, how long ago the topic was first seen (news goes stale). Date-bound
    announcements (a launch, «pasará el 19 de noviembre») are also dropped if that date is already past
    and the sources have no result."""
    min_score = channel.get("strategy", "min_opportunity_score", 55) if min_score is None else min_score
    from .research.base import jaccard
    from .research.evergreen import is_evergreen
    from .research.scoring import niche_fit
    model = None                               # loaded on the first candidate that passes the niche check
    # evergreen quota: if fewer than `evergreen_share` of the last 10 topics were evergreen, they go first.
    # Evergreen topics score lower on recency, so they get their own minimum (evergreen_min_score).
    share = float(channel.get("strategy", "evergreen_share", 0) or 0)
    ev_min = float(channel.get("strategy", "evergreen_min_score", min(min_score, 45)))
    with db.connect() as con:
        past = [r["topic"] for r in con.execute(
            "SELECT topic FROM opportunities WHERE channel=? AND status IN ('selected','produced')", (channel.slug,))]
        sib_topics, sib_urls = covered_by_siblings(con, channel)
        recent = [is_evergreen(json.loads(r["sources"] or "[]")) for r in con.execute(
            "SELECT sources FROM opportunities WHERE channel=? AND status IN ('selected','produced') "
            "ORDER BY id DESC LIMIT 10", (channel.slug,))]
        want_ev = share > 0 and (sum(recent) / len(recent) if recent else 0) < share
        rows = con.execute("SELECT * FROM opportunities WHERE channel=? AND status='new' AND score>=? "
                           "ORDER BY score DESC, id", (channel.slug, min(min_score, ev_min) if share > 0 else min_score)).fetchall()
        tagged = [(is_evergreen(json.loads(r["sources"] or "[]")), r) for r in rows]
        tagged = [(ev, r) for ev, r in tagged if r["score"] >= (ev_min if ev else min_score)]
        if want_ev:
            tagged.sort(key=lambda t: not t[0])        # stable: evergreen first, each group still by score
        focus = [k.lower() for k in channel.get("strategy", "focus_keywords", []) or []]
        if focus:      # 06-12-2026 (dueño: «me centraría en GTA VI»): topics of the focus go before everything else
            def _focus(r):
                txt = " ".join([r["topic"] or ""] + [x.get("title", "") for x in json.loads(r["sources"] or "[]")[:3]]).lower()
                return any(re.search(rf"(?<![\w]){re.escape(k)}(?![\w])", txt) for k in focus)
            tagged.sort(key=lambda t: not _focus(t[1]))
        for ev, r in tagged:
            if not ev and max_age_days and r["created_at"] and time.time() - r["created_at"] > max_age_days * 86400:
                con.execute("UPDATE opportunities SET status='expired' WHERE id=?", (r["id"],))
                continue
            why = check_freshness(dict(r))
            if why:
                con.execute("UPDATE opportunities SET status='expired', last_error=? WHERE id=?", (why, r["id"]))
                log.info("opportunity %s expired at selection: %s (%s)", r["id"], why, r["topic"])
                continue
            if any(jaccard(r["topic"], p) >= 0.6 for p in past):
                con.execute("UPDATE opportunities SET status='duplicate' WHERE id=?", (r["id"],))
                log.info("opportunity %s skipped: already covered (%s)", r["id"], r["topic"])
                continue
            # the same story made by another channel of the same language (they all go to one YouTube channel)
            urls = {x.get("url") for x in json.loads(r["sources"] or "[]") if x.get("url")}
            other = next((f"{c}: {t}" for c, t in sib_topics if jaccard(r["topic"], t) >= 0.6), None)                 or next((f"{sib_urls[u]}: misma fuente {u}" for u in urls if u in sib_urls), None)
            if other:
                con.execute("UPDATE opportunities SET status='duplicate' WHERE id=?", (r["id"],))
                log.info("opportunity %s skipped: already made by another channel (%s) (%s)", r["id"], other[:120], r["topic"])
                continue
            # re-check with the channel's current keywords (also catches rows scored by older versions)
            fit = niche_fit(r["topic"], json.loads(r["sources"] or "[]"), channel.cfg)
            if not fit["ok"]:
                con.execute("UPDATE opportunities SET status='rejected' WHERE id=?", (r["id"],))
                log.info("opportunity %s rejected at selection: off-niche (%s)", r["id"], r["topic"])
                continue
            if model is None:
                model = _feedback_model() or {}
            if model:                          # what the owner rejected since this row was scored
                from .analytics import feedback
                adj = feedback.learned_adjust(channel.slug, r["topic"], channel.cfg, model=model)
                if adj["reject"]:
                    con.execute("UPDATE opportunities SET status='rejected' WHERE id=?", (r["id"],))
                    log.info("opportunity %s rejected at selection: %s (%s)", r["id"], adj["why"], r["topic"])
                    continue
            con.execute("UPDATE opportunities SET status='selected' WHERE id=?", (r["id"],))
            return dict(r)
    return None


# ------------------------------------------------------------------ stage runner
class Run:
    def __init__(self, channel: Channel, video_id: str):
        self.ch, self.id = channel, video_id
        self.dir = data_dir() / "runs" / channel.slug / video_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.dir / "manifest.json"
        self.manifest = json.loads(self.manifest_path.read_text(encoding="utf-8")) if self.manifest_path.exists() else {
            "video_id": video_id, "channel": channel.slug, "stages": {}}

    def save(self):
        self.manifest_path.write_text(json.dumps(self.manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    def stage(self, name: str, artifact: str, fn, force=False):
        art = self.dir / artifact
        with db.connect() as con:
            row = con.execute("SELECT status FROM stages WHERE video_id=? AND stage=?", (self.id, name)).fetchone()
        if row and row["status"] == "done" and art.exists() and not force:
            log.info("[%s] %s: skip (done)", self.id, name)
            return
        t0 = time.time()
        with db.connect() as con:
            con.execute("INSERT OR REPLACE INTO stages(video_id,stage,status,started) VALUES(?,?,?,?)",
                        (self.id, name, "running", t0))
        try:
            info = fn() or {}
        except Exception as e:
            with db.connect() as con:
                con.execute("UPDATE stages SET status='failed', finished=?, error=? WHERE video_id=? AND stage=?",
                            (time.time(), traceback.format_exc()[-2000:], self.id, name))
            self.manifest["stages"][name] = {"status": "failed", "error": str(e)[:500]}
            self.save()
            raise
        with db.connect() as con:
            con.execute("UPDATE stages SET status='done', finished=?, artifact=? WHERE video_id=? AND stage=?",
                        (time.time(), str(art), self.id, name))
        self.manifest["stages"][name] = {"status": "done", "seconds": round(time.time() - t0, 2), **info}
        self.save()
        log.info("[%s] %s: done in %.1fs", self.id, name, time.time() - t0)

    def read(self, artifact):
        return json.loads((self.dir / artifact).read_text(encoding="utf-8"))

    def write(self, artifact, obj):
        (self.dir / artifact).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def voice_range(fmt: dict, kind: str, script: dict) -> tuple[float, float]:
    """Seconds the REAL voice-over may last. An extended long video under 8:00 gets no mid-roll ads: rejected."""
    lo, hi = float(fmt.get("min_seconds", 30)) * 0.8, float(fmt.get("max_seconds", 55)) * 1.1
    if kind == "long" and (script.get("budget") or {}).get("extended"):
        from .content.budget import MIDROLL_SECONDS
        lo = float(MIDROLL_SECONDS + 1)
    return lo, hi


def make(channel: Channel, opp: dict, llm_cfg: dict | None = None, video_id: str | None = None,
         force_from: str | None = None, script_obj: dict | None = None,
         keep_stages: tuple[str, ...] = ()) -> Run:
    from .content import script as scr
    from .content.llm import LLM
    from .production import compose as cmp
    from .content import adapt
    from .production import backgrounds, motion, music, subtitles, visuals
    from .production import sfx as sfx_mod
    from .production.tts import normalize
    from .production import qa as qa_mod
    from .production.tts import pick_engine, synth_all

    st = settings()
    # channel slug in the id: the same topic on two channels must never share stage rows
    video_id = video_id or f"{date.today():%Y%m%d}-{channel.slug}-{opp['fingerprint'][:8]}"
    run = Run(channel, video_id)
    signals = json.loads(opp["sources"]) if isinstance(opp["sources"], str) else opp["sources"]
    style = dict(channel.get("style"))
    style["font_bold"] = str(ROOT / style.get("font_bold", "assets/fonts/Poppins-Bold.ttf"))
    kind = channel.get("format").get("kind", "short")
    frame = visuals.frame_for(kind)
    from .content import variety
    if variety.enabled(channel):    # per-video caption style / transitions / thumbnail layout (anti-template)
        style = variety.style_variant(style, video_id, channel)
    if kind == "long":  # "CIENCIA 50s" is the Shorts' badge (owner, 24-11)
        style["channel_badge"] = style.get("channel_badge_long") or re.sub(r"\s*\d+\s*s$", "", style.get("channel_badge", "")).strip()
    if kind == "long":  # landscape caption defaults, overridable in [style]
        style["subtitle_size"] = style.get("subtitle_size_long", 80)
        style["subtitle_margin_v"] = style.get("subtitle_margin_v_long", 110)
    order = ["script", "tts", "captions", "precheck", "genclips", "visuals", "music", "compose", "qa", "seo"]
    forced = set(order[order.index(force_from):]) if force_from else set()
    if force_from and keep_stages:   # e.g. re-voice a video but keep its AI shots
        forced -= set(keep_stages)

    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO videos(id,channel,opportunity_id,status,run_dir,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?)", (video_id, channel.slug, opp["id"], "producing", str(run.dir),
                                              db.now(), db.now()))
    run.manifest["variant"] = {k: style.get(k) for k in ("subtitle_style", "thumb_layout", "transitions",
                                                         "caption_scale", "accent") if style.get(k) is not None}
    run.save()
    run.write("opportunity.json", {k: (json.loads(v) if k in ("factors", "sources") and isinstance(v, str) else v)
                                   for k, v in opp.items()})

    # Date-bound topics must be re-checked at production, not only when the topic was chosen
    # (owner 25-11-2026: a GTA VI video still said «pasará el 19 de noviembre» on the 25th).
    need_script = (script_obj is None) and (not (run.dir / "script.json").exists() or "script" in forced)
    if need_script:
        why = check_freshness(opp, signals)
        if why:
            with db.connect() as con:
                con.execute("UPDATE opportunities SET status='expired', last_error=? WHERE id=?", (why, opp["id"]))
            log.warning("[%s] tema caducado al producir: %s (%s)", video_id, why, opp.get("topic"))
            raise StaleAnnouncement(why)

    def s_script():
        cfg = llm_cfg or st.get("llm", {})
        if script_obj is not None:  # localized / derived script, already validated
            scr.ensure_hook(script_obj, channel, signals, LLM(cfg))
            scr.editorial_review(script_obj, channel, opp)
            run.write("script.json", script_obj)
            return {"llm": "reused", "hook": script_obj["hook"], "title": script_obj["title"],
                    "origin": script_obj.get("origin")}
        s = scr.generate(channel, opp, signals, LLM(cfg))
        run.write("script.json", s)
        return {"llm": cfg.get("provider"), "model": cfg.get("model"), "hook": s["hook"],
                "hook_verdict": s["hook_scores"][0]["verdict"], "title": s["title"]}
    run.stage("script", "script.json", s_script, "script" in forced)
    s = run.read("script.json")
    # Cached scripts can predate the hook/editorial gates; recheck them before anything is rendered.
    # Only while nothing has been voiced or composed yet: a run with tts.json or final.mp4 is an existing
    # video (maybe published) and must keep its script — a new hook would no longer match its audio.
    if not (run.dir / "tts.json").exists() and not (run.dir / "final.mp4").exists():
        if not (s.get("hook_gate") or {}).get("passed"):   # already gated in this run: no second LLM round
            scr.ensure_hook(s, channel, signals, LLM(llm_cfg or st.get("llm", {})))
        scr.editorial_review(s, channel, opp)
        run.write("script.json", s)

    seed = zlib.crc32(video_id.encode()) & 0xFFFF
    ctx = motion.Ctx(frame, style)
    style["subtitle_size"] = int(ctx.caption_size * float(style.get("caption_scale", 1.0)))
    style["subtitle_margin_v"] = ctx.caption_margin_v
    vc = channel.voice_cfg()
    lex = vc["_lexicon"]

    def s_tts():
        from .production import tts_gate
        eng, tried = pick_engine(vc)
        spoken = [normalize.spoken(t, channel.language, lex) for t in s["narration"]]
        chunks, reused = _tts_reusing(eng, spoken, s["narration"], run.dir, synth_all)
        gate, rescue = tts_gate.cfg(st), 0

        def build(chunks):
            spans = cmp.build_voice_track(chunks, run.dir / "voice.wav")
            lines = []
            for c, (a, b), sp in zip(chunks, spans, spoken):
                m = c.meta or {}
                ln = {"text": c.text, "spoken": sp, "start": a, "end": b, "score": m.get("score"),
                      "attempts": m.get("attempts"), "heard": m.get("heard"), "flagged": bool(m.get("flagged", False)),
                      "words": [{"w": w["w"], "start": a + w["start"], "end": a + w["end"]} for w in m.get("words") or []],
                      "path": str(c.path)}
                if m.get("flag_reason"):
                    ln["flag_reason"] = m["flag_reason"]
                lines.append(ln)
            return lines
        lines = build(chunks)
        # 02-12 (owner): a line still flagged is synthesised again with another seed before giving up on it
        while gate["enabled"] and rescue < int(gate["rescue_rounds"]):
            bad = tts_gate.severe(lines, gate)
            if not bad:
                break
            rescue += 1
            log.warning("[%s] tts: rescate %d/%d de las líneas dudosas %s (otra semilla)", video_id, rescue,
                        int(gate["rescue_rounds"]), bad)
            interim = [{**ln, "flagged": i in bad} for i, ln in enumerate(lines)]   # keep every other take
            run.write("tts.json", {"engine": eng.name, "verification": "rescue", "lines": interim, "rescue_interim": True})
            chunks, _again = _tts_reusing(eng, spoken, s["narration"], run.dir, synth_all)
            lines = build(chunks)
        scores = [ln["score"] for ln in lines if ln["score"] is not None]
        flagged_lines = [i for i, ln in enumerate(lines) if ln["flagged"]]
        if flagged_lines:
            log.warning("[%s] tts: %d line(s) flagged after QA retries: %s", video_id, len(flagged_lines), flagged_lines)
            try:   # words heard wrong go to the lexicon review file (lexicon-learn tries respellings)
                from .production.tts import lexicon_learn
                lexicon_learn.record(channel.slug, video_id, lines, channel.language)
            except Exception as e:     # a bonus, never a reason to lose the video
                log.warning("[%s] lexicon review: %s", video_id, e)
        asr = next((c.meta.get("asr") for c in chunks if c.meta and c.meta.get("asr")), "not available for this engine")
        owner = bool(getattr(eng, "owner_voice", False))
        severe = tts_gate.severe(lines, gate)
        run.write("tts.json", {"engine": eng.name, "tried": tried, "owner_voice": owner, "verification": asr,
                               "min_score": min(scores) if scores else None, "flagged_lines": flagged_lines,
                               "severe_lines": severe, "rescue_rounds": rescue,
                               "reused_lines": reused, "lines": lines})
        return {"engine": eng.name, "owner_voice": owner, "tried": tried, "verification": asr,
                "min_score": min(scores) if scores else None,
                "retried_lines": sum(1 for ln in lines if (ln["attempts"] or 1) > 1),
                "flagged_lines": len(flagged_lines), "severe_lines": len(severe), "rescue_rounds": rescue,
                "reused_lines": len(reused)}
    run.stage("tts", "tts.json", s_tts, "tts" in forced)
    tts = run.read("tts.json")
    if not tts["owner_voice"] and channel.get("voice", "require_owner_voice", False):
        raise RuntimeError("channel requires the owner's voice but TTS fell back to " + tts["engine"])

    def s_captions():
        words, exact = [], 0
        for ln in tts["lines"]:
            w = None
            if ln.get("words"):
                rel = [{"w": x["w"], "start": x["start"] - ln["start"], "end": x["end"] - ln["start"]} for x in ln["words"]]
                w = subtitles.align(ln["text"], rel, ln["start"], ln["end"], channel.language, lex)
                exact += bool(w)
            words += w or subtitles.distribute(ln["text"], ln["start"], ln["end"])
        ass = subtitles.build_ass(words, style, uppercase=style.get("caps_uppercase", True), frame=frame)
        (run.dir / "captions.ass").write_text(ass, encoding="utf-8")
        (run.dir / "captions.srt").write_text(subtitles.build_srt(words), encoding="utf-8")
        return {"events": ass.count("\nDialogue:"), "words": len(words),
                "method": f"speech-recognition timing on {exact}/{len(tts['lines'])} lines, estimated on the rest"}
    run.stage("captions", "captions.ass", s_captions, "captions" in forced)

    voice_dur = tts["lines"][-1]["end"] + 0.6

    def s_precheck():
        """Cheap length check of the real voice-over before the expensive steps (AI shots, render)."""
        lo, hi = voice_range(channel.get("format"), kind, s)
        ok = lo <= voice_dur <= hi
        run.write("precheck.json", {"voice_seconds": round(voice_dur, 2), "range": [round(lo, 1), round(hi, 1)],
                                    "pass": ok})
        if not ok:
            raise ValueError(f"voice-over is {voice_dur:.1f} s, outside {lo:.0f}-{hi:.0f} s for this format: "
                             "rewrite the script before generating clips")
        return {"voice_seconds": round(voice_dur, 2)}
    run.stage("precheck", "precheck.json", s_precheck, "precheck" in forced)
    if kind == "long" and "chapters_check" not in s:
        s["chapters_check"] = adapt.chapters(s, tts["lines"], voice_dur)
        run.write("script.json", s)
    char_cfg = channel.cfg.get("character", {})

    # AI shots (ComfyUI). Optional: when it is off or fails, those scenes keep the usual backgrounds.
    from .production import genclips as gcm
    gc_raw = channel.cfg.get("genclips", {}) or {}
    gc_cfg = gcm.GenClipsConfig.from_dict(gc_raw, base_dir=channel.dir)
    for attr in ("still_workflow", "video_workflow"):
        wf = Path(getattr(gc_cfg, attr))
        if not wf.is_absolute():
            setattr(gc_cfg, attr, str(ROOT / wf))
    if kind == "long":   # landscape: generate 16:9 and normalise to 1920x1080
        gc_cfg.width, gc_cfg.height = max(gc_cfg.width, gc_cfg.height), min(gc_cfg.width, gc_cfg.height)
        gc_cfg.out_width, gc_cfg.out_height = frame

    def s_genclips():
        if not gc_cfg.enabled:
            run.write("genclips.json", {"enabled": False, "clips": []})
            return {"enabled": False}
        dry = motion.render(s, tts["lines"], voice_dur, frame, style, run.dir / "voice.wav", None,
                            character_cfg=char_cfg, channel_dir=channel.dir, seed=seed, only_plan=True)
        specs = motion.build_specs(s, style)
        idx = gcm.pick_scenes(specs, dry["scenes"], gc_cfg.max_clips)
        cfg = llm_cfg or st.get("llm", {})
        llm = None
        if gc_raw.get("llm_prompts", True) and cfg.get("provider", "ollama") != "file":
            llm = lambda prompt: LLM(cfg).complete(prompt, json_mode=False)  # noqa: E731
        shots = gcm.shots_for_scenes([s["narration"][i] for i in idx], [specs[i].get("query") or "" for i in idx],
                                     llm, gc_cfg.style)
        results = gcm.generate_clips(shots, gc_cfg, run.dir)
        clips = [{"scene": i, "text": r.shot.text, "prompt": r.shot.prompt, "path": str(r.path) if r.path else None,
                  "error": r.error, "seconds": round(r.seconds, 1)} for i, r in zip(idx, results)]
        run.write("genclips.json", {"enabled": True, "models": sorted(gc_cfg.models), "clips": clips})
        ok = [c for c in clips if c["path"]]
        if len(ok) < len(clips):
            log.warning("[%s] genclips: %d/%d planos IA; el resto usa fondos normales (%s)", video_id, len(ok),
                        len(clips), next(c["error"] for c in clips if not c["path"]))
        return {"enabled": True, "scenes": idx, "ok": len(ok), "failed": len(clips) - len(ok),
                "seconds": round(sum(c["seconds"] for c in clips), 1)}
    prev = run.dir / "genclips.json"
    gc_stale = prev.exists() and json.loads(prev.read_text(encoding="utf-8")).get("enabled") != gc_cfg.enabled
    if gc_stale:   # switched on/off since this video was started: redo it and everything after it
        forced |= set(order[order.index("genclips"):])
    run.stage("genclips", "genclips.json", s_genclips, "genclips" in forced)

    def s_visuals():
        dry = motion.render(s, tts["lines"], voice_dur, frame, style, run.dir / "voice.wav", None, character_cfg=char_cfg,
                            channel_dir=channel.dir, seed=seed, only_plan=True)
        specs = motion.build_specs(s, style)
        ai = {c["scene"]: c["path"] for c in run.read("genclips.json").get("clips", [])
              if c.get("path") and Path(c["path"]).exists()}
        if 0 in ai:   # the loop line reuses the opening picture so the Short loops cleanly
            ai.update({i: ai[0] for i, sp in enumerate(specs) if sp.get("_loop")})
        guide_p = run.dir / "guide.json"          # 06-12-2026: guided series, the owner's own clips (yan/guide.py)
        queries = [(sp.get("query") or "") if sc["media_ok"] and i not in ai and not guide_p.exists() else ""
                   for i, (sp, sc) in enumerate(zip(specs, dry["scenes"]))]
        vis_cfg = dict(st.get("visuals", {}))
        vis_cfg.setdefault("broll_dir", str(ROOT / "assets" / "broll"))
        provs = channel.get("style", "backgrounds", [])
        media, status = backgrounds.get_backgrounds(queries, provs, vis_cfg, data_dir() / "cache" / "backgrounds",
                                                    "landscape" if kind == "long" else "portrait", seed)
        if guide_p.exists():
            from .guide import media_for
            media = media_for(json.loads(guide_p.read_text(encoding="utf-8")), s["narration"], len(media))
        for i, path in ai.items():
            if i < len(media):
                media[i] = {"kind": "video", "path": path, "source": "genclips",
                            "credit": gc_raw.get("credit", "planos generados con IA")}
        oa_cfg = channel.cfg.get("ownart", {}) or {}
        fi_cfg = channel.cfg.get("freeimages", {}) or {}
        art_on = oa_cfg.get("enabled") and not (oa_cfg.get("long_only") and kind != "long")
        oc = llm_cfg or st.get("llm", {})
        if fi_cfg.get("enabled") and not (fi_cfg.get("long_only") and kind != "long") and oc.get("provider", "ollama") != "file":
            from .production import freeimages        # free-licence pictures of what each line names (owner, 24-11)
            from .content.llm import long_writer
            fl = long_writer(LLM(oc)) if kind == "long" else LLM(oc)
            try:
                lead = " ".join(str(c if isinstance(c, str) else c.get("text", "")) for x in signals[:1]
                                for c in ((x.get("extra") or {}).get("claims") or [])[:8])
                free, frep = freeimages.build(s["narration"], specs, s["title"], lead, lambda p: fl.complete(p), fi_cfg, run.dir,
                                              data_dir() / "cache" / "freeimages", kind == "long")
                for i, m in enumerate(free[:len(media)]):
                    if m and i not in ai:       # the AI shots stay as they are: no card over them (owner liked 21/47)
                        media[i] = m
                log.info("[%s] imágenes libres en %d escenas: %s", video_id, len(frep["scenes"]), frep["subjects"])
            except Exception as e:
                log.warning("[%s] imágenes libres fallaron, sigue sin ellas: %s", video_id, str(e)[:200])
            finally:
                fl.unload()
        filled = {i for i, m in enumerate(media) if m and m.get("path")}
        if art_on:    # own generated pictures + official covers; never stops a video
            from .production import ownart
            try:
                oa_llm = None if oc.get("provider", "ollama") == "file" else (lambda p: LLM(oc).complete(p))
                own, rep = ownart.build(s["narration"], specs, set(ai) | filled, signals, oa_cfg, gc_cfg, oa_llm, run.dir,
                                        data_dir() / "cache" / "ownart", kind == "long")
                if oa_cfg.get("animate") and kind == "long":      # what has no real picture moves
                    todo = [(i, Path(m["path"]), rep["prompts"].get(i, "")) for i, m in enumerate(own)
                            if m and m.get("provider") == "ownart" and i not in ai and i not in filled]
                    clips = ownart.animate(todo, gc_cfg, data_dir() / "cache" / "ownart" / "clips", True,
                                           int(oa_cfg.get("animate_budget", 2700)))
                    for i, clip in clips.items():
                        own[i] = {**own[i], "kind": "video", "path": str(clip), "still": own[i]["path"]}
                    log.info("[%s] %d animaciones propias de %d", video_id, len(clips), len(todo))
                for i, m in enumerate(own[:len(media)]):
                    if not m or i in ai or i in filled:
                        continue
                    if media[i] and media[i].get("cover") and not media[i].get("path"):   # a card waiting for its backdrop
                        media[i] = {**m, **media[i], "credit": "; ".join(x for x in (media[i].get("credit"), m.get("credit")) if x)}
                    elif not media[i]:
                        media[i] = m
                    elif m.get("cover"):     # keep the stock/own footage, add the cover card
                        media[i] = {**media[i], "cover": m["cover"], "credit": "; ".join(
                            x for x in (media[i].get("credit"), m["credit"].split("; ")[-1]) if x)}
                if rep["problem"]:
                    log.warning("[%s] ownart: %d/%d imágenes propias (%s)", video_id, rep["images"], rep["wanted"],
                                rep["problem"])
            except Exception as e:
                log.warning("[%s] ownart falló, fondos normales: %s", video_id, str(e)[:200])
        if (run.dir / "pair.json").exists() and kind != "long":    # a teaser: what is still flat gets the shots of its long video
            from .teaser import media_from_long
            for i, m in enumerate(media_from_long(run.dir, s["narration"])[:len(media)]):
                if not media[i] and not specs[i].get("_outro"):
                    media[i] = m
        for i in range(1, min(len(specs), len(media))):     # the closing card is not left on a flat background
            if specs[i].get("_outro") and not media[i]:
                last = next((m for m in reversed(media[:i]) if m and m.get("path")), None)
                if last:
                    media[i] = {k: v for k, v in last.items() if k not in ("cover", "cover_title")} | {"any_scene": True}
        track, used = sfx_mod.mix(dry["cues"], voice_dur, seed)
        from .production.tts.base import write_wav
        write_wav(run.dir / "sfx.wav", track, sfx_mod.SR)
        thumbnail_ai = False
        thumbnail_source = None
        first_from_thumb = False
        thumb_path = run.dir / "thumbnail.jpg"
        # A completed run belongs to the existing catalogue: future thumbnail changes apply only
        # while building a new video, never when an old run is resumed or forced.
        if kind in ("long", "short") and not (run.dir / "final.mp4").exists() and not thumb_path.exists():
            hero, hero_scene = visuals.best_thumbnail_pick(media, specs, s, run.dir / "thumbnail_stills")
            if art_on and oa_cfg.get("thumbnail_art", True):
                try:
                    from .production import ownart as ownart_mod
                    thumb_llm = None if oc.get("provider", "ollama") == "file" else (lambda p: LLM(oc).complete(p))
                    dedicated = ownart_mod.thumbnail_still(
                        s, signals, oa_cfg, gc_cfg, thumb_llm,
                        data_dir() / "cache" / "ownart" / "thumbnails",
                        int(oa_cfg.get("thumbnail_budget", 180)),
                        (1080, 1920) if kind == "short" else (1280, 720),
                        style.get("thumb_layout", "left"),
                    )
                    if dedicated:
                        hero, hero_scene, thumbnail_ai = dedicated, None, True
                except Exception as e:
                    log.warning("[%s] arte de miniatura falló; uso un plano del vídeo: %s", video_id, str(e)[:180])
            thumbnail_source = str(hero) if hero else None
            render_thumb = visuals.thumbnail if kind == "long" else visuals.short_thumbnail
            render_thumb(s["thumbnail_text"], style, thumb_path, photo=hero,
                         sub=s.get("thumbnail_sub") or "", tag=s.get("thumbnail_tag") or "")
            # 06-12-2026 (dueño): the Short opens on the thumbnail's picture, not on a generic background.
            if kind == "short" and hero and style.get("first_frame_from_thumbnail", True):
                first_from_thumb = first_scene_from_thumbnail(media, specs, Path(hero), hero_scene, thumbnail_ai)
        elif kind in ("long", "short") and thumb_path.exists():
            # Existing runs keep their thumbnail, including when a later stage is explicitly resumed.
            thumbnail_source = str(thumb_path)
        credits = sorted({c.strip() for m in media if m and m.get("credit") for c in m["credit"].split(";")})
        if thumbnail_ai:
            credits.append("miniatura ilustrativa generada con IA")
        run.write("visuals.json", {"engine": "motion", "media": media, "providers": status, "credits": credits,
                                   "templates": [sc["template"] for sc in dry["scenes"]], "sfx": used,
                                   "thumbnail_source": thumbnail_source, "thumbnail_ai": thumbnail_ai,
                                   "first_scene_from_thumbnail": first_from_thumb})
        return {"scenes": len(dry["scenes"]), "templates": sorted({sc["template"] for sc in dry["scenes"]}),
                "media": sum(1 for m in media if m), "ai_clips": len(ai), "sfx": len(used), "providers": status}
    run.stage("visuals", "visuals.json", s_visuals, "visuals" in forced)

    def s_music():
        mood = s.get("music_mood") if s.get("music_mood") in music.MOODS else style.get("music_mood", "tech")
        from .production import background_music as bgm
        bg = bgm.select(st, channel.slug) if bgm.enabled(st) else None   # 04-12: música propia del dueño (desactivada por defecto)
        if bg:
            run.write("music.json", bg)
            return bg
        m = music.get_track(voice_dur, mood, run.dir / "music.wav", ROOT / "assets" / "music", seed=seed)
        run.write("music.json", m)
        return m
    run.stage("music", "music.json", s_music, "music" in forced)

    def s_compose():
        vis = run.read("visuals.json")
        out = run.dir / "final.mp4"
        minfo = run.read("music.json")
        bg_params = None
        if minfo.get("background_music"):
            from .production import background_music as bgm
            bg_params = bgm.mix_params(minfo, run.dir / "voice.wav", st, voice_dur)
            if bg_params:
                run.write("music.json", {**minfo, "mix": bg_params})
        args = cmp.mux_args(run.dir / "voice.wav", Path(minfo["path"]), run.dir / "sfx.wav",
                            run.dir / "captions.ass", style, voice_dur, crf=int(st.get("render", {}).get("crf", 20)),
                            preset=st.get("render", {}).get("preset", "veryfast"), bg=bg_params)
        info = motion.render(s, tts["lines"], voice_dur, frame, style, run.dir / "voice.wav", out, args, media=vis["media"],
                             character_cfg=char_cfg, channel_dir=channel.dir, seed=seed,
                             frames_out={min(1.7, voice_dur / 2): run.dir / "cover.jpg"})
        run.write("render.json", {k: v for k, v in info.items() if k != "cues"})
        return {"file": str(out), "frames": info["frames"], "character": info["character"],
                "backgrounds": sorted({sc["background"] for sc in info["scenes"]})}
    run.stage("compose", "final.mp4", s_compose, "compose" in forced)

    def s_qa():
        ass = (run.dir / "captions.ass").read_text(encoding="utf-8")
        r = qa_mod.check(run.dir / "final.mp4", run.dir / "voice.wav", s, channel.get("format"),
                         ass.count("\nDialogue:"), frame=frame)
        d = r["duration"]
        qa_mod.contact_sheet(run.dir / "final.mp4", run.dir / "contact_sheet.jpg",
                             [0.6, d * 0.3, d * 0.55, d * 0.8, d - 0.8])
        thr = vc["verify"].get("threshold", 0.86)
        ms = tts.get("min_score")
        flg = tts.get("flagged_lines") or []
        val = f"min {ms}" if ms is not None else f"not verified ({tts.get('verification')})"
        if flg:
            val += f"; {len(flg)} flagged line(s): {flg}"
        r["checks"].append({"check": f"pronunciation: every line understood by speech recognition (>= {thr})",
                            "pass": ms is not None and ms >= thr and not flg, "blocking": bool(vc["verify"].get("blocking", False)),
                            "value": val})
        tpl = run.read("visuals.json").get("templates", [])
        r["checks"].append({"check": "visual variety: >= 4 different scene templates", "pass": len(set(tpl)) >= min(4, len(tpl)),
                            "blocking": False, "value": ", ".join(tpl)})
        counts = Counter(tpl)
        max_share = max(counts.values(), default=0) / max(len(tpl), 1)
        share_limit = float(variety.cfg(channel).get("max_template_share", 0.70))
        r["checks"].append({"check": f"visual template share <= {share_limit:.0%}",
                            "pass": max_share <= share_limit, "blocking": False,
                            "value": f"{max_share:.0%} ({counts.most_common(1)[0][0] if counts else 'none'})"})
        r["pass"] = all(c["pass"] for c in r["checks"] if c["blocking"])
        run.write("qa.json", r)
        if not r["pass"]:
            raise RuntimeError("QA failed: " + ", ".join(c["check"] for c in r["checks"] if c["blocking"] and not c["pass"]))
        return {"pass": r["pass"], "duration": round(d, 2)}
    run.stage("qa", "qa.json", s_qa, "qa" in forced)

    def s_seo():
        srcs = []
        for c in s["claims"]:
            if c["source_url"] not in srcs:
                srcs.append(c["source_url"])
        if not srcs:   # a script without figures still names where the story comes from
            srcs = [x["url"] for x in signals if x.get("url") and (x.get("extra") or {}).get("claims")][:3] \
                or [x["url"] for x in signals if x.get("url")][:3]
        # Layout: text, (chapters), voice footer, source(s), image credits, hashtags.
        desc = strip_model_links(s["description"])     # links come only from the evidence
        if s.get("teaser_of"):      # teaser Short: the link to its long video goes first (filled by teaser-link)
            from . import teaser
            desc = teaser.description_block(s, channel) + "\n\n" + desc
        from .content import promo
        song_line = promo.link_line(s, channel)    # 06-12 (el dueño): the suggested song, first line of the description
        if song_line:
            desc = song_line + "\n\n" + desc
        if kind == "long" and s.get("chapters_check", {}).get("valid"):
            desc += "\n\n" + s["chapters_check"]["block"]
        footer = channel.get("seo", f"description_footer_{tts['engine']}", "")   # e.g. a link to the voice used
        if footer:
            desc += "\n\n" + footer.strip()
        if len(srcs) == 1:
            desc += "\n\n" + channel.get("seo", "source_label", channel.get("seo", "sources_label", "Fuente:")) + " " + srcs[0]
        elif srcs:
            desc += "\n\n" + channel.get("seo", "sources_label", "Fuentes:") + "\n" + "\n".join(srcs)
        credits, extra_credits = run.read("visuals.json").get("credits", []), []
        if credits:
            # YouTube allows 5000 characters: what does not fit goes in the pinned comment, never lost
            label, room, used_c = channel.get("seo", "images_label", "Imágenes:"), 4500 - len(desc), []
            credits = sorted(credits, key=lambda c: (" – " in c, c))      # general lines first
            while credits and room - len(credits[0]) - 2 > 60:
                room -= len(credits[0]) + 2
                used_c.append(credits.pop(0))
            extra_credits = list(credits)
            if used_c or extra_credits:
                desc += "\n\n" + label + " " + "; ".join(used_c) + (" (sigue en el comentario fijado)" if extra_credits else "")
        key = "disclosure_owner_voice" if tts["owner_voice"] else "disclosure_stock_voice"
        if channel.get("seo", "disclosure_in_description", False) and channel.get("seo", key, ""):
            desc += "\n\n" + channel.get("seo", key)
        tags, hashtags = list(s.get("tags") or []), list(s.get("hashtags") or [])[:3]
        if kind == "long":
            from .content.script import _scrub_shorts, _SHORTS_TAG_RE
            tags, hashtags = _scrub_shorts(tags), _scrub_shorts(hashtags)
            desc = _SHORTS_TAG_RE.sub("", desc)
        if hashtags:
            desc += "\n\n" + " ".join(hashtags)
        tags_out, total = [], 0
        for t in tags:
            if total + len(t) + 1 > 480:
                break
            tags_out.append(t)
            total += len(t) + 1
        tags = tags_out
        if kind == "short":   # 03-12: re-rank titles now that visuals.json exists (visual-promise needs a real clip)
            from .content import titles as titlepat
            real = titlepat.has_real_footage(run.read("visuals.json"))
            ranked = titlepat.rank_titles(list(dict.fromkeys((s.get("titles") or []) + [s.get("title") or ""])),
                                          s.get("thumbnail_text"), channel.language,
                                          has_real_footage=real, evidence={"signals": signals, **s})
            if ranked and ranked[0]["title"] != s["title"]:
                log.info("[%s] título reelegido tras los planos (%s -> %s, patrón=%s, plano_real=%s)",
                         video_id, s["title"], ranked[0]["title"], ranked[0].get("pattern"), real)
                s["title"] = ranked[0]["title"][:100]
            if ranked:
                s["title_scores"] = ranked
                s["title_footage"] = real
                run.write("script.json", s)
        seo = {"title": s["title"], "description": desc, "tags": tags, "hashtags": hashtags,
               "title_scores": s["title_scores"], "cover": str(run.dir / "cover.jpg"), "kind": kind,
               "thumbnail": str(run.dir / "thumbnail.jpg") if kind in ("long", "short") and (run.dir / "thumbnail.jpg").exists() else None}
        if s.get("budget"):
            seo["budget"] = s["budget"]
        from .content import closing
        question = closing.pinned_question(s, channel.language) if closing.enabled(channel) else ""
        if s.get("outro") or question:   # 03-12: the pinned comment opens with a short question tied to the video, then the sources
            lbl = channel.get("seo", "source_label", "Fuente:") if len(srcs) == 1 else channel.get("seo", "sources_label", "Fuentes:")
            seo["pinned_comment"] = "\n\n".join(x for x in (
                question, song_line,
                f"{lbl} " + srcs[0] if len(srcs) == 1 else lbl + "\n" + "\n".join(srcs) if srcs else "",
                footer.strip() if footer else "") if x)
        if extra_credits:
            seo["pinned_comment"] = (seo.get("pinned_comment", "") + "\n\nImágenes: " + "; ".join(extra_credits)).strip()
        minfo = run.read("music.json") if (run.dir / "music.json").exists() else {}
        if minfo.get("background_music"):   # 04-12: qué canción del dueño lleva el vídeo (para citarla luego)
            seo["background_music"] = {k: minfo.get(k) for k in ("file", "title", "artist", "energy", "niche")}
        if s.get("promo_song"):             # 06-12: which song this Short suggested (to measure which one pulls)
            seo["promo_song"] = s["promo_song"]
        run.write("seo.json", seo)
        return {"title": s["title"]}
    run.stage("seo", "seo.json", s_seo, "seo" in forced)

    hold = mark_hold(run, tts)
    with db.connect() as con:
        con.execute("UPDATE videos SET status='ready', title=?, file_path=?, updated_at=? WHERE id=?",
                    (s["title"], str(run.dir / "final.mp4"), db.now(), video_id))
        con.execute("UPDATE opportunities SET status='produced' WHERE id=?", (opp["id"],))
    if hold:
        log.warning("[%s] RETENIDO para revisar (no se sube): %s", video_id, hold["text"][:300])
    return run


def first_scene_from_thumbnail(media: list, specs: list[dict], hero: Path, hero_scene: int | None,
                               ai_art: bool) -> bool:
    """Put the thumbnail's picture behind the Short's opening scene (and its loop line, so the loop stays
    seamless). When the picture already comes from scene 0 (its photo or a frame of its clip), scene 0 is left
    as it is: same image, and a clip keeps its motion. True if scene 0 shows the thumbnail's picture."""
    if not media or not hero.is_file():
        return False
    if hero_scene == 0 and not ai_art:
        return True
    src = media[hero_scene] if hero_scene is not None and hero_scene < len(media) and media[hero_scene] else {}
    credit = "imagen generada con IA" if ai_art else (src.get("credit") or "")
    first = {"kind": "image", "path": str(hero), "source": "thumbnail", "credit": credit,
             "provider": "ownart" if ai_art else src.get("provider")}
    media[0] = first
    for i, sp in enumerate(specs[:len(media)]):
        if i and sp.get("_loop"):
            media[i] = {**first, "any_scene": True}
    return True


def mark_hold(run, tts: dict) -> dict | None:
    """Hold voice or editorial quality issues from automatic upload and route them for review."""
    from .production import tts_gate
    voice_hold = tts_gate.hold_for(tts, tts_gate.cfg())
    if voice_hold:
        voice_hold["text"] = tts_gate.hold_text(voice_hold)

    script_path = run.dir / "script.json"
    script = json.loads(script_path.read_text(encoding="utf-8")) if script_path.exists() else {}
    editorial = script.get("editorial_hold") if isinstance(script, dict) else None
    qa_path = run.dir / "qa.json"
    qa = json.loads(qa_path.read_text(encoding="utf-8")) if qa_path.exists() else {}
    failed_visual = next((c for c in qa.get("checks", [])
                          if c.get("check", "").startswith("visual template share") and not c.get("pass")), None)
    if failed_visual:
        editorial = dict(editorial or {})
        reasons = list(editorial.get("reasons") or [])
        reasons.append(f"Demasiada concentración de plantilla visual: {failed_visual.get('value')}.")
        editorial["reason"] = editorial.get("reason") or "El vídeo necesita una revisión editorial."
        editorial["reasons"] = list(dict.fromkeys(reasons))
        script["editorial_hold"] = editorial
        run.write("script.json", script)

    hold = None
    editorial_text = "; ".join((editorial or {}).get("reasons") or [])
    if voice_hold and editorial:
        hold = {"reason": "review", "voice": voice_hold, "editorial": editorial,
                "text": f"{voice_hold['text']}; revisión editorial: {editorial_text}"[:600]}
    elif voice_hold:
        hold = voice_hold
    elif editorial:
        hold = {"reason": "editorial", "editorial": editorial,
                "text": (editorial.get("reason") or "Revisión editorial") + ": " + editorial_text}
    p = run.dir / "hold.json"
    if hold:
        run.write("hold.json", hold)
    elif p.exists():
        p.unlink()
    with db.connect() as con:
        con.execute("UPDATE videos SET hold=? WHERE id=?", (hold["text"] if hold else None, run.id))
    return hold


def held(run_dir) -> dict | None:
    p = Path(run_dir) / "hold.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            return {"text": "hold.json ilegible"}
    # Defense in depth: a missing/stale hold.json must not make an editorially flagged run publishable.
    sp = Path(run_dir) / "script.json"
    if sp.exists():
        try:
            editorial = json.loads(sp.read_text(encoding="utf-8")).get("editorial_hold")
            if editorial:
                reasons = "; ".join(editorial.get("reasons") or [])
                return {"reason": "editorial", "editorial": editorial,
                        "text": (editorial.get("reason") or "Revisión editorial") + (": " + reasons if reasons else "")}
        except (ValueError, AttributeError):
            return {"text": "script.json ilegible durante el control editorial"}
    return None


def _tts_reusing(eng, spoken: list[str], display: list[str], run_dir: Path, synth_all) -> tuple[list, list[int]]:
    """Synthesise only what is new: a line whose spoken text, engine and audio file are the same as in the
    previous tts.json (and that was not flagged) keeps its take. Returns (chunks, reused line indexes)."""
    from .production.tts.base import Chunk, read_wav
    prev_p = run_dir / "tts.json"
    keep: dict[int, Chunk] = {}
    redo_p = run_dir / "tts_redo.json"          # written by repair(): {"all": true} or {"lines": [...]}
    redo = json.loads(redo_p.read_text(encoding="utf-8")) if redo_p.exists() else {}
    if redo:
        redo_p.unlink()
    if prev_p.exists() and not redo.get("all"):
        try:
            prev = json.loads(prev_p.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
        if prev.get("engine") == eng.name:
            by_text: dict[str, dict] = {}
            for ln in prev.get("lines", []):
                if ln.get("path") and not ln.get("flagged") and Path(ln["path"]).exists():
                    by_text.setdefault(ln["spoken"], ln)
            for i, sp in enumerate(spoken):
                ln = by_text.get(sp)
                if ln and i not in set(redo.get("lines") or []):
                    pcm, sr = read_wav(Path(ln["path"]))
                    a = ln["start"]
                    keep[i] = Chunk(display[i], Path(ln["path"]), len(pcm) / sr,
                                    {"score": ln.get("score"), "attempts": ln.get("attempts"), "heard": ln.get("heard"),
                                     "flagged": False, "spoken": sp, "asr": prev.get("verification"),
                                     "words": [{"w": w["w"], "start": w["start"] - a, "end": w["end"] - a}
                                               for w in ln.get("words") or []]})
    todo = [i for i in range(len(spoken)) if i not in keep]
    if redo or prev_p.exists():     # a second take of the same text: another seed, or it would sound the same
        eng.cfg = {**eng.cfg, "seed": int(eng.cfg.get("seed", 1234)) + 7919 * (1 + int(time.time()) % 97)}
    if not keep:
        return synth_all(eng, spoken, run_dir / ("tts" if not prev_p.exists() else
                                                  f"tts_redo_{time.strftime('%Y%m%d-%H%M%S')}"), display=display), []
    new = []
    if todo:   # new takes go to their own folder: the kept files must not be overwritten
        out = run_dir / f"tts_redo_{time.strftime('%Y%m%d-%H%M%S')}"
        new = synth_all(eng, [spoken[i] for i in todo], out, display=[display[i] for i in todo])
    got = dict(zip(todo, new))
    log.info("tts: %d line(s) reused from the previous take, %d synthesised", len(keep), len(todo))
    return [keep.get(i) or got[i] for i in range(len(spoken))], sorted(keep)


# which stages a failed QA check points at -> (first stage to redo, stages to keep even if after it)
REPAIRS = [("pronunciation", "tts", ("genclips",)), ("dead air", "tts", ("genclips",)),
           ("caption", "captions", ("genclips",)), ("black", "visuals", ("genclips",)),
           ("loud", "compose", ()), ("peak", "compose", ()), ("audio", "compose", ()), ("resolution", "compose", ()),
           ("variety", "visuals", ("genclips",))]
NOT_REPAIRABLE = ("duration", "fact", "title", "figure")


def repair_plan(qa: dict) -> tuple[str, tuple[str, ...]] | None:
    """The cheapest re-run that can fix the blocking failures of qa.json, or None when only a new script
    can (wrong length, unsourced figure, bad title)."""
    failed = [c["check"].lower() for c in qa.get("checks", []) if c.get("blocking") and not c.get("pass")]
    if not failed:
        return None
    order = ["script", "tts", "captions", "precheck", "genclips", "visuals", "music", "compose", "qa", "seo"]
    start, keep = None, set(order)
    for chk in failed:
        if any(k in chk for k in NOT_REPAIRABLE):
            return None
        hit = next(((st, kp) for key, st, kp in REPAIRS if key in chk), None)
        if hit is None:
            return None
        if start is None or order.index(hit[0]) < order.index(start):
            start = hit[0]
        keep &= set(hit[1])
    return start, tuple(sorted(keep))


def repair(channel: Channel, video_id: str, llm_cfg: dict | None = None) -> Run | None:
    """Re-run only what a failed QA needs (e.g. re-voice the flagged lines and re-render, keeping the AI
    shots). None when the failure needs a new script."""
    run = Run(channel, video_id)
    qa_p = run.dir / "qa.json"
    if not qa_p.exists():
        return None
    plan = repair_plan(run.read("qa.json"))
    if plan is None:
        return None
    start, keep = plan
    opp = run.read("opportunity.json")
    if start == "tts":       # dead air: every line again; pronunciation: the flagged ones (default reuse rule)
        failed = " ".join(c["check"] for c in run.read("qa.json")["checks"] if c.get("blocking") and not c.get("pass"))
        run.write("tts_redo.json", {"all": True} if "dead air" in failed else {"lines": []})
    log.info("[%s] repair: redo from %s, keeping %s", video_id, start, ", ".join(keep) or "nothing")
    run.manifest.setdefault("repairs", []).append({"from": start, "keep": list(keep), "at": time.time()})
    run.save()
    return make(channel, opp, llm_cfg, video_id=video_id, force_from=start, keep_stages=keep)


def publish(channel: Channel, video_id: str, dry_run: bool = True, privacy: str | None = None,
            publish_at: str | None = None) -> dict:
    from .publish.youtube import upload
    run = Run(channel, video_id)
    seo = run.read("seo.json")
    if not run.read("qa.json")["pass"]:
        raise RuntimeError("refusing to publish a video that failed QA")
    h = held(run.dir)
    if h:
        raise RuntimeError("vídeo retenido para revisar, no se sube: " + str(h.get("text") or h.get("reason"))[:300])
    if "{{LONG_VIDEO_URL}}" in seo.get("description", ""):
        raise RuntimeError("teaser without the link to its long video: upload the long one first, then "
                           "python -m yan teaser-link -c " + channel.slug + " " + video_id)
    privacy = privacy or channel.get("publish", "default_privacy", "private")
    res = upload(settings(), channel, video_id, run.dir / "final.mp4", seo, privacy, publish_at,
                 dry_run=dry_run, out_dir=run.dir)
    run.manifest["publish"] = {k: v for k, v in res.items() if k != "body"}
    run.save()
    return res


def tiktok_draft(channel: Channel, video_id: str, dry_run: bool = True, force: bool = False) -> dict:
    """Send a vertical Short to the TikTok inbox as a draft. Never auto-publishes."""
    from .publish.tiktok import upload_draft
    return upload_draft(channel, video_id, dry_run=dry_run, force=force)


def maybe_tiktok_draft(channel: Channel, video_id: str) -> dict | None:
    """Pipeline hook: no-op unless [tiktok] enabled=true. A failure must not break production."""
    if not settings().get("tiktok", {}).get("enabled", False):
        return None
    try:
        return tiktok_draft(channel, video_id, dry_run=False)
    except Exception as e:
        return {"status": "error", "error": f"{type(e).__name__}: {e}"[:500]}


# ------------------------------------------------------------------ reuse of approved scripts
def _opportunity_for(channel: Channel, topic: str, angle: str, sources, factors: dict, origin: str) -> dict:
    fp = fingerprint(f"{topic} {origin}")
    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO opportunities(channel,topic,angle,score,factors,sources,fingerprint,status,"
                    "created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                    (channel.slug, topic, angle, factors.get("score"), db.j(factors), db.j(sources), fp, "selected",
                     db.now()))
        return dict(con.execute("SELECT * FROM opportunities WHERE channel=? AND fingerprint=?",
                                (channel.slug, fp)).fetchone())


def localize(src: Channel, video_id: str, dst: Channel, llm_cfg: dict | None = None) -> Run:
    from .content.adapt import localize as loc
    from .content.llm import LLM
    r = Run(src, video_id)
    script, opp = r.read("script.json"), r.read("opportunity.json")
    sigs = opp["sources"]
    new = loc(script, dst, sigs, LLM(llm_cfg or settings().get("llm", {})))
    new["origin"] = {"localized_from": f"{src.slug}/{video_id}"}
    o = _opportunity_for(dst, opp["topic"], opp.get("angle", ""), sigs, opp.get("factors") or {}, f"loc:{src.slug}/{video_id}")
    return make(dst, o, script_obj=new, force_from="script")


def derive_shorts(src: Channel, video_id: str, dst: Channel, n: int = 3, llm_cfg: dict | None = None) -> list[Run]:
    from .content.adapt import derive_shorts as der
    from .content.llm import LLM
    r = Run(src, video_id)
    script, opp = r.read("script.json"), r.read("opportunity.json")
    sigs = opp["sources"]
    runs = []
    for i, sh in enumerate(der(script, dst, sigs, LLM(llm_cfg or settings().get("llm", {})), n)):
        sh["origin"] = {"derived_from": f"{src.slug}/{video_id}", "index": i}
        o = _opportunity_for(dst, f"{opp['topic']} · {sh['title']}", sh.get("hook", ""), sigs,
                             opp.get("factors") or {}, f"der:{src.slug}/{video_id}/{i}")
        runs.append(make(dst, o, script_obj=sh, video_id=f"{video_id}-s{i + 1}", force_from="script"))
    return runs
