"""Optional, off-by-default analytics feedback weights for topic selection and hook scoring.

Controlled via [analytics] in settings.toml:
  enabled = false             # must be true to apply any adjustment
  topic_weight = 0.0          # max +-points added to topic score (0 = off)
  hook_weight = 0.0           # max +-points added to hook verdict (0 = off)
  min_samples = 10            # min public videos with metrics in the channel
  min_formula_samples = 5     # min videos for a hook formula or topic_type before adjusting
  min_age_days = 2            # ignore freshly uploaded videos
"""
from __future__ import annotations

import statistics
import time
from typing import Any

from .. import db
from ..config import settings
from ..research.base import jaccard
from .sync import classify_topic_type

DEFAULTS = {
    "enabled": False,
    "topic_weight": 0.0,
    "hook_weight": 0.0,
    "min_samples": 10,
    "min_formula_samples": 5,
    "min_age_days": 2,
    "neighbours": 5,
    "max_sync_calls_per_run": 300,
}


def cfg(st: dict | None = None) -> dict:
    st = st if st is not None else settings()
    return {**DEFAULTS, **(st.get("analytics") or {})}


def _pct_ranks(values: list[float]) -> list[float]:
    n = len(values)
    if n <= 1:
        return [0.5] * n
    order = sorted(values)
    return [sum(1 for x in order if x < v) / (n - 1) for v in values]


def _video_performance_rows(con, channel_slug: str | None, min_age_days: float) -> list[dict]:
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - float(min_age_days) * 86400))
    where = ["m.privacy NOT IN ('private', 'missing')"]
    params: list[Any] = []
    if channel_slug:
        where.append("m.channel = ?")
        params.append(channel_slug)
    where.append("(m.published_at = '' OR m.published_at IS NULL OR m.published_at <= ?)")
    params.append(cutoff)

    q = f"""
        SELECT m.youtube_id, m.channel, m.topic, m.topic_type, m.hook_formula,
               m.hook_ret_15s, m.published_at,
               COALESCE(SUM(mt.views), MAX(s.views)) AS tot_views,
               AVG(mt.avg_view_pct) AS avg_view_pct,
               AVG(mt.avg_view_duration) AS avg_view_duration, m.duration_s
        FROM video_analytics_meta m
        LEFT JOIN metrics mt ON mt.youtube_id = m.youtube_id
        LEFT JOIN (
            SELECT s1.youtube_id, s1.views FROM video_snapshots s1
            JOIN (SELECT youtube_id, MAX(day) AS md FROM video_snapshots GROUP BY youtube_id) t
              ON s1.youtube_id = t.youtube_id AND s1.day = t.md
        ) s ON s.youtube_id = m.youtube_id
        WHERE {' AND '.join(where)}
        GROUP BY m.youtube_id
        HAVING tot_views IS NOT NULL
    """
    rows = [dict(r) for r in con.execute(q, params).fetchall()]
    if not rows:
        return []

    v_ranks = _pct_ranks([float(r["tot_views"] or 0) for r in rows])
    def _ret(r):
        # retention: 15 s hook curve, else % viewed, else average view duration over length (02-12; no CTR here)
        if r.get("hook_ret_15s") is not None:
            return float(r["hook_ret_15s"]) * 100.0
        if r.get("avg_view_pct") is not None:
            return float(r["avg_view_pct"])
        if r.get("avg_view_duration") and r.get("duration_s"):
            return min(100.0, 100.0 * float(r["avg_view_duration"]) / float(r["duration_s"]))
        return None
    ret_vals = [_ret(r) for r in rows]
    valid_ret = [x for x in ret_vals if x is not None]
    r_map: dict[int, float] = {}
    if len(valid_ret) >= 2:
        idxs = [i for i, x in enumerate(ret_vals) if x is not None]
        rr = _pct_ranks([ret_vals[i] for i in idxs])
        for i, val in zip(idxs, rr):
            r_map[i] = val

    for i, r in enumerate(rows):
        vp = v_ranks[i]
        rp = r_map.get(i)
        r["views_pct"] = vp
        r["retention_pct"] = rp
        r["perf"] = (0.5 * vp + 0.5 * rp) if rp is not None else vp
    return rows


def analytics_topic_adjust(
    channel_slug: str,
    topic: str,
    sources: list | None = None,
    st: dict | None = None,
) -> dict:
    """Return optional topic score adjustment in [-topic_weight, +topic_weight]. Off by default."""
    c = cfg(st)
    weight = float(c["topic_weight"])
    if not c["enabled"] or weight <= 0:
        return {"points": 0.0, "active": False, "why": "analytics desactivado"}

    with db.connect() as con:
        rows = _video_performance_rows(con, channel_slug, float(c["min_age_days"]))

    min_n = int(c["min_samples"])
    if len(rows) < min_n:
        return {"points": 0.0, "active": True, "n": len(rows),
                "why": f"muestra insuficiente en Analytics ({len(rows)}/{min_n})"}

    signals_used = []
    notes = []

    # 1. Nearest published topics weighted by composite Analytics perf (views + retention)
    near = sorted(
        ((jaccard(topic, r.get("topic") or ""), r["perf"]) for r in rows if r.get("topic")),
        reverse=True,
    )[:int(c["neighbours"])]
    near = [n for n in near if n[0] > 0.05]
    if near:
        mean_perf = sum(p for _, p in near) / len(near)
        signals_used.append(mean_perf - 0.5)
        notes.append(f"{len(near)} temas parecidos (perf={mean_perf*100:.0f}%)")

    # 2. Topic type (news vs evergreen) when group meets min_formula_samples
    tt = classify_topic_type(topic, sources)
    tt_rows = [r for r in rows if r.get("topic_type") == tt]
    if tt in ("news", "evergreen") and len(tt_rows) >= int(c["min_formula_samples"]):
        med_perf = statistics.median(r["perf"] for r in tt_rows)
        signals_used.append(med_perf - 0.5)
        notes.append(f"tipo {tt} n={len(tt_rows)} (med={med_perf*100:.0f}%)")

    if not signals_used:
        return {"points": 0.0, "active": True, "n": len(rows),
                "why": f"sin histórico comparable en Analytics (n={len(rows)})"}

    delta_norm = sum(signals_used) / len(signals_used)  # in [-0.5, +0.5]
    pts = round(max(-weight, min(weight, delta_norm * 2.0 * weight)), 1)
    return {
        "points": pts,
        "active": True,
        "n": len(rows),
        "why": f"Analytics ({'; '.join(notes)}, n={len(rows)})",
    }


def analytics_hook_adjust(
    formula: str,
    hook_text: str = "",
    *,
    channel_slug: str | None = None,
    st: dict | None = None,
) -> dict:
    """Return optional hook verdict adjustment in [-hook_weight, +hook_weight]. Off by default."""
    c = cfg(st)
    weight = float(c["hook_weight"])
    if not c["enabled"] or weight <= 0 or not formula or formula == "n/a":
        return {"points": 0.0, "active": False, "why": "analytics desactivado"}

    with db.connect() as con:
        rows = _video_performance_rows(con, channel_slug, float(c["min_age_days"]))

    min_n = int(c["min_samples"])
    min_f = int(c["min_formula_samples"])
    if len(rows) < min_n:
        return {"points": 0.0, "active": True, "n": len(rows),
                "why": f"muestra insuficiente en Analytics ({len(rows)}/{min_n})"}

    f_rows = [r for r in rows if (r.get("hook_formula") or "") == formula]
    if len(f_rows) < min_f:
        return {"points": 0.0, "active": True, "n": len(f_rows),
                "why": f"fórmula {formula} sin muestra suficiente ({len(f_rows)}/{min_f})"}

    # Retention-weighted score when retention exists, else views percentile
    scores = []
    for r in f_rows:
        if r.get("retention_pct") is not None:
            scores.append(0.65 * r["retention_pct"] + 0.35 * r["views_pct"])
        else:
            scores.append(r["views_pct"])
    med = statistics.median(scores)
    pts = round(max(-weight, min(weight, (med - 0.5) * 2.0 * weight)), 1)
    return {
        "points": pts,
        "active": True,
        "n": len(f_rows),
        "why": f"fórmula {formula} n={len(f_rows)} (rend={med*100:.0f}%)",
    }
