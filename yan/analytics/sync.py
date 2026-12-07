"""Read-only YouTube Data + Analytics + Reporting sync for YAN.

Pulls per-video time series into SQLite (`metrics`, `retention_curves`, `video_snapshots`,
`video_analytics_meta`) and links every YouTube video to its local YAN metadata
(channel, format, topic, topic_type, hook + score + formula, title, thumbnail, voice, duration).

Quota / safety:
- Strictly read-only on YouTube by default (`init_reporting_job=False` avoids jobs.create).
- Checks video privacy via Data API v3 videos.list (50 IDs/call = 1 unit) and skips private
  or missing videos unless `include_private=True`.
- Skips videos already synced today (`last_synced_day == today`) unless `force=True`.
- Honors `max_api_calls` cap and tracks usage in `api_usage`.
"""
from __future__ import annotations

import io
import json
import logging
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .. import db
from ..config import data_dir, list_channels, load_channel, settings
from . import reporting

log = logging.getLogger("yan.analytics.sync")

ANALYTICS_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
    "subscribersGained,likes,comments,shares"
)
RETENTION_METRICS = "audienceWatchRatio,relativeRetentionPerformance"

_ISO_DUR_RE = re.compile(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$", re.I)
_NEWS_RE = re.compile(
    r"\b(hoy|ayer|mañana|esta semana|este mes|confirma|anuncia|llega|estrena|presenta|"
    r"filtra|filtración|precio|precios|desvela|última hora|2026|2027|"
    r"enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b",
    re.I,
)
_EVERGREEN_RE = re.compile(
    r"\b(por qué|cómo funciona|qué pasaría si|historia de|origen de|guía|explicado|"
    r"misterio de|hace \d+ años|siglo\s+[ivxlcdm\d]+|antigu[oa]s?|en la antigüedad|"
    r"imperio|dinosaurios?|universo|agujero negro)\b",
    re.I,
)


class AnalyticsAccessError(RuntimeError):
    def __init__(self, message: str, *, missing_apis: list[str] | None = None,
                 missing_scopes: list[str] | None = None):
        super().__init__(message)
        self.missing_apis = missing_apis or []
        self.missing_scopes = missing_scopes or []


def parse_iso_duration(iso: str | None) -> float | None:
    if not iso:
        return None
    m = _ISO_DUR_RE.match(iso.strip())
    if not m:
        return None
    h = float(m.group(1) or 0)
    mins = float(m.group(2) or 0)
    secs = float(m.group(3) or 0)
    return round(h * 3600 + mins * 60 + secs, 2)


def classify_format(kind: str | None, duration_s: float | None, video_id: str | None = None) -> str:
    k = (kind or "").strip().lower()
    if k == "short":
        return "short"
    if duration_s is not None and duration_s <= 180 and not str(video_id or "").endswith("-L") and k != "long":
        return "short"
    if duration_s is not None:
        if duration_s < 420:
            return "medium"
        return "long"
    if k == "long" or str(video_id or "").endswith("-L"):
        return "long"
    if str(video_id or "").endswith(("-S", "-T")):
        return "short"
    return "unknown"


def classify_topic_type(topic: str | None, sources: list | None = None) -> str:
    t = (topic or "").strip()
    cols = {s.get("collector", "") for s in (sources or []) if isinstance(s, dict)}
    news_cols = {"news", "google_trends", "hackernews", "last30days"}
    ever_cols = {"wikipedia", "evergreen"}
    if cols & ever_cols and not (cols & news_cols):
        return "evergreen"
    has_news_text = bool(_NEWS_RE.search(t))
    has_ever_text = bool(_EVERGREEN_RE.search(t))
    if has_ever_text and not has_news_text:
        return "evergreen"
    if (cols & news_cols) or has_news_text:
        return "news"
    if t:
        return "evergreen"
    return "unknown"


def _read_json(path: Path) -> dict:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    return {}


def _extract_local_meta(con, channel_slug: str | None, video_id: str | None) -> dict:
    meta: dict[str, Any] = {
        "topic": "",
        "topic_type": "unknown",
        "hook": "",
        "hook_score": None,
        "hook_formula": "",
        "title": "",
        "title_score": None,
        "thumbnail_path": "",
        "has_custom_thumbnail": 0,
        "voice": "",
        "duration_s": None,
        "format": "unknown",
    }
    if not video_id:
        return meta
    vrow = con.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()
    run_dir = Path(vrow["run_dir"]) if (vrow and vrow["run_dir"]) else None
    if (run_dir is None or not run_dir.exists()) and channel_slug:
        cand = data_dir() / "runs" / channel_slug / video_id
        if cand.exists():
            run_dir = cand

    opp = {}
    if vrow and vrow["opportunity_id"] is not None:
        orow = con.execute("SELECT topic, sources FROM opportunities WHERE id=?",
                           (vrow["opportunity_id"],)).fetchone()
        if orow:
            opp = {"topic": orow["topic"], "sources": json.loads(orow["sources"] or "[]")}
    if not opp and run_dir:
        opp = _read_json(run_dir / "opportunity.json")
        if isinstance(opp.get("sources"), str):
            try:
                opp["sources"] = json.loads(opp["sources"])
            except ValueError:
                opp["sources"] = []

    script = _read_json(run_dir / "script.json") if run_dir else {}
    seo = _read_json(run_dir / "seo.json") if run_dir else {}
    qa = _read_json(run_dir / "qa.json") if run_dir else {}
    tts = _read_json(run_dir / "tts.json") if run_dir else {}

    topic = opp.get("topic") or ""
    sources = opp.get("sources") if isinstance(opp.get("sources"), list) else []
    meta["topic"] = topic
    meta["topic_type"] = classify_topic_type(topic, sources)

    hook = script.get("hook") or ""
    meta["hook"] = hook
    hscores = script.get("hook_scores") or []
    matched_hs = next((h for h in hscores if isinstance(h, dict) and h.get("hook") == hook), None)
    if matched_hs is None and hscores and isinstance(hscores[0], dict):
        matched_hs = hscores[0]
    if matched_hs:
        meta["hook_score"] = matched_hs.get("verdict")
        meta["hook_formula"] = matched_hs.get("formula") or ""

    title = seo.get("title") or script.get("title") or (vrow["title"] if vrow else "") or ""
    meta["title"] = title
    tscores = seo.get("title_scores") or script.get("title_scores") or []
    if tscores and isinstance(tscores[0], dict):
        meta["title_score"] = tscores[0].get("score")

    thumb = seo.get("thumbnail") or ""
    cover = seo.get("cover") or ""
    meta["thumbnail_path"] = thumb or cover
    meta["has_custom_thumbnail"] = 1 if (thumb and (Path(thumb).exists() or seo.get("kind") == "long")) else 0

    eng = tts.get("engine") or ""
    if eng:
        meta["voice"] = f"{eng}:owner" if tts.get("owner_voice") and eng != "owner_voice" else eng

    dur = qa.get("duration") or script.get("estimated_seconds")
    meta["duration_s"] = round(float(dur), 2) if dur is not None else None
    meta["format"] = classify_format(seo.get("kind"), meta["duration_s"], video_id)
    return meta


def compute_hook_retention(curve: list[tuple[float, float]], duration_s: float | None) -> dict[str, float | None]:
    """Interpolate audienceWatchRatio at 15s and 30s and compute hook drop-off."""
    out: dict[str, float | None] = {
        "hook_ret_15s": None,
        "hook_ret_30s": None,
        "hook_drop_15s": None,
        "hook_drop_30s": None,
    }
    if not curve or not duration_s or duration_s <= 0:
        return out
    pts = sorted((float(e), float(w)) for e, w in curve if e is not None and w is not None)
    if not pts:
        return out
    if pts[0][0] > 0.0:
        pts.insert(0, (0.0, 1.0))

    def _interp(target_ratio: float) -> float:
        if target_ratio <= pts[0][0]:
            return pts[0][1]
        if target_ratio >= pts[-1][0]:
            return pts[-1][1]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if x0 <= target_ratio <= x1:
                if x1 == x0:
                    return y1
                alpha = (target_ratio - x0) / (x1 - x0)
                return y0 + alpha * (y1 - y0)
        return pts[-1][1]

    for sec, rk, dk in ((15.0, "hook_ret_15s", "hook_drop_15s"), (30.0, "hook_ret_30s", "hook_drop_30s")):
        if duration_s >= sec:
            r = max(0.0, min(2.0, _interp(sec / duration_s)))
            out[rk] = round(r, 4)
            out[dk] = round(max(0.0, 1.0 - min(1.0, r)), 4)
    return out


def _err_info(exc: Exception) -> tuple[int | None, str]:
    status = getattr(getattr(exc, "resp", None), "status", None)
    raw = getattr(exc, "content", b"")
    if isinstance(raw, bytes):
        msg = raw.decode("utf-8", errors="replace")
    else:
        msg = str(raw or exc)
    if not msg:
        msg = str(exc)
    return status, msg[:600]


def _classify_api_error(api_name: str, exc: Exception) -> str:
    status, msg = _err_info(exc)
    low = msg.lower()
    if status == 403 and ("not been used in project" in low or "is disabled" in low or "accessnotconfigured" in low):
        m = re.search(r"https://console\.developers\.google\.com/\S+", msg)
        url = f" Habilítala en: {m.group(0)}" if m else ""
        return f"{api_name} desactivada en el proyecto de GCP.{url}"
    if status in (401, 403) and ("insufficient" in low or "scope" in low or "unauthorized" in low):
        return f"{api_name}: faltan permisos/scopes en el token OAuth (reautoriza con python -m yan youtube-login)."
    return f"{api_name} HTTP {status or '?'}: {msg[:240]}"


def diagnose_access(channel=None, *, yt_svc=None, yta_svc=None, ytr_svc=None) -> dict:
    """Harmless read-only check of OAuth scopes and API enablement."""
    if channel is None:
        slug = next((s for s in list_channels() if load_channel(s).get("publish", "enabled")), list_channels()[0])
        channel = load_channel(slug)
    from googleapiclient.discovery import build
    from ..publish.youtube import credentials

    creds = credentials(channel)
    scopes = list(getattr(creds, "scopes", None) or [])
    res: dict[str, Any] = {
        "channel_slug": channel.slug,
        "secrets_dir": str(channel.secrets_dir),
        "credentials_valid": bool(getattr(creds, "valid", False)),
        "scopes": scopes,
        "has_youtube_readonly": "https://www.googleapis.com/auth/youtube.readonly" in scopes,
        "has_analytics_readonly": "https://www.googleapis.com/auth/yt-analytics.readonly" in scopes,
        "youtube_channel_id": None,
        "youtube_channel_title": None,
        "data_api_ok": False,
        "data_error": None,
        "analytics_api_ok": False,
        "analytics_error": None,
        "reporting_api_ok": False,
        "reporting_error": None,
        "action_required": [],
    }
    try:
        yt = yt_svc or build("youtube", "v3", credentials=creds, cache_discovery=False)
        me = yt.channels().list(part="id,snippet,statistics", mine=True).execute()
        items = me.get("items") or []
        res["data_api_ok"] = True
        if items:
            res["youtube_channel_id"] = items[0].get("id")
            res["youtube_channel_title"] = (items[0].get("snippet") or {}).get("title")
    except Exception as e:
        res["data_error"] = _classify_api_error("YouTube Data API v3", e)

    end = date.today()
    start = end - timedelta(days=1)
    try:
        yta = yta_svc or build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
        yta.reports().query(
            ids="channel==MINE",
            startDate=start.isoformat(),
            endDate=end.isoformat(),
            metrics="views",
        ).execute()
        res["analytics_api_ok"] = True
    except Exception as e:
        res["analytics_error"] = _classify_api_error("YouTube Analytics API", e)
        res["action_required"].append(res["analytics_error"])

    try:
        ytr = ytr_svc or build("youtubereporting", "v1", credentials=creds, cache_discovery=False)
        ytr.jobs().list().execute()
        res["reporting_api_ok"] = True
    except Exception as e:
        res["reporting_error"] = _classify_api_error("YouTube Reporting API", e)
        res["action_required"].append(res["reporting_error"])

    if not (res["has_youtube_readonly"] and res["has_analytics_readonly"]):
        res["action_required"].append(
            "Falta scope en token.json; ejecuta: python -m yan youtube-login"
        )
    return res


def _gather_candidates(con, channels: list[str] | None) -> list[dict]:
    """Collect uploaded videos from both `publications` and `yt_videos`, deduped by youtube_id."""
    by_yt: dict[str, dict] = {}
    q = "SELECT video_id, channel, youtube_id, privacy, uploaded_at FROM publications WHERE status='uploaded' AND youtube_id IS NOT NULL"
    params: list[Any] = []
    if channels:
        q += " AND channel IN (" + ",".join("?" * len(channels)) + ")"
        params.extend(channels)
    for r in con.execute(q, params):
        by_yt[r["youtube_id"]] = {
            "youtube_id": r["youtube_id"],
            "video_id": r["video_id"],
            "channel": r["channel"],
            "db_privacy": r["privacy"],
            "source": "publications",
        }

    # Also include public uploads synced by feedback.py (manual uploads on the same channel)
    if "yt_videos" in {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
        q2 = "SELECT youtube_id, video_id, channel, title, published_at, views, likes, comments FROM yt_videos"
        p2: list[Any] = []
        if channels:
            q2 += " WHERE channel IN (" + ",".join("?" * len(channels)) + ")"
            p2.extend(channels)
        for r in con.execute(q2, p2):
            yid = r["youtube_id"]
            if yid not in by_yt:
                by_yt[yid] = {
                    "youtube_id": yid,
                    "video_id": r["video_id"],
                    "channel": r["channel"],
                    "db_privacy": "public",
                    "yt_title": r["title"],
                    "yt_published_at": r["published_at"],
                    "source": "yt_videos",
                }
            elif not by_yt[yid].get("video_id") and r["video_id"]:
                by_yt[yid]["video_id"] = r["video_id"]
    return list(by_yt.values())


def _download_reporting(ytr, channel_slug: str, init_job: bool = False) -> dict:
    from googleapiclient.http import MediaIoBaseDownload

    jobs = ytr.jobs().list().execute().get("jobs", [])
    job = next((j for j in jobs if j.get("reportTypeId") == reporting.REPORT_TYPE), None)
    if not job:
        if not init_job:
            return {
                "ok": True,
                "job_exists": False,
                "imported_rows": 0,
                "note": "No hay trabajo channel_reach_basic_a1 todavía (usa --init-reporting-job para crearlo; "
                        "tarda ~24-48 h en generar el primer CSV de impresiones y CTR).",
            }
        job = ytr.jobs().create(
            body={"reportTypeId": reporting.REPORT_TYPE, "name": f"yan-{channel_slug}-reach"}
        ).execute()
        return {
            "ok": True,
            "job_exists": True,
            "created": True,
            "job": job.get("id"),
            "imported_rows": 0,
            "note": "Trabajo creado; YouTube generará los CSV diarios de impresiones/CTR en ~24-48 h.",
        }

    with db.connect() as con:
        con.execute("CREATE TABLE IF NOT EXISTS reporting_imports(report_id TEXT PRIMARY KEY, channel TEXT, at REAL)")
        done = {r["report_id"] for r in con.execute(
            "SELECT report_id FROM reporting_imports WHERE channel=?", (channel_slug,)
        )}
    reports = ytr.jobs().reports().list(jobId=job["id"]).execute().get("reports", [])
    imported = 0
    for rep in reports:
        if rep["id"] in done:
            continue
        buf = io.BytesIO()
        req = ytr.media().download(resourceName="")
        req.uri = rep["downloadUrl"]
        dl = MediaIoBaseDownload(buf, req, chunksize=1 << 20)
        fin = False
        while not fin:
            _, fin = dl.next_chunk()
        rows = reporting.parse_csv(buf.getvalue().decode("utf-8"))
        imported += reporting.store(channel_slug, rows)
        with db.connect() as con:
            con.execute("INSERT OR IGNORE INTO reporting_imports VALUES(?,?,?)", (rep["id"], channel_slug, db.now()))
    return {"ok": True, "job_exists": True, "reports": len(reports), "imported_rows": imported}


def sync(
    channels: list[str] | None = None,
    *,
    days: int = 28,
    force: bool = False,
    include_private: bool = False,
    init_reporting_job: bool = False,
    max_api_calls: int | None = None,
    st: dict | None = None,
    yt_svc=None,
    yta_svc=None,
    ytr_svc=None,
) -> dict:
    """Read-only sync of YouTube Data v3, Analytics v2 (metrics + retention curve) and Reporting v1."""
    st = st if st is not None else settings()
    an_cfg = st.get("analytics") or {}
    if max_api_calls is None:
        max_api_calls = int(an_cfg.get("max_sync_calls_per_run", 300))

    today = date.today()
    today_iso = today.isoformat()
    start_iso = (today - timedelta(days=days)).isoformat()

    from ..publish.youtube import has_token     # 07-12-2026: topics may have their own channel; use one with a login
    ref_slug = (channels[0] if channels else None) or next(
        (s for s in list_channels() if load_channel(s).get("publish", "enabled") and has_token(load_channel(s))),
        list_channels()[0]
    )
    ref_ch = load_channel(ref_slug)

    if yt_svc is None or yta_svc is None or ytr_svc is None:
        from googleapiclient.discovery import build
        from ..publish.youtube import credentials
        creds = credentials(ref_ch)
        yt_svc = yt_svc or build("youtube", "v3", credentials=creds, cache_discovery=False)
        yta_svc = yta_svc or build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
        ytr_svc = ytr_svc or build("youtubereporting", "v1", credentials=creds, cache_discovery=False)

    with db.connect() as con:
        candidates = _gather_candidates(con, channels)

    if not candidates:
        return {
            "synced_day": today_iso,
            "candidates": 0,
            "data_api": {"ok": True, "checked": 0},
            "analytics_api": {"ok": True, "synced_videos": 0, "retention_curves": 0},
            "reporting_api": {"ok": True, "imported_rows": 0},
            "warnings": ["No hay vídeos subidos para sincronizar."],
            "action_required": [],
        }

    # 1. Data API v3 batch lookup (1 unit per 50 videos). Skip if the shared 10 000-unit pool is gone
    # (Analytics v2 / Reporting v1 use other quotas and still run below).
    yt_info: dict[str, dict] = {}
    data_calls = 0
    data_error = None
    with db.connect() as con:
        data_ok = db.can_spend_data(con, 1)
    if not data_ok:
        data_error = "skipped: cuota diaria youtube_data agotada"
    else:
        for i in range(0, len(candidates), 50):
            with db.connect() as con:
                if not db.can_spend_data(con, 1):
                    if data_error is None:
                        data_error = "skipped: cuota diaria youtube_data agotada"
                    break
            batch = [c["youtube_id"] for c in candidates[i:i + 50]]
            try:
                resp = yt_svc.videos().list(part="status,snippet,contentDetails,statistics", id=",".join(batch)).execute()
                data_calls += 1
                for it in resp.get("items", []):
                    yt_info[it["id"]] = it
            except Exception as e:
                data_error = _classify_api_error("YouTube Data API v3", e)
                from ..publish import pacing
                if pacing.is_quota_error(e):
                    with db.connect() as con:
                        db.mark_data_quota_blocked(con)
                break

    # Populate/update metadata + daily Data API snapshot
    updated_meta = 0
    public_cands: list[dict] = []
    privacy_counts: dict[str, int] = {}
    with db.connect() as con:
        if data_calls:
            db.add_usage(con, "youtube_data", data_calls)
        already = {
            r["youtube_id"]: r["last_synced_day"]
            for r in con.execute("SELECT youtube_id, last_synced_day FROM video_analytics_meta")
        }
        for c in candidates:
            yid = c["youtube_id"]
            info = yt_info.get(yid)
            if info:
                privacy = (info.get("status") or {}).get("privacyStatus") or "unknown"
                snip = info.get("snippet") or {}
                stats = info.get("statistics") or {}
                cdet = info.get("contentDetails") or {}
                pub_at = (snip.get("publishedAt") or "")[:10]
                yt_dur = parse_iso_duration(cdet.get("duration"))
                yt_title = snip.get("title") or ""
                views = int(stats.get("viewCount") or 0)
                likes = int(stats.get("likeCount") or 0)
                comments = int(stats.get("commentCount") or 0)
            else:
                privacy = "missing" if data_error is None else (c.get("db_privacy") or "unknown")
                pub_at = (c.get("yt_published_at") or "")[:10]
                yt_dur = None
                yt_title = c.get("yt_title") or ""
                views = likes = comments = None

            privacy_counts[privacy] = privacy_counts.get(privacy, 0) + 1
            local = _extract_local_meta(con, c.get("channel"), c.get("video_id"))
            title = local["title"] or yt_title
            dur_s = local["duration_s"] or yt_dur
            fmt = local["format"]
            if fmt == "unknown" and dur_s is not None:
                fmt = classify_format(None, dur_s, c.get("video_id"))

            con.execute(
                """INSERT INTO video_analytics_meta(
                     youtube_id, video_id, channel, format, topic, topic_type, hook, hook_score,
                     hook_formula, title, title_score, thumbnail_path, has_custom_thumbnail,
                     voice, duration_s, privacy, published_at, updated_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(youtube_id) DO UPDATE SET
                     video_id=COALESCE(excluded.video_id, video_analytics_meta.video_id),
                     channel=COALESCE(excluded.channel, video_analytics_meta.channel),
                     format=CASE WHEN excluded.format<>'unknown' THEN excluded.format ELSE video_analytics_meta.format END,
                     topic=CASE WHEN excluded.topic<>'' THEN excluded.topic ELSE video_analytics_meta.topic END,
                     topic_type=CASE WHEN excluded.topic_type<>'unknown' THEN excluded.topic_type ELSE video_analytics_meta.topic_type END,
                     hook=CASE WHEN excluded.hook<>'' THEN excluded.hook ELSE video_analytics_meta.hook END,
                     hook_score=COALESCE(excluded.hook_score, video_analytics_meta.hook_score),
                     hook_formula=CASE WHEN excluded.hook_formula<>'' THEN excluded.hook_formula ELSE video_analytics_meta.hook_formula END,
                     title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE video_analytics_meta.title END,
                     title_score=COALESCE(excluded.title_score, video_analytics_meta.title_score),
                     thumbnail_path=CASE WHEN excluded.thumbnail_path<>'' THEN excluded.thumbnail_path ELSE video_analytics_meta.thumbnail_path END,
                     has_custom_thumbnail=MAX(video_analytics_meta.has_custom_thumbnail, excluded.has_custom_thumbnail),
                     voice=CASE WHEN excluded.voice<>'' THEN excluded.voice ELSE video_analytics_meta.voice END,
                     duration_s=COALESCE(excluded.duration_s, video_analytics_meta.duration_s),
                     privacy=excluded.privacy,
                     published_at=CASE WHEN excluded.published_at<>'' THEN excluded.published_at ELSE video_analytics_meta.published_at END,
                     updated_at=excluded.updated_at""",
                (
                    yid, c.get("video_id"), c.get("channel"), fmt, local["topic"], local["topic_type"],
                    local["hook"], local["hook_score"], local["hook_formula"], title, local["title_score"],
                    local["thumbnail_path"], local["has_custom_thumbnail"], local["voice"], dur_s,
                    privacy, pub_at, db.now(),
                ),
            )
            if views is not None:
                con.execute(
                    """INSERT INTO video_snapshots(youtube_id, day, views, likes, comments, privacy, fetched_at)
                       VALUES(?,?,?,?,?,?,?)
                       ON CONFLICT(youtube_id, day) DO UPDATE SET
                         views=excluded.views, likes=excluded.likes, comments=excluded.comments,
                         privacy=excluded.privacy, fetched_at=excluded.fetched_at""",
                    (yid, today_iso, views, likes, comments, privacy, db.now()),
                )
            updated_meta += 1
            if (include_private or privacy not in ("private", "missing")) and (force or already.get(yid) != today_iso):
                public_cands.append({**c, "duration_s": dur_s, "published_at": pub_at, "privacy": privacy})

    # 2. YouTube Analytics API v2 (daily time series + retention curve)
    analytics_calls = 0
    synced_videos = 0
    metric_rows_saved = 0
    retention_curves_saved = 0
    analytics_error = None
    quota_stopped = False

    with db.connect() as con:
        for c in public_cands:
            if analytics_calls >= max_api_calls:
                quota_stopped = True
                break
            yid = c["youtube_id"]
            ch_slug = c.get("channel") or ref_slug
            v_start = start_iso
            if c.get("published_at") and c["published_at"] < v_start:
                # keep bounded to `days` window for daily rows, or use max(start_iso, published_at)
                pass
            try:
                r = yta_svc.reports().query(
                    ids="channel==MINE",
                    startDate=v_start,
                    endDate=today_iso,
                    metrics=ANALYTICS_METRICS,
                    dimensions="day",
                    filters=f"video=={yid}",
                ).execute()
                analytics_calls += 1
            except Exception as e:
                analytics_error = _classify_api_error("YouTube Analytics API", e)
                break

            cols = [h["name"] for h in r.get("columnHeaders", [])]
            tot_views = tot_likes = tot_comments = tot_subs = 0
            tot_watch = 0.0
            avgs_dur, avgs_pct = [], []
            for row in r.get("rows", []):
                d = dict(zip(cols, row))
                con.execute(
                    """INSERT INTO metrics(channel, youtube_id, day, views, avg_view_duration,
                         avg_view_pct, watch_minutes, subs_gained, likes, comments, shares)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(youtube_id, day) DO UPDATE SET
                         channel=COALESCE(excluded.channel, metrics.channel),
                         views=excluded.views, avg_view_duration=excluded.avg_view_duration,
                         avg_view_pct=excluded.avg_view_pct, watch_minutes=excluded.watch_minutes,
                         subs_gained=excluded.subs_gained, likes=excluded.likes,
                         comments=excluded.comments, shares=excluded.shares""",
                    (
                        ch_slug, yid, d["day"], int(d.get("views") or 0),
                        float(d.get("averageViewDuration") or 0), float(d.get("averageViewPercentage") or 0),
                        float(d.get("estimatedMinutesWatched") or 0), int(d.get("subscribersGained") or 0),
                        int(d.get("likes") or 0), int(d.get("comments") or 0), int(d.get("shares") or 0),
                    ),
                )
                metric_rows_saved += 1
                v_day = int(d.get("views") or 0)
                tot_views += v_day
                tot_likes += int(d.get("likes") or 0)
                tot_comments += int(d.get("comments") or 0)
                tot_subs += int(d.get("subscribersGained") or 0)
                tot_watch += float(d.get("estimatedMinutesWatched") or 0)
                if d.get("averageViewDuration") is not None:
                    avgs_dur.append((v_day or 1, float(d["averageViewDuration"])))
                if d.get("averageViewPercentage") is not None:
                    avgs_pct.append((v_day or 1, float(d["averageViewPercentage"])))

            # Retention curve (elapsedVideoTimeRatio)
            ret_metrics = {"hook_ret_15s": None, "hook_ret_30s": None, "hook_drop_15s": None, "hook_drop_30s": None}
            if analytics_calls < max_api_calls:
                ret_start = c.get("published_at") or v_start
                if ret_start > today_iso:
                    ret_start = v_start
                try:
                    rr = yta_svc.reports().query(
                        ids="channel==MINE",
                        startDate=ret_start,
                        endDate=today_iso,
                        metrics=RETENTION_METRICS,
                        dimensions="elapsedVideoTimeRatio",
                        filters=f"video=={yid}",
                    ).execute()
                    analytics_calls += 1
                    rcols = [h["name"] for h in rr.get("columnHeaders", [])]
                    curve_pts = []
                    for rrow in rr.get("rows", []):
                        rd = dict(zip(rcols, rrow))
                        er = float(rd["elapsedVideoTimeRatio"])
                        wr = float(rd["audienceWatchRatio"])
                        rp = float(rd["relativeRetentionPerformance"]) if rd.get("relativeRetentionPerformance") is not None else None
                        con.execute(
                            """INSERT INTO retention_curves(youtube_id, day, elapsed_ratio, watch_ratio, relative_performance)
                               VALUES(?,?,?,?,?)
                               ON CONFLICT(youtube_id, day, elapsed_ratio) DO UPDATE SET
                                 watch_ratio=excluded.watch_ratio, relative_performance=excluded.relative_performance""",
                            (yid, today_iso, er, wr, rp),
                        )
                        curve_pts.append((er, wr))
                    if curve_pts:
                        retention_curves_saved += 1
                        ret_metrics = compute_hook_retention(curve_pts, c.get("duration_s"))
                except Exception as e:
                    # Retention can be unavailable for low-view videos or if Analytics API is disabled
                    status, msg = _err_info(e)
                    if status == 403 and ("disabled" in msg.lower() or "not been used" in msg.lower()):
                        analytics_error = _classify_api_error("YouTube Analytics API", e)
                        break

            w_dur = (sum(w * val for w, val in avgs_dur) / sum(w for w, _ in avgs_dur)) if avgs_dur else None
            w_pct = (sum(w * val for w, val in avgs_pct) / sum(w for w, _ in avgs_pct)) if avgs_pct else None
            con.execute(
                """UPDATE video_analytics_meta SET
                     hook_ret_15s=COALESCE(?, hook_ret_15s),
                     hook_ret_30s=COALESCE(?, hook_ret_30s),
                     hook_drop_15s=COALESCE(?, hook_drop_15s),
                     hook_drop_30s=COALESCE(?, hook_drop_30s),
                     last_synced_day=?, updated_at=?
                   WHERE youtube_id=?""",
                (
                    ret_metrics["hook_ret_15s"], ret_metrics["hook_ret_30s"],
                    ret_metrics["hook_drop_15s"], ret_metrics["hook_drop_30s"],
                    today_iso, db.now(), yid,
                ),
            )
            con.execute(
                """INSERT INTO video_snapshots(
                     youtube_id, day, views, likes, comments, watch_minutes, avg_view_duration,
                     avg_view_pct, subs_gained, hook_ret_15s, hook_ret_30s, privacy, fetched_at
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(youtube_id, day) DO UPDATE SET
                     views=COALESCE(video_snapshots.views, excluded.views),
                     likes=COALESCE(video_snapshots.likes, excluded.likes),
                     comments=COALESCE(video_snapshots.comments, excluded.comments),
                     watch_minutes=excluded.watch_minutes,
                     avg_view_duration=excluded.avg_view_duration,
                     avg_view_pct=excluded.avg_view_pct,
                     subs_gained=excluded.subs_gained,
                     hook_ret_15s=COALESCE(excluded.hook_ret_15s, video_snapshots.hook_ret_15s),
                     hook_ret_30s=COALESCE(excluded.hook_ret_30s, video_snapshots.hook_ret_30s),
                     fetched_at=excluded.fetched_at""",
                (
                    yid, today_iso, tot_views, tot_likes, tot_comments,
                    round(tot_watch, 3), round(w_dur, 2) if w_dur is not None else None,
                    round(w_pct, 2) if w_pct is not None else None, tot_subs,
                    ret_metrics["hook_ret_15s"], ret_metrics["hook_ret_30s"], c["privacy"], db.now(),
                ),
            )
            synced_videos += 1

        if analytics_calls:
            db.add_usage(con, "youtube_analytics", analytics_calls)

    # 3. YouTube Reporting API v1 (bulk daily CSV for impressions + impressionsClickThroughRate)
    rep_res: dict[str, Any]
    try:
        rep_res = _download_reporting(ytr_svc, ref_slug, init_job=init_reporting_job)
        with db.connect() as con:
            db.add_usage(con, "youtube_reporting", 1)
            # Propagate impressions/ctr sums into latest video_snapshots
            for r in con.execute(
                "SELECT youtube_id, SUM(impressions) imp, AVG(ctr) ctr FROM metrics WHERE impressions IS NOT NULL GROUP BY youtube_id"
            ).fetchall():
                con.execute(
                    "UPDATE video_snapshots SET impressions=?, ctr=? WHERE youtube_id=? AND day=?",
                    (r["imp"], r["ctr"], r["youtube_id"], today_iso),
                )
    except Exception as e:
        rep_res = {"ok": False, "imported_rows": 0, "error": _classify_api_error("YouTube Reporting API", e)}

    warnings = []
    actions = []
    if data_error:
        warnings.append(data_error)
    if analytics_error:
        warnings.append(analytics_error)
        actions.append(analytics_error)
    if not rep_res.get("ok") and rep_res.get("error"):
        warnings.append(rep_res["error"])
        actions.append(rep_res["error"])
    elif rep_res.get("note"):
        warnings.append(rep_res["note"])
    if quota_stopped:
        warnings.append(f"Límite de llamadas por ejecución alcanzado ({max_api_calls}); ejecuta de nuevo mañana o con --force.")

    return {
        "synced_day": today_iso,
        "channels": channels or "all",
        "candidates": len(candidates),
        "privacy_counts": privacy_counts,
        "updated_meta": updated_meta,
        "data_api": {"ok": data_error is None, "calls": data_calls, "error": data_error},
        "analytics_api": {
            "ok": analytics_error is None,
            "calls": analytics_calls,
            "queued_public_videos": len(public_cands),
            "synced_videos": synced_videos,
            "metric_rows_saved": metric_rows_saved,
            "retention_curves_saved": retention_curves_saved,
            "error": analytics_error,
        },
        "reporting_api": {
            **rep_res,
            "impressions_note": "impressions e impressionsClickThroughRate no existen en reports.query; solo en Reporting API (channel_reach_basic_a1).",
        },
        "warnings": warnings,
        "action_required": actions,
    }
