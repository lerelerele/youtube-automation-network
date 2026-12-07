"""Continuous production: research -> best topic -> facts -> script -> video -> export, forever.

    python -m yan factory -c tech-es            # one channel
    python -m yan factory -c tech-es,tech-en    # several, taking turns
    python -m yan factory --once -c tech-es     # make one video and stop
    python -m yan stop                          # finish the current video, then stop

How it behaves
  * Topics come from the channel's research collectors. When none is left it researches again
    (not more often than `research_every_minutes`) and otherwise sleeps: it never repeats a topic.
  * A topic whose evidence has fewer than `min_facts` facts is not turned into a video.
  * A script rejected by the gates (figures without source, copied lines, invented names, QA) is
    retried once, then the topic is dropped. The reason is stored in the opportunity.
  * A broken tool (Ollama down, voice model failing, FFmpeg) is NOT the topic's fault: the topic is
    kept and the factory waits before trying again.
  * It can be closed at any moment. Finished stages are kept; the next start resumes the video.
  * Only one factory runs at a time (lock file). Uploads only privately, when [publish] is enabled.
  * A video that fails QA is first repaired (only the failing stages are redone, see pipeline.repair);
    only if that is not possible / not enough does the topic get a new script.
  * Words the voice check heard wrong are learned between videos ([lexicon] auto_learn in settings.toml,
    at most `auto_learn_max_words` (1) per pass, `auto_learn_candidates` (4) respellings each; see production/tts/lexicon_learn.py).
  * [teaser] enabled = true in a channel.toml: each topic becomes a 16:9 long video + a ~20 s vertical
    teaser Short pointing to it (yan/teaser.py). The long one is uploaded first, then the link is put in
    the teaser's description and the teaser is uploaded.

settings.toml (all optional):
    [factory]
    channels = ["tech-es"]          # used when -c is not given
    research_every_minutes = 45
    idle_minutes = 15               # sleep when there is nothing to make
    max_per_day = 0                 # per channel; 0 = no limit
    topic_max_age_days = 4          # a topic first seen longer ago is dropped
    min_facts = 3
    max_pages_per_topic = 4         # article pages read to complete the evidence
    max_attempts = 2
    keep_awake = true               # Windows: do not let the PC go to sleep while the factory runs
    [factory.localize]              # after each video, the same script for other channels
    # tech-es = ["tech-en", "tech-pt"]
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

from . import db, export, pipeline
from .config import data_dir, load_channel, settings
from .winenv import user_env_from_registry
from .research import news

log = logging.getLogger("yan.factory")

DEFAULTS = {"research_every_minutes": 45, "idle_minutes": 15, "max_per_day": 0, "topic_max_age_days": 4,
            "min_facts": 3, "max_pages_per_topic": 4, "max_attempts": 2, "collector_retry_hours": 6}


class Stop(Exception):
    pass


def stop_file() -> Path:
    return data_dir() / "STOP"


def request_stop() -> Path:
    stop_file().parent.mkdir(parents=True, exist_ok=True)
    stop_file().write_text(datetime.now().isoformat(), encoding="utf-8")
    return stop_file()


def check_stop():
    if stop_file().exists():
        raise Stop()


def sleep(seconds: float):
    end = time.time() + seconds
    while time.time() < end:
        check_stop()
        time.sleep(min(5, max(0.0, end - time.time())))


@contextmanager
def single_instance():
    """The OS releases the lock when the process dies, so a crash never blocks the next start."""
    path = data_dir() / "factory.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise RuntimeError("ya hay una fábrica en marcha (otra ventana). Ciérrala o usa: python -m yan stop")
    try:
        yield
    finally:
        f.close()


@contextmanager
def keep_awake(enabled: bool = True):
    """Windows goes to sleep after a while without keyboard or mouse; that would stop production.
    The screen may still turn off. No effect on other systems."""
    k32 = None
    if enabled and sys.platform == "win32":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetThreadExecutionState(0x80000000 | 0x00000001)     # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        except Exception:
            k32 = None
    try:
        yield
    finally:
        if k32 is not None:
            k32.SetThreadExecutionState(0x80000000)


# ------------------------------------------------------------------ tools
def ensure_llm(st: dict, wait: int = 40) -> tuple[bool, str]:
    cfg = st.get("llm", {})
    if cfg.get("provider", "ollama") != "ollama":
        return True, "ok"
    url = cfg.get("base_url", "http://127.0.0.1:11434").rstrip("/") + "/api/tags"
    model = cfg.get("model", "qwen2.5:14b-instruct")

    def tags():
        with urllib.request.urlopen(url, timeout=5) as r:
            return [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
    try:
        names = tags()
    except OSError:
        exe = shutil.which("ollama")
        if not exe:
            return False, "Ollama no responde y no está en el PATH"
        log.info("Ollama no responde: lo arranco (ollama serve)")
        flags = 0x00000008 | 0x08000000 if sys.platform == "win32" else 0   # DETACHED_PROCESS | CREATE_NO_WINDOW
        subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
        names, end = None, time.time() + wait
        while time.time() < end and names is None:
            time.sleep(2)
            try:
                names = tags()
            except OSError:
                pass
        if names is None:
            return False, "Ollama no arranca"
    if model not in names and not (":" not in model and any(n.split(":")[0] == model for n in names)):
        return False, f"el modelo {model} no está descargado (ollama pull {model})"
    return True, "ok"


def made_today(slug: str) -> int:
    midnight = datetime.combine(date.today(), datetime.min.time()).timestamp()
    with db.connect() as con:
        return con.execute("SELECT count(*) FROM videos WHERE channel=? AND status='ready' AND created_at>=?",
                           (slug, midnight)).fetchone()[0]


# ------------------------------------------------------------------ choosing what to make
def resumable(slug: str) -> tuple[dict, str] | None:
    """A video that was being produced when the factory was closed (its script already exists)."""
    with db.connect() as con:
        rows = con.execute(
            "SELECT o.*, v.id AS vid, v.run_dir AS vdir FROM opportunities o JOIN videos v ON v.opportunity_id=o.id "
            "WHERE o.channel=? AND v.channel=? AND o.status='selected' AND v.status='producing' "
            "ORDER BY v.created_at DESC", (slug, slug)).fetchall()
    for r in rows:
        d = dict(r)
        vid, vdir = d.pop("vid"), d.pop("vdir")
        if vdir and (Path(vdir) / "script.json").exists():
            return d, vid
    return None


def release_orphans(slug: str):
    """Topics selected by a run that died before writing a script go back to the queue."""
    with db.connect() as con:
        for r in con.execute("SELECT o.id FROM opportunities o WHERE o.channel=? AND o.status='selected' AND NOT EXISTS "
                             "(SELECT 1 FROM videos v WHERE v.opportunity_id=o.id AND v.status='ready')", (slug,)).fetchall():
            con.execute("UPDATE opportunities SET status='new' WHERE id=?", (r["id"],))


class Factory:
    def __init__(self, slugs: list[str], once: bool = False, limit: int = 0):
        self.slugs, self.once, self.limit = slugs, once, limit
        self.last_research: dict[str, float] = {}
        self.failed_collectors: dict[tuple[str, str], float] = {}
        self.made = 0
        self.infra_streak = 0
        self.infra_by_opp: dict[int, int] = {}

    def cfg(self) -> dict:
        return {**DEFAULTS, **settings().get("factory", {})}

    # -- research
    def research(self, ch):
        cfg = self.cfg()
        now = time.time()
        skip = {n for (s, n), t in self.failed_collectors.items()
                if s == ch.slug and now - t < cfg["collector_retry_hours"] * 3600}
        rep: dict = {}
        opps = pipeline.research(ch, skip=skip, report_out=rep)
        self.last_research[ch.slug] = time.time()
        for c in rep.get("collectors", []):
            if c["ok"]:
                bad = [f for f in c.get("feeds", []) if not f["ok"]]
                log.info("[%s] investigación · %s: %s señales%s", ch.slug, c["name"], c.get("signals"),
                         f" ({len(bad)} feeds con error: {', '.join(str(f.get('feed') or f.get('query') or '?') for f in bad)})" if bad else "")
            elif not c.get("reason", "").startswith("skipped"):
                log.warning("[%s] investigación · %s no disponible: %s", ch.slug, c["name"], c.get("reason"))
                self.failed_collectors[(ch.slug, c["name"])] = time.time()
        good = [o for o in opps if o["status"] == "new" and o["score"] >= ch.get("strategy", "min_opportunity_score", 55)]
        log.info("[%s] investigación: %s temas, %s nuevos por encima del umbral", ch.slug, len(opps), len(good))

    def refresh_feedback(self):
        """Read the owner's folders (and YouTube views, every few hours) before choosing a topic."""
        from .analytics import feedback
        try:
            out = feedback.refresh()
        except Exception as e:                 # learning is a bonus: never stop production for it
            log.warning("no pude leer las carpetas/visitas: %s", e)
            return
        yt = out.get("youtube")
        if yt:
            if yt.get("ok"):
                log.info("YouTube: %s subidas, %s emparejadas con vídeos de YAN", yt["uploads"], yt["matched"])
            elif not getattr(self, "_yt_warned", False):
                log.info("visitas de YouTube no disponibles: %s", yt.get("reason"))
                self._yt_warned = True

    def next(self, ch) -> tuple[dict, str | None] | None:
        cfg = self.cfg()
        r = resumable(ch.slug)
        if r:
            why = pipeline.check_freshness(r[0])
            if why:
                log.warning("[%s] no retomo «%s»: %s", ch.slug, (r[0].get("topic") or "")[:120], why)
                self.set_opp(r[0]["id"], "expired", why)
                r = None
            else:
                log.info("[%s] retomo un vídeo a medias: %s", ch.slug, r[0]["topic"])
                return r
        release_orphans(ch.slug)
        self.refresh_feedback()
        if pipeline.evergreen_wanted(ch) and time.time() - self.last_research.get(ch.slug, 0) >= cfg["research_every_minutes"] * 60:
            log.info("[%s] faltan temas atemporales para la cuota: investigo antes de elegir", ch.slug)
            self.research(ch)
        opp = pipeline.select(ch, max_age_days=cfg["topic_max_age_days"])
        if not opp and time.time() - self.last_research.get(ch.slug, 0) >= cfg["research_every_minutes"] * 60:
            self.research(ch)
            opp = pipeline.select(ch, max_age_days=cfg["topic_max_age_days"])
        return (opp, None) if opp else None

    def mail(self, slug: str, out: dict):
        from . import notify
        try:
            to = notify.video_ready(slug, out)
            if to:
                log.info("[%s]   email enviado a %s", slug, to)
        except Exception as e:                    # an e-mail problem never stops production
            log.error("[%s]   no se ha podido enviar el email: %s: %s", slug, type(e).__name__, e)

    # -- one video
    def set_opp(self, opp_id: int, status: str, error: str | None = None, attempts: int | None = None):
        with db.connect() as con:
            con.execute("UPDATE opportunities SET status=?, last_error=COALESCE(?, last_error), "
                        "attempts=COALESCE(?, attempts) WHERE id=?", (status, error, attempts, opp_id))

    def upload(self, ch, video_id: str, st: dict):
        """Private upload to YouTube after export, when [publish] enabled globally and in the channel.
        Never opens a browser: without token.json (run `python -m yan youtube-login` once) it only warns.
        A failed upload never stops production; the video is still in listos/."""
        if not (st.get("publish", {}).get("enabled") and ch.get("publish", "enabled", False)):
            return
        if not (ch.secrets_dir / "token.json").exists():
            log.warning("[%s]   no se sube a YouTube: falta el inicio de sesión (python -m yan youtube-login)", ch.slug)
            return
        h = pipeline.held(pipeline.Run(ch, video_id).dir)
        if h:                                     # voice/editorial review hold; never auto-upload
            log.warning("[%s]   RETENIDO, no se sube a YouTube: %s", ch.slug, str(h.get("text") or "")[:300])
            return
        try:
            res = pipeline.publish(ch, video_id, dry_run=False, privacy="private")
            if res.get("status") == "uploaded":
                log.info("[%s]   SUBIDO a YouTube (privado): https://youtu.be/%s", ch.slug, res["youtube_id"])
            elif res.get("status") == "queued":
                from .publish import pacing
                iv = pacing.current_interval_minutes(st)
                log.info("[%s]   EN COLA para YouTube (se sube más tarde, con ritmo, cada %s min): %s",
                         ch.slug, iv, res.get("reason"))
            else:
                log.info("[%s]   YouTube: %s", ch.slug, res.get("status"))
        except KeyboardInterrupt:
            raise
        except Exception as e:
            log.error("[%s]   no se ha podido subir a YouTube: %s: %s", ch.slug, type(e).__name__, e)

    def upload_tiktok(self, ch, video_id: str, st: dict):
        """Inbox draft on TikTok when [tiktok] enabled=true. Off by default. Never publishes alone.
        A failure never stops production."""
        if not (st.get("tiktok") or {}).get("enabled", False):
            return
        from .publish.tiktok import token_path, TikTokError
        if pipeline.held(pipeline.Run(ch, video_id).dir):
            return
        if not token_path().exists():
            log.warning("[%s]   no se envía borrador a TikTok: falta python -m yan tiktok auth", ch.slug)
            return
        try:
            res = pipeline.tiktok_draft(ch, video_id, dry_run=False)
            if res.get("status") in ("inbox", "already"):
                log.info("[%s]   borrador TikTok (inbox): %s %s", ch.slug, res.get("tiktok_status"),
                         res.get("tiktok_publish_id") or "")
            elif res.get("status") == "ineligible":
                log.info("[%s]   TikTok omitido: %s", ch.slug, res.get("reason"))
            else:
                log.info("[%s]   TikTok: %s", ch.slug, res.get("status"))
        except KeyboardInterrupt:
            raise
        except Exception as e:
            log.error("[%s]   no se ha podido enviar el borrador a TikTok: %s: %s", ch.slug, type(e).__name__, e)

    def produce(self, ch, opp: dict, vid: str | None) -> str:
        """-> 'ready' | 'dropped' | 'retry' | 'infra'"""
        cfg, st = self.cfg(), settings()
        attempts = opp.get("attempts") or 0
        signals = json.loads(opp["sources"]) if isinstance(opp["sources"], str) else opp["sources"]
        log.info("[%s] TEMA (%.0f/100): %s", ch.slug, opp.get("score") or 0, opp["topic"])
        from .content.quality import foreign_lines
        if foreign_lines([opp["topic"]], ch.language, least=2):      # the same story comes in the channel's language from others
            self.set_opp(opp["id"], "dropped", "headline in another language")
            log.info("[%s]   descartado: el titular no está en el idioma del canal", ch.slug)
            return "dropped"

        if vid is None and news.count_facts(signals) < cfg["min_facts"]:
            signals, read = news.enrich(signals, max_pages=cfg["max_pages_per_topic"])
            for r in read:
                log.info("[%s]   fuente %s: %s", ch.slug, r["url"], f"{r['facts']} datos" if r["ok"] else r["reason"])
            with db.connect() as con:
                con.execute("UPDATE opportunities SET sources=? WHERE id=?", (db.j(signals), opp["id"]))
        if vid is None and news.count_facts(signals) < cfg["min_facts"]:
            self.set_opp(opp["id"], "dropped", f"evidence too thin: {news.count_facts(signals)} facts")
            log.info("[%s]   descartado: las fuentes no dan datos suficientes para un guion", ch.slug)
            return "dropped"
        opp = {**opp, "sources": signals}

        why = pipeline.check_freshness(opp, signals)
        if why:
            self.set_opp(opp["id"], "expired", why)
            log.warning("[%s]   caducado al producir: %s (%s)", ch.slug, why, opp.get("topic"))
            return "dropped"

        resumed = vid is not None
        ok, why = ensure_llm(st)
        if not ok:
            log.error("[%s]   %s", ch.slug, why)
            return "infra"                        # stays 'selected'; it goes back to the queue on the next pass

        teaser_mode = bool((ch.get("teaser") or {}).get("enabled"))
        long_kind = (ch.get("format") or {}).get("kind") == "long"
        if teaser_mode:
            base = (vid[:-2] if vid and vid[-2:] in ("-L", "-T", "-S") else vid) or \
                f"{date.today():%Y%m%d}-{ch.slug}-{opp['fingerprint'][:8]}"
            vids = [base + "-L", base + "-T", base + "-S"]
            vid = vid or vids[0]
        else:
            vid = vid or f"{date.today():%Y%m%d}-{ch.slug}-{opp['fingerprint'][:8]}"
            if vid.endswith("-S"):
                vid = vid[:-2]
            vids = [vid, vid + "-S"]
        pair = None
        try:
            try:
                force = "script" if attempts and not resumed else None
                if teaser_mode:
                    # entry bar -> long + teaser (8 min or 90-300 s) -> final fallback: the 30-58 s Short
                    from . import teaser
                    kind, res = teaser.make_best(ch, opp, video_base=base, force_from=force)
                    if kind == "pair":
                        pair = res
                        run = pair[0]
                    else:
                        run = res
                        log.info("[%s]   se entrega %s", ch.slug,
                                 "solo el vídeo largo" if kind == "long" else "el Short de 30-58 s (respaldo)")
                elif long_kind:
                    run = self.make_long_or_short(ch, opp, vid, force)
                else:
                    run = pipeline.make(ch, opp, video_id=vid, force_from=force)
            except (KeyboardInterrupt, Stop):
                raise
            except pipeline.StaleAnnouncement:
                raise
            except Exception as first:
                run = self.try_repair(ch, vids, first)
                if run is None:
                    raise first
                if teaser_mode and not run.id.endswith("-S"):   # repaired part done: finish the pair
                    from . import teaser
                    pair = teaser.make_pair(ch, opp, video_base=base)
                    run = pair[0]
        except KeyboardInterrupt:
            raise
        except pipeline.StaleAnnouncement as e:
            self.set_opp(opp["id"], "expired", str(e))
            log.warning("[%s]   caducado: %s", ch.slug, e)
            return "dropped"
        except Exception as e:
            with db.connect() as con:
                row = con.execute("SELECT stage FROM stages WHERE video_id IN (%s) AND status='failed'"
                                  % ",".join("?" * len(vids)), vids).fetchone()
            stage = row["stage"] if row else None
            msg = f"{stage or 'pipeline'}: {type(e).__name__}: {e}"[:600]
            content = (stage == "script" and isinstance(e, (ValueError, KeyError))) or stage in ("qa", "precheck")
            if "ElevenLabs cap" in msg or "ElevenLabs credits" in msg:
                self.set_opp(opp["id"], "selected", msg)  # not the topic's fault: keep it for when there is budget
                reset = time.strftime("%H:%M", time.localtime(((time.time() - 8 * 3600) // 86400 + 1) * 86400 + 8 * 3600)) \
                    if "cap" in msg else None
                log.warning("[%s]   %s: %s. Espero sin gastar más%s.", ch.slug,
                            "tope diario de YAN alcanzado (no son tus créditos de ElevenLabs; súbelo en "
                            "voice.elevenlabs_max_chars_per_day)" if reset else "sin créditos en ElevenLabs",
                            e, f"; se renueva a las {reset}" if reset else "")
                return "budget"
            if not content:
                n = self.infra_by_opp[opp["id"]] = self.infra_by_opp.get(opp["id"], 0) + 1
                if n >= 3:                        # the same video keeps breaking the tools: move on
                    self.set_opp(opp["id"], "dropped", msg)
                    log.error("[%s]   descartado: fallo técnico repetido en %s: %s", ch.slug, stage or "pipeline", e)
                    return "dropped"
                self.set_opp(opp["id"], "selected", msg)
                log.error("[%s]   fallo técnico en %s (el tema se conserva): %s", ch.slug, stage or "pipeline", e)
                return "infra"
            attempts += 1
            if attempts < cfg["max_attempts"]:
                self.set_opp(opp["id"], "new", msg, attempts)
                log.warning("[%s]   guion rechazado (%s). Se reintenta más tarde.", ch.slug, e)
                return "retry"
            self.set_opp(opp["id"], "dropped", msg, attempts)
            log.warning("[%s]   descartado tras %s intentos: %s", ch.slug, attempts, e)
            return "dropped"

        if pair is not None:
            self.finish_pair(ch, pair, st)
            self.learn_words(ch)
            return "ready"
        try:
            out = export.export_video(ch.slug, run.id, st)
            log.info("[%s]   LISTO -> %s", ch.slug, out["file"])
            self.mail(ch.slug, out)
        except Exception as e:                    # the video exists; copying it is retried at the next start
            log.error("[%s]   vídeo terminado pero no se ha podido copiar a la carpeta de salida: %s: %s",
                      ch.slug, type(e).__name__, e)
        self.upload(ch, run.id, st)
        self.upload_tiktok(ch, run.id, st)
        self.learn_words(ch)
        for target in (st.get("factory", {}).get("localize", {}) or {}).get(ch.slug, []):
            check_stop()
            try:
                dst = load_channel(target)
                lrun = pipeline.localize(ch, run.id, dst)
                lout = export.export_video(target, lrun.id, st)
                log.info("[%s]   LISTO (versión de %s) -> %s", target, ch.slug, lout["file"])
                self.mail(target, lout)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                log.error("[%s]   la versión para %s ha fallado: %s: %s", ch.slug, target, type(e).__name__, e)
        return "ready"

    def make_long_or_short(self, ch, opp: dict, vid: str, force: str | None):
        """kind=long channel without teaser: entry bar first; a long script that fails every
        attempt (8 min -> 90-300 s) falls back to the channel's 30-58 s Short."""
        from . import teaser
        from .content import budget as bud
        signals = json.loads(opp["sources"]) if isinstance(opp["sources"], str) else opp["sources"]
        from .research import moresources
        signals = moresources.for_long(ch.slug, opp, signals, None, data_dir() / "runs" / ch.slug / vid / "opportunity.json")
        try:
            signals = bud.harvest(signals, fetch=news.fetch_article)
        except Exception:
            pass
        gate = bud.long_gate(signals)
        log.info("[%s]   %s", ch.slug, gate["reason"])
        if not gate["ok"]:
            return pipeline.make(teaser.short_channel(ch), {**opp, "sources": signals},
                                 video_id=vid + "-S", force_from=force)
        try:
            return pipeline.make(ch, {**opp, "sources": signals}, video_id=vid, force_from=force)
        except (KeyboardInterrupt, Stop):
            raise
        except (ValueError, KeyError) as e:
            if (pipeline.Run(ch, vid).dir / "script.json").exists():
                raise                                  # not a script failure: normal handling
            log.warning("[%s]   el guion largo no pasó (%s); respaldo final: Short de 30-58 s", ch.slug, str(e)[:200])
            return pipeline.make(teaser.short_channel(ch), {**opp, "sources": signals},
                                 video_id=vid + "-S", force_from=force)

    def try_repair(self, ch, vids: list[str], err: Exception):
        """A video that failed QA: redo only the stages the failed checks point at, once. None = not possible."""
        with db.connect() as con:
            row = con.execute("SELECT video_id, stage FROM stages WHERE video_id IN (%s) AND status='failed'"
                              % ",".join("?" * len(vids)), vids).fetchone()
        if not row or row["stage"] != "qa":
            return None
        vid = row["video_id"]
        try:
            rch = ch
            from . import teaser
            if vid.endswith("-S"):   # the fallback Short has its own format
                rch = teaser.short_channel(ch)
            elif len(vids) == 3:     # teaser pair: the failing part has its own format
                rch = teaser.long_channel(ch) if vid == vids[0] else teaser.teaser_channel(ch)
            plan = pipeline.repair_plan(pipeline.Run(rch, vid).read("qa.json"))
            if plan is None:
                return None
            log.warning("[%s]   QA falló (%s); rehago solo desde %s", ch.slug, str(err)[:200], plan[0])
            return pipeline.repair(rch, vid)
        except (KeyboardInterrupt, Stop):
            raise
        except Exception as e2:
            log.warning("[%s]   la reparación no ha funcionado: %s: %s", ch.slug, type(e2).__name__, e2)
            return None

    def finish_pair(self, ch, pair, st: dict):
        """Export both, upload the long one, put its link in the teaser, then upload the teaser."""
        from . import teaser
        lrun, trun = pair
        for r, what in ((lrun, "vídeo largo 16:9"), (trun, "teaser")):
            try:
                out = export.export_video(ch.slug, r.id, st)
                log.info("[%s]   LISTO (%s) -> %s", ch.slug, what, out["file"])
                self.mail(ch.slug, out)
            except Exception as e:
                log.error("[%s]   %s terminado pero no copiado: %s: %s", ch.slug, what, type(e).__name__, e)
        self.upload(ch, lrun.id, st)
        self.upload_tiktok(ch, lrun.id, st)
        try:
            res = teaser.fill_link(ch, trun.id)
        except Exception as e:
            res = {"ok": False, "reason": f"{type(e).__name__}: {e}"}
        if res.get("ok"):
            log.info("[%s]   enlace del teaser -> %s", ch.slug, res["url"])
            self.upload(ch, trun.id, st)
            self.upload_tiktok(ch, trun.id, st)
        else:
            log.info("[%s]   el teaser espera el enlace del vídeo largo (%s); "
                     "python -m yan teaser-link -c %s %s", ch.slug, res.get("reason"), ch.slug, trun.id)

    def learn_words(self, ch):
        """Between videos: try respellings for words the voice check heard wrong ([lexicon] in settings.toml)."""
        # ~15 s of GPU per test sentence (voice + Whisper): 1 word x 4 respellings x 2 sentences ~ 2 min per video
        c = {"auto_learn": True, "auto_learn_max_words": 1, "auto_learn_candidates": 4, **(settings().get("lexicon") or {})}
        if not c["auto_learn"]:
            return
        try:
            from .production.tts import lexicon_learn as ll
            words = ll.pending(ch.language)[: int(c["auto_learn_max_words"])]
            if not words:
                return
            log.info("[%s]   aprendo pronunciación: %s", ch.slug, ", ".join(words))
            for r in ll.learn(words, ch.voice_cfg(), ch.language, max_candidates=int(c["auto_learn_candidates"])):
                log.info("[%s]     %s -> %s", ch.slug, r["word"], r["winner"] or "sin solución (queda para revisar)")
        except (KeyboardInterrupt, Stop):
            raise
        except Exception as e:                     # never stops production
            log.warning("[%s]   aprendizaje de pronunciación falló: %s: %s", ch.slug, type(e).__name__, e)

    # -- loop
    def turn(self, ch) -> str | None:
        """One video for this channel. None when there is nothing to make; otherwise produce()'s result
        (after waiting, for 'budget' and 'infra')."""
        cap = int(self.cfg()["max_per_day"])
        if cap and made_today(ch.slug) >= cap:
            return None
        try:
            nxt = self.next(ch)
            if not nxt:
                return None
            res = self.produce(ch, *nxt)
        except Stop:
            raise
        except Exception:                 # nothing unexpected may end an unattended run
            log.exception("[%s] error inesperado; la fábrica sigue", ch.slug)
            res = "infra"
        if res == "budget":
            if not self.once:
                sleep(60 * 60)
            return res
        if res == "infra":
            if not self.once:
                self.infra_streak += 1
                wait = min(30, 2 ** self.infra_streak)
                log.info("espero %s min antes de reintentar", wait)
                sleep(wait * 60)
            return res
        self.infra_streak = 0
        return res

    def run(self):
        for e in export.export_pending(self.slugs):
            log.info("exportado un vídeo que ya estaba terminado -> %s", e.get("file") or e.get("error"))
        log.info("fábrica en marcha · canales: %s · salida: %s · para parar: python -m yan stop (o cierra la ventana)",
                 ", ".join(self.slugs), export.export_root())
        if not self.once:
            start_queue_worker()
        while True:
            progressed = False
            for slug in self.slugs:
                check_stop()
                ch = load_channel(slug)          # re-read every pass: edits to channel.toml apply without a restart
                user_env_from_registry()         # ...and so do keys saved with setx (e.g. YAN_YT_API_KEY)
                for _turn in range(channel_weight(ch)):   # [factory] weight = 3 -> 3 videos per pass
                    check_stop()                 # after every video, not only when the channel changes
                    res = self.turn(ch)
                    if res is None:              # nothing to make (no topic or daily cap): next channel
                        break
                    progressed = True
                    if res in ("budget", "infra"):
                        if self.once:
                            return
                        break                    # already waited inside turn(): give the next channel a go
                    if res == "ready":
                        self.made += 1
                        if self.once or (self.limit and self.made >= self.limit):
                            return
            if not progressed:
                if self.once:
                    log.info("no hay ningún tema que producir ahora mismo")
                    return
                idle = self.cfg()["idle_minutes"]
                log.info("sin temas nuevos; vuelvo a mirar en %s min", idle)
                sleep(idle * 60)


def start_queue_worker(period_s: float = 60) -> threading.Thread:
    """Hilo que vacía la cola de subidas (ritmo en yan/publish/pacing.py) aunque la fábrica esté produciendo un vídeo
    largo. Respeta el ritmo y la idempotencia; si no hay nada en cola, no hace nada."""
    def loop():
        from .publish import pacing
        while True:
            try:
                st = settings()
                if pacing.cfg(st)["enabled"]:
                    for r in pacing.drain(st, limit=1):
                        if r.get("status") == "uploaded":
                            log.info("cola de subidas: SUBIDO %s -> https://youtu.be/%s", r["video_id"], r.get("youtube_id"))
                        elif r.get("status") not in ("waiting", "queued"):
                            log.info("cola de subidas: %s", r)
            except Exception as e:
                log.warning("cola de subidas: %s: %s", type(e).__name__, str(e)[:200])
            time.sleep(period_s)
    t = threading.Thread(target=loop, name="yan-cola-subidas", daemon=True)
    t.start()
    return t

def channel_weight(ch) -> int:
    """[factory] weight in channel.toml: videos this channel makes per pass of the factory (default 1).
    With ciencia-es at 3 and two channels at 1, science gets 3 of every 5 turns while it has topics."""
    try:
        return max(1, min(10, int((ch.cfg.get("factory") or {}).get("weight", 1))))
    except (TypeError, ValueError):
        return 1


def run(slugs: list[str] | None = None, once: bool = False, limit: int = 0) -> int:
    st = settings()
    slugs = slugs or st.get("factory", {}).get("channels") or []
    if not slugs:
        raise SystemExit("indica el canal: python -m yan factory -c tech-es   (o [factory] channels en settings.toml)")
    for s in slugs:
        load_channel(s)                           # fail now on a wrong name, not at 3 a.m.
    logs = data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(logs / f"factory-{date.today():%Y%m%d}.log", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(fh)
    f = Factory(slugs, once, limit)
    try:
        with single_instance(), keep_awake(st.get("factory", {}).get("keep_awake", True)):
            if stop_file().exists():
                stop_file().unlink()
            f.run()
    except Stop:
        log.info("parada solicitada: fábrica detenida (%s vídeos en esta sesión)", f.made)
        try:
            stop_file().unlink()
        except OSError:
            pass
    except KeyboardInterrupt:
        log.info("interrumpida con Ctrl+C (%s vídeos en esta sesión); el vídeo a medias se retoma al volver a arrancar", f.made)
    finally:
        logging.getLogger().removeHandler(fh)
        fh.close()
    return f.made
