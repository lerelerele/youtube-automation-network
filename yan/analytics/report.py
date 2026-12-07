"""Analytics report (`yan analytics report`): md and csv by channel, format, topic type and hook.

Never draws conclusions from small samples: every group with n < min_samples is flagged
as insufficient, and comparative takeaways only compare groups with n >= min_samples.
"""
from __future__ import annotations

import csv
import io
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import db
from ..config import data_dir, settings


def _hook_band(score: float | None) -> str:
    if score is None:
        return "sin_nota"
    if score < 45:
        return "<45"
    if score < 55:
        return "45-54"
    if score < 70:
        return "55-69"
    return ">=70"


def _med(vals: list[float | None]) -> float | None:
    clean = [float(v) for v in vals if v is not None]
    return round(statistics.median(clean), 2) if clean else None


# Shorts that loop can report audienceWatchRatio > 1 and averageViewPercentage > 100.
# Those are real replay signals, but they inflate "best retention" lists and group medians.
REWATCH_PCT = 150.0
REWATCH_HOOK = 1.2


def _is_rewatch(row: dict) -> bool:
    r15 = row.get("hook_ret_15s")
    pct = row.get("avg_view_pct")
    return (r15 is not None and r15 > REWATCH_HOOK) or (pct is not None and pct > REWATCH_PCT)


def experiment_attrs(channel: str, video_id: str) -> dict:
    """06-12-2026: what each video tried, read from its own run files (local, no API): thumbnail style and
    extras, opening scene, hook form. Videos made before these changes say «anterior» / «sin dato»."""
    import json
    out = {"thumb_style": "sin dato", "thumb_extras": "sin dato", "first_scene": "sin dato",
           "hook_form": "sin dato", "thumb_layout": "sin dato"}
    if not channel or not video_id:
        return out
    run = data_dir() / "runs" / channel / video_id
    def _read(name):
        try:
            return json.loads((run / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
    sc, vis, man = _read("script.json"), _read("visuals.json"), _read("manifest.json")
    if sc.get("hook"):
        out["hook_form"] = "pregunta" if sc["hook"].strip().endswith("?") else "afirmación"
    if vis:
        new = "thumbnail_source" in vis
        out["thumb_style"] = "nueva (06-12)" if new else "anterior"
        out["first_scene"] = ("miniatura" if vis.get("first_scene_from_thumbnail") else "otro") if new else "anterior"
    if "thumbnail_sub" in sc or "thumbnail_tag" in sc:
        sub, tag = bool(sc.get("thumbnail_sub")), bool(sc.get("thumbnail_tag"))
        out["thumb_extras"] = {(True, True): "píldora+etiqueta", (True, False): "píldora",
                               (False, True): "etiqueta", (False, False): "ninguno"}[(sub, tag)]
    elif sc:
        out["thumb_extras"] = "anterior"
    lay = ((man.get("variant") or {}).get("thumb_layout"))
    if lay:
        out["thumb_layout"] = lay
    return out


def _load_video_rows(channels: list[str] | None = None) -> list[dict]:
    with db.connect() as con:
        metas = {
            r["youtube_id"]: dict(r)
            for r in con.execute("SELECT * FROM video_analytics_meta").fetchall()
        }
        # Fallback: also include publications/yt_videos not yet in video_analytics_meta
        for r in con.execute(
            "SELECT video_id, channel, youtube_id, privacy FROM publications "
            "WHERE status='uploaded' AND youtube_id IS NOT NULL"
        ).fetchall():
            if r["youtube_id"] not in metas:
                metas[r["youtube_id"]] = {
                    "youtube_id": r["youtube_id"],
                    "video_id": r["video_id"],
                    "channel": r["channel"],
                    "format": "unknown",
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
                    "privacy": r["privacy"] or "unknown",
                    "published_at": "",
                    "hook_ret_15s": None,
                    "hook_ret_30s": None,
                    "hook_drop_15s": None,
                    "hook_drop_30s": None,
                }
        if "yt_videos" in {x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            for r in con.execute("SELECT * FROM yt_videos").fetchall():
                yid = r["youtube_id"]
                if yid not in metas:
                    metas[yid] = {
                        "youtube_id": yid,
                        "video_id": r["video_id"],
                        "channel": r["channel"],
                        "format": "unknown",
                        "topic": "",
                        "topic_type": "unknown",
                        "hook": "",
                        "hook_score": None,
                        "hook_formula": "",
                        "title": r["title"] or "",
                        "title_score": None,
                        "thumbnail_path": "",
                        "has_custom_thumbnail": 0,
                        "voice": "",
                        "duration_s": None,
                        "privacy": "public",
                        "published_at": r["published_at"] or "",
                        "hook_ret_15s": None,
                        "hook_ret_30s": None,
                        "hook_drop_15s": None,
                        "hook_drop_30s": None,
                    }

        agg_metrics = {}
        for r in con.execute(
            """SELECT youtube_id,
                      SUM(views) AS views,
                      SUM(watch_minutes) AS watch_minutes,
                      SUM(subs_gained) AS subs_gained,
                      SUM(likes) AS likes,
                      SUM(comments) AS comments,
                      SUM(impressions) AS impressions,
                      AVG(ctr) AS ctr,
                      AVG(avg_view_duration) AS avg_view_duration,
                      AVG(avg_view_pct) AS avg_view_pct,
                      COUNT(*) AS days_count
               FROM metrics GROUP BY youtube_id"""
        ).fetchall():
            agg_metrics[r["youtube_id"]] = dict(r)

        latest_snap = {}
        for r in con.execute(
            """SELECT s.* FROM video_snapshots s
               JOIN (SELECT youtube_id, MAX(day) AS md FROM video_snapshots GROUP BY youtube_id) t
                 ON s.youtube_id=t.youtube_id AND s.day=t.md"""
        ).fetchall():
            latest_snap[r["youtube_id"]] = dict(r)

        yt_fallback = {}
        if "yt_videos" in {x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            for r in con.execute("SELECT youtube_id, views, likes, comments, title, published_at FROM yt_videos"):
                yt_fallback[r["youtube_id"]] = dict(r)

    rows = []
    for yid, m in metas.items():
        if channels and m.get("channel") not in channels:
            continue
        am = agg_metrics.get(yid)
        sn = latest_snap.get(yid)
        yf = yt_fallback.get(yid)

        has_analytics = am is not None and (am.get("avg_view_pct") is not None or am.get("watch_minutes") is not None)
        if has_analytics:
            metric_source = "analytics"
        elif sn is not None or yf is not None:
            metric_source = "data_api_only"
        else:
            metric_source = "none"

        views = (am["views"] if am and am["views"] is not None
                 else sn["views"] if sn and sn["views"] is not None
                 else yf["views"] if yf else None)
        likes = (am["likes"] if am and am["likes"] is not None
                 else sn["likes"] if sn and sn["likes"] is not None
                 else yf["likes"] if yf else None)
        comments = (am["comments"] if am and am["comments"] is not None
                    else sn["comments"] if sn and sn["comments"] is not None
                    else yf["comments"] if yf else None)
        impressions = am["impressions"] if am and am["impressions"] is not None else (sn["impressions"] if sn else None)
        ctr = am["ctr"] if am and am["ctr"] is not None else (sn["ctr"] if sn else None)

        rows.append({
            "youtube_id": yid,
            "video_id": m.get("video_id") or "",
            "channel": m.get("channel") or "sin_canal",
            "privacy": m.get("privacy") or (sn["privacy"] if sn else "unknown"),
            "format": m.get("format") or "unknown",
            "topic_type": m.get("topic_type") or "unknown",
            "topic": m.get("topic") or "",
            "title": m.get("title") or (yf["title"] if yf else "") or "",
            "title_score": m.get("title_score"),
            "hook": m.get("hook") or "",
            "hook_score": m.get("hook_score"),
            "hook_score_band": _hook_band(m.get("hook_score")),
            "hook_formula": m.get("hook_formula") or "sin_formula",
            "voice": m.get("voice") or "desconocida",
            "duration_s": m.get("duration_s"),
            "has_custom_thumbnail": bool(m.get("has_custom_thumbnail")),
            "published_at": m.get("published_at") or (yf["published_at"] if yf else "") or "",
            "views": views,
            "watch_minutes": round(float(am["watch_minutes"]), 2) if am and am["watch_minutes"] is not None else None,
            "avg_view_duration": round(float(am["avg_view_duration"]), 2) if am and am["avg_view_duration"] is not None else None,
            "avg_view_pct": round(float(am["avg_view_pct"]), 2) if am and am["avg_view_pct"] is not None else None,
            "subs_gained": am["subs_gained"] if am else None,
            "likes": likes,
            "comments": comments,
            "impressions": impressions,
            "ctr": round(float(ctr), 4) if ctr is not None else None,
            "hook_ret_15s": m.get("hook_ret_15s") if m.get("hook_ret_15s") is not None else (sn["hook_ret_15s"] if sn else None),
            "hook_ret_30s": m.get("hook_ret_30s") if m.get("hook_ret_30s") is not None else (sn["hook_ret_30s"] if sn else None),
            "hook_drop_15s": m.get("hook_drop_15s"),
            "hook_drop_30s": m.get("hook_drop_30s"),
            "metric_source": metric_source,
            **experiment_attrs(m.get("channel") or "", m.get("video_id") or ""),
        })
    return rows


def _group_stats(rows: list[dict], attr: str, min_samples: int) -> list[dict]:
    buckets: dict[str, list[dict]] = {}
    for r in rows:
        key = str(r.get(attr) or "desconocido")
        buckets.setdefault(key, []).append(r)

    out = []
    for key, grp in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        usable = [x for x in grp if not _is_rewatch(x)]
        views_list = [x["views"] for x in grp if x["views"] is not None]
        pct_list = [x["avg_view_pct"] for x in usable if x["avg_view_pct"] is not None]
        dur_list = [x["avg_view_duration"] for x in usable if x["avg_view_duration"] is not None]
        r15_list = [x["hook_ret_15s"] for x in usable if x["hook_ret_15s"] is not None]
        r30_list = [x["hook_ret_30s"] for x in usable if x["hook_ret_30s"] is not None]
        ctr_list = [x["ctr"] for x in grp if x["ctr"] is not None]
        imp_list = [x["impressions"] for x in grp if x["impressions"] is not None]
        n = len(grp)
        n_analytics = len(pct_list)
        n_retention = len(r15_list)
        out.append({
            "group": key,
            "n": n,
            "sufficient": n >= min_samples,
            "n_analytics": n_analytics,
            "n_retention": n_retention,
            "n_hook_30s": len(r30_list),
            "n_impressions": len(ctr_list),
            "n_rewatch": sum(1 for x in grp if _is_rewatch(x)),
            "total_views": int(sum(views_list)) if views_list else 0,
            "median_views": _med(views_list),
            "median_avg_view_pct": _med(pct_list) if n_analytics >= min_samples else None,
            "median_avg_view_duration": _med(dur_list) if n_analytics >= min_samples else None,
            "median_hook_ret_15s": _med(r15_list) if n_retention >= min_samples else None,
            "median_hook_ret_30s": _med(r30_list) if len(r30_list) >= min_samples else None,
            "total_impressions": int(sum(imp_list)) if imp_list else 0,
            "median_ctr": _med(ctr_list),
        })
    return out


def build_report(
    channels: list[str] | None = None,
    *,
    min_samples: int | None = None,
    st: dict | None = None,
) -> dict:
    st = st if st is not None else settings()
    if min_samples is None:
        min_samples = int((st.get("analytics") or {}).get("min_formula_samples", 5))
    all_rows = _load_video_rows(channels)
    public_rows = [r for r in all_rows if r["privacy"] not in ("private", "missing")]
    private_rows = [r for r in all_rows if r["privacy"] == "private"]
    missing_rows = [r for r in all_rows if r["privacy"] == "missing"]

    eval_rows = public_rows  # never mix private 0-view rows into averages/medians
    groups = {
        "by_channel": _group_stats(eval_rows, "channel", min_samples),
        "by_format": _group_stats(eval_rows, "format", min_samples),
        "by_topic_type": _group_stats(eval_rows, "topic_type", min_samples),
        "by_hook_formula": _group_stats(eval_rows, "hook_formula", min_samples),
        "by_hook_score_band": _group_stats(eval_rows, "hook_score_band", min_samples),
        # 06-12-2026: experiments (see experiment_attrs). CTR = thumbnail impressions from the Reporting API.
        "by_hook_form": _group_stats(eval_rows, "hook_form", min_samples),
        "by_thumb_style": _group_stats(eval_rows, "thumb_style", min_samples),
        "by_thumb_extras": _group_stats(eval_rows, "thumb_extras", min_samples),
        "by_thumb_layout": _group_stats(eval_rows, "thumb_layout", min_samples),
        "by_first_scene": _group_stats(eval_rows, "first_scene", min_samples),
    }

    # Top performers (retention and clicks/views). Rewatch/loop Shorts are listed separately.
    ret_pool = [r for r in eval_rows if not _is_rewatch(r) and r["hook_ret_15s"] is not None]
    top_retention = sorted(
        ret_pool,
        key=lambda r: (r["hook_ret_15s"] or 0.0, r["avg_view_pct"] or 0.0, r["views"] or 0),
        reverse=True,
    )[:10]
    worst_retention = sorted(
        ret_pool,
        key=lambda r: (r["hook_ret_15s"] if r["hook_ret_15s"] is not None else 9.0, r["avg_view_pct"] or 0.0),
    )[:10]
    rewatch_outliers = [r for r in eval_rows if _is_rewatch(r)]

    click_pool = [r for r in eval_rows if r["views"] is not None]
    top_clicks = sorted(
        click_pool,
        key=lambda r: (r["ctr"] if r["ctr"] is not None else -1.0, r["views"] or 0),
        reverse=True,
    )[:10]

    # Careful conclusions only when >=2 groups meet min_samples
    conclusions = []
    if len(eval_rows) < min_samples:
        conclusions.append(
            f"Muestra total pública insuficiente ({len(eval_rows)} vídeos < {min_samples}); "
            "no se deben sacar conclusiones todavía."
        )
    else:
        for dim, label in (
            ("by_channel", "canal"),
            ("by_format", "formato"),
            ("by_topic_type", "tipo de tema"),
            ("by_hook_formula", "fórmula de hook"),
        ):
            suff = [g for g in groups[dim] if g["sufficient"] and g["median_views"] is not None]
            if len(suff) >= 2:
                best_v = max(suff, key=lambda g: g["median_views"] or 0)
                conclusions.append(
                    f"Por {label} (grupos con n>={min_samples}): mayor mediana de visitas en "
                    f"«{best_v['group']}» ({best_v['median_views']:.0f}, n={best_v['n']})."
                )
            suff_ret = [g for g in groups[dim] if g["sufficient"] and g["n_retention"] >= min_samples and g["median_hook_ret_15s"] is not None]
            if len(suff_ret) >= 2:
                best_r = max(suff_ret, key=lambda g: g["median_hook_ret_15s"] or 0)
                conclusions.append(
                    f"Por {label} (retención hook 15s, n>={min_samples}): mejor «{best_r['group']}» "
                    f"({best_r['median_hook_ret_15s']*100:.1f}%, n={best_r['n_retention']})."
                )
        if not conclusions:
            conclusions.append(
                f"Ninguna dimensión tiene al menos 2 grupos con n>={min_samples} y métricas completas; "
                "solo se muestran cifras descriptivas."
            )

    analytics_n = sum(1 for r in eval_rows if r["metric_source"] == "analytics")
    retention_n = sum(1 for r in eval_rows if r["hook_ret_15s"] is not None)
    impressions_n = sum(1 for r in eval_rows if r["impressions"] is not None)

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "min_samples": min_samples,
        "counts": {
            "total_known": len(all_rows),
            "public": len(public_rows),
            "private": len(private_rows),
            "missing": len(missing_rows),
            "with_analytics": analytics_n,
            "with_retention_curve": retention_n,
            "with_impressions": impressions_n,
        },
        "groups": groups,
        "top_retention": top_retention,
        "worst_retention": worst_retention,
        "rewatch_outliers": rewatch_outliers,
        "top_clicks": top_clicks,
        "conclusions": conclusions,
        "videos": all_rows,
    }


def _fmt_pct(v: float | None, mult100: bool = False) -> str:
    if v is None:
        return "—"
    return f"{(v * 100 if mult100 else v):.1f}%"


def _fmt_num(v: float | int | None) -> str:
    if v is None:
        return "—"
    return f"{v:.0f}" if isinstance(v, (int, float)) else str(v)


def _md_group_table(title: str, rows: list[dict]) -> list[str]:
    out = [f"## {title}", ""]
    if not rows:
        out.append("_Sin vídeos públicos evaluables._\n")
        return out
    out.append("| Grupo | n | Muestra | Visitas med. | Visitas tot. | % visto med. | Hook 15s | Hook 30s | Impr. | CTR med. |")
    out.append("|---|---:|---|---:|---:|---:|---:|---:|---:|---:|")
    for g in rows:
        flag = "OK" if g["sufficient"] else "insuf."
        out.append(
            f"| {g['group']} | {g['n']} | {flag} | {_fmt_num(g['median_views'])} | {g['total_views']} | "
            f"{_fmt_pct(g['median_avg_view_pct'])} | {_fmt_pct(g['median_hook_ret_15s'], True)} | "
            f"{_fmt_pct(g['median_hook_ret_30s'], True)} | {g['total_impressions'] or '—'} | "
            f"{_fmt_pct(g['median_ctr'], True) if g['median_ctr'] is not None and g['median_ctr'] <= 1 else _fmt_pct(g['median_ctr'])} |"
        )
    out.append("")
    return out


def render_markdown(rep: dict) -> str:
    c = rep["counts"]
    L = [
        f"# Informe de rendimiento en YouTube ({rep['generated_at']} Europe/Madrid)",
        "",
        f"- **Vídeos conocidos:** {c['total_known']} (públicos: {c['public']}, privados: {c['private']}, no encontrados: {c['missing']})",
        f"- **Cobertura de métricas (sobre públicos):** Analytics API={c['with_analytics']}, curva retención={c['with_retention_curve']}, impresiones/CTR={c['with_impressions']}",
        f"- **Umbral mínimo por grupo:** `n >= {rep['min_samples']}` (todo grupo por debajo se marca como `insuf.`). "
        "Las columnas de % visto y hook 15s/30s se ocultan si *esa* métrica no llega al umbral.",
        "- **Hook 15s vs 30s:** casi todos los vídeos con curva son Shorts de ~30 s, así que 30 s cae cerca del final, no en el gancho. El dato de gancho útil es la retención a 15 s (y la caída 0–15 s).",
        "- **Relanzamientos:** YouTube puede devolver % visto > 100 y audiencia a 15 s > 1 cuando un Short se relanza. Esos casos no entran en las medianas ni en el top/peor de retención.",
        "",
        "## Conclusiones prudentes",
        "",
    ]
    for con in rep["conclusions"]:
        L.append(f"- {con}")
    L.append("")
    L += _md_group_table("Por canal", rep["groups"]["by_channel"])
    L += _md_group_table("Por formato", rep["groups"]["by_format"])
    L += _md_group_table("Por tipo de tema (news vs evergreen)", rep["groups"]["by_topic_type"])
    L += _md_group_table("Por fórmula de hook", rep["groups"]["by_hook_formula"])
    L += _md_group_table("Por banda de nota de hook", rep["groups"]["by_hook_score_band"])
    L.append("## Experimentos (06-12-2026)")
    L.append("")
    L.append("Comparar solo grupos con muestra OK. En Shorts el CTR casi no existe (se ven en el feed, sin "
             "miniatura): para ellos manda la retención a 15 s; el CTR sirve sobre todo para los largos.")
    L.append("")
    for key, title in (("by_hook_form", "Forma del gancho"), ("by_thumb_style", "Estilo de miniatura"),
                       ("by_thumb_extras", "Píldora / etiqueta en la miniatura"),
                       ("by_thumb_layout", "Diseño de miniatura (16:9)"),
                       ("by_first_scene", "Plano inicial del Short")):
        if rep["groups"].get(key):
            L += _md_group_table(title, rep["groups"][key])

    if rep.get("rewatch_outliers"):
        L.append("## Shorts con mucho relanzamiento (fuera de medianas y del top)")
        L.append("")
        L.append("| Canal | Vídeo | % visto | Hook 15s | Visitas |")
        L.append("|---|---|---:|---:|---:|")
        for r in sorted(rep["rewatch_outliers"], key=lambda x: -(x.get("hook_ret_15s") or x.get("avg_view_pct") or 0)):
            L.append(
                f"| {r['channel']} | {(r['title'] or r['youtube_id'])[:50]} | {_fmt_pct(r['avg_view_pct'])} | "
                f"{_fmt_pct(r['hook_ret_15s'], True)} | {_fmt_num(r['views'])} |"
            )
        L.append("")

    L.append("## Qué retiene mejor (top vídeos con curva a 15 s, sin relanzamientos extremos)")
    L.append("")
    if rep["top_retention"]:
        L.append("| Canal | Vídeo | Formato | Hook score | % visto | Hook 15s | Hook 30s | Visitas |")
        L.append("|---|---|---|---:|---:|---:|---:|---:|")
        for r in rep["top_retention"]:
            L.append(
                f"| {r['channel']} | {(r['title'] or r['youtube_id'])[:50]} | {r['format']} | "
                f"{_fmt_num(r['hook_score'])} | {_fmt_pct(r['avg_view_pct'])} | "
                f"{_fmt_pct(r['hook_ret_15s'], True)} | {_fmt_pct(r['hook_ret_30s'], True)} | {_fmt_num(r['views'])} |"
            )
    else:
        L.append("_Todavía no hay datos de retención (YouTube Analytics API pendiente o sin muestra)._")
    L.append("")

    L.append("## Qué retiene peor (curva a 15 s, sin relanzamientos extremos)")
    L.append("")
    if rep.get("worst_retention"):
        L.append("| Canal | Vídeo | Formato | Hook score | % visto | Hook 15s | Hook 30s | Visitas |")
        L.append("|---|---|---|---:|---:|---:|---:|---:|")
        for r in rep["worst_retention"]:
            L.append(
                f"| {r['channel']} | {(r['title'] or r['youtube_id'])[:50]} | {r['format']} | "
                f"{_fmt_num(r['hook_score'])} | {_fmt_pct(r['avg_view_pct'])} | "
                f"{_fmt_pct(r['hook_ret_15s'], True)} | {_fmt_pct(r['hook_ret_30s'], True)} | {_fmt_num(r['views'])} |"
            )
    else:
        L.append("_Sin muestra de retención utilizable._")
    L.append("")

    L.append("## Qué consigue más clics / visitas (top vídeos públicos)")
    L.append("")
    if rep["top_clicks"]:
        L.append("| Canal | Título | Tipo | Visitas | Impr. | CTR | Hook |")
        L.append("|---|---|---|---:|---:|---:|---|")
        for r in rep["top_clicks"]:
            ctr_s = _fmt_pct(r["ctr"], True) if r["ctr"] is not None and r["ctr"] <= 1 else _fmt_pct(r["ctr"])
            L.append(
                f"| {r['channel']} | {(r['title'] or r['youtube_id'])[:50]} | {r['topic_type']} | "
                f"{_fmt_num(r['views'])} | {r['impressions'] or '—'} | {ctr_s} | {(r['hook'] or '')[:45]} |"
            )
    else:
        L.append("_Sin vídeos públicos con visitas._")
    L.append("")
    return "\n".join(L)


CSV_FIELDS = [
    "youtube_id", "video_id", "channel", "privacy", "format", "topic_type", "topic",
    "title", "title_score", "hook", "hook_score", "hook_score_band", "hook_formula",
    "voice", "duration_s", "has_custom_thumbnail", "published_at",
    "views", "watch_minutes", "avg_view_duration", "avg_view_pct",
    "hook_ret_15s", "hook_ret_30s", "hook_drop_15s", "hook_drop_30s",
    "impressions", "ctr", "likes", "comments", "subs_gained", "metric_source",
    "hook_form", "thumb_style", "thumb_extras", "thumb_layout", "first_scene",
]


def render_csv(rep: dict) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
    w.writeheader()
    for r in rep["videos"]:
        w.writerow(r)
    return buf.getvalue()


def write_report(
    channels: list[str] | None = None,
    *,
    fmt: str = "both",
    out: Path | None = None,
    min_samples: int | None = None,
    st: dict | None = None,
) -> dict[str, Any]:
    rep = build_report(channels, min_samples=min_samples, st=st)
    md = render_markdown(rep)
    csv_txt = render_csv(rep)

    out_dir = data_dir() / "analytics"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d")
    written: list[str] = []

    if fmt in ("md", "both"):
        p_md = (out if (out and fmt == "md") else (out.with_suffix(".md") if out else out_dir / f"report-{stamp}.md"))
        p_md.parent.mkdir(parents=True, exist_ok=True)
        p_md.write_text(md, encoding="utf-8")
        written.append(str(p_md))
    if fmt in ("csv", "both"):
        p_csv = (out if (out and fmt == "csv") else (out.with_suffix(".csv") if out else out_dir / f"report-{stamp}.csv"))
        p_csv.parent.mkdir(parents=True, exist_ok=True)
        p_csv.write_text(csv_txt, encoding="utf-8")
        written.append(str(p_csv))

    return {"files": written, "markdown": md, "report": rep}
