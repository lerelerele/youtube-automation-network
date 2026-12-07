"""Per-channel report: what was produced, exported, uploaded and how many views it got.

    python -m yan report                 # every channel
    python -m yan report -c tech-es      # one channel
    python -m yan report --json          # machine-readable

Read-only: opens data/yan.sqlite3 in read-only mode and never calls YouTube. Views come from the
tables the factory already fills: yt_videos (public view counts, analytics/feedback.py, needs
YAN_YT_API_KEY + [feedback] youtube_channel) and metrics (YouTube Analytics, `python -m yan stats`,
needs the OAuth login with the analytics scope).
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from .config import data_dir, list_channels, load_channel, settings


def _connect(path: Path | None = None):
    p = path or data_dir() / "yan.sqlite3"
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def _tables(con) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def build(slugs: list[str] | None = None, db_path: Path | None = None, now: float | None = None) -> dict:
    now = now or time.time()
    week = now - 7 * 86400
    con = _connect(db_path)
    tabs = _tables(con)
    known = set(list_channels())
    in_db = {r[0] for r in con.execute("SELECT DISTINCT channel FROM videos")} if "videos" in tabs else set()
    slugs = slugs or sorted(in_db or known)      # channels that have made something
    out = {"generated_at": now, "channels": [], "notes": []}
    for slug in slugs:
        try:
            ch = load_channel(slug)
            niche, name, kind = ch.get("channel", "niche", ""), ch.name, ch.get("format").get("kind", "short")
        except Exception:
            niche, name, kind = "", slug, "?"
        r = {"channel": slug, "name": name, "niche": niche, "format": kind}
        q = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
        if "videos" in tabs:
            r["videos_ready"] = q("SELECT count(*) FROM videos WHERE channel=? AND status='ready'", slug)
            r["videos_ready_7d"] = q("SELECT count(*) FROM videos WHERE channel=? AND status='ready' AND created_at>=?",
                                     slug, week)
            r["videos_producing"] = q("SELECT count(*) FROM videos WHERE channel=? AND status='producing'", slug)
            last = q("SELECT max(updated_at) FROM videos WHERE channel=? AND status='ready'", slug)
            r["last_ready"] = time.strftime("%Y-%m-%d %H:%M", time.localtime(last)) if last else None
        if "exports" in tabs:
            r["exported"] = q("SELECT count(*) FROM exports WHERE channel=?", slug)
        if "opportunities" in tabs:
            r["topics"] = {row[0]: row[1] for row in con.execute(
                "SELECT status, count(*) FROM opportunities WHERE channel=? GROUP BY status", (slug,))}
        if "publications" in tabs:
            pubs = con.execute("SELECT status, privacy, count(*) n FROM publications WHERE channel=? GROUP BY status, privacy",
                               (slug,)).fetchall()
            r["publications"] = {f"{p['status']}/{p['privacy']}": p["n"] for p in pubs}
            r["uploaded"] = sum(p["n"] for p in pubs if p["status"] == "uploaded")
        if "yt_videos" in tabs:
            rows = con.execute("SELECT youtube_id, title, views, likes, comments, fetched_at FROM yt_videos "
                               "WHERE channel=? AND views IS NOT NULL ORDER BY views DESC", (slug,)).fetchall()
            v = [x["views"] or 0 for x in rows]
            r["youtube"] = {"videos_with_views": len(rows), "views": sum(v), "max": max(v) if v else 0,
                            "avg": round(sum(v) / len(v), 1) if v else 0,
                            "likes": sum(x["likes"] or 0 for x in rows),
                            "comments": sum(x["comments"] or 0 for x in rows),
                            "fetched": time.strftime("%Y-%m-%d %H:%M", time.localtime(max(x["fetched_at"] or 0 for x in rows)))
                            if rows else None,
                            "top": [{"title": x["title"], "views": x["views"], "url": f"https://youtu.be/{x['youtube_id']}"}
                                    for x in rows[:3]]}
        if "metrics" in tabs:
            m = con.execute("SELECT count(DISTINCT youtube_id), sum(views), sum(watch_minutes), avg(avg_view_pct), "
                            "sum(subs_gained) FROM metrics WHERE channel=?", (slug,)).fetchone()
            r["analytics"] = {"videos": m[0], "views": m[1], "watch_minutes": round(m[2] or 0, 1),
                              "avg_view_pct": round(m[3], 1) if m[3] is not None else None, "subs_gained": m[4]} \
                if m[0] else None
        if "feedback" in tabs:
            r["owner_labels"] = {row[0]: row[1] for row in con.execute(
                "SELECT label, count(*) FROM feedback WHERE channel=? GROUP BY label", (slug,))}
        out["channels"].append(r)

    # per niche (several channels may share one)
    by_niche: dict[str, dict] = {}
    for r in out["channels"]:
        n = by_niche.setdefault(r["niche"] or r["channel"], {"channels": [], "videos_ready": 0, "uploaded": 0, "views": 0})
        n["channels"].append(r["channel"])
        n["videos_ready"] += r.get("videos_ready", 0)
        n["uploaded"] += r.get("uploaded", 0)
        n["views"] += (r.get("youtube") or {}).get("views", 0)
    out["niches"] = by_niche

    # what is missing to get more numbers
    fb = settings().get("feedback", {}) or {}
    if not fb.get("youtube_channel"):
        out["notes"].append("Sin [feedback] youtube_channel en settings.toml: no hay visitas públicas por vídeo.")
    if not os.environ.get("YAN_YT_API_KEY"):
        out["notes"].append("YAN_YT_API_KEY no está en el entorno de esta consola: las visitas mostradas son las "
                            "últimas que guardó la fábrica (yt_videos), no se actualizan desde aquí.")
    if "metrics" not in tabs or not con.execute("SELECT 1 FROM metrics LIMIT 1").fetchone():
        out["notes"].append("La tabla metrics está vacía: no hay retención, minutos vistos ni CTR. Hace falta YouTube "
                            "Analytics (inicio de sesión OAuth con permiso de analytics) y `python -m yan stats`.")
    if "yt_videos" in tabs:
        unmatched = con.execute("SELECT count(*) FROM yt_videos WHERE channel IS NULL OR channel=''").fetchone()[0]
        if unmatched:
            out["notes"].append(f"{unmatched} vídeo(s) del canal de YouTube no se han podido asociar a un canal de YAN "
                                "(se emparejan por título).")
    con.close()
    return out


def render(rep: dict) -> str:
    L = [f"INFORME POR CANAL · {time.strftime('%Y-%m-%d %H:%M', time.localtime(rep['generated_at']))}", ""]
    tot = {"ready": 0, "up": 0, "views": 0}
    for r in rep["channels"]:
        yt = r.get("youtube") or {}
        tot["ready"] += r.get("videos_ready", 0)
        tot["up"] += r.get("uploaded", 0)
        tot["views"] += yt.get("views", 0)
        L.append(f"■ {r['channel']} · {r['name']} ({r['format']})")
        if r["niche"]:
            L.append(f"  nicho: {r['niche']}")
        L.append(f"  vídeos listos: {r.get('videos_ready', 0)} (7 días: {r.get('videos_ready_7d', 0)}, en curso: "
                 f"{r.get('videos_producing', 0)}) · exportados: {r.get('exported', 0)} · último: {r.get('last_ready') or '-'}")
        pubs = ", ".join(f"{k}: {v}" for k, v in sorted((r.get("publications") or {}).items())) or "ninguna"
        L.append(f"  subidas a YouTube: {r.get('uploaded', 0)} ({pubs})")
        if yt.get("videos_with_views"):
            L.append(f"  visitas: {yt['views']} en {yt['videos_with_views']} vídeos (media {yt['avg']}, máx {yt['max']}) · "
                     f"likes {yt['likes']} · comentarios {yt['comments']} · datos de {yt['fetched']}")
            for t in yt["top"]:
                L.append(f"    {t['views']:>6}  {t['title'][:70]}  {t['url']}")
        else:
            L.append("  visitas: sin datos")
        if r.get("analytics"):
            a = r["analytics"]
            L.append(f"  analytics: {a['views']} visitas, {a['watch_minutes']} min vistos, {a['avg_view_pct']}% visto de media, "
                     f"+{a['subs_gained']} suscriptores")
        if r.get("topics"):
            L.append("  temas: " + ", ".join(f"{k} {v}" for k, v in sorted(r["topics"].items())))
        L.append("")
    if len(rep.get("niches", {})) > 1:
        L.append("POR NICHO")
        for n, v in sorted(rep["niches"].items(), key=lambda kv: -kv[1]["views"]):
            L.append(f"  {v['views']:>7} visitas · {v['uploaded']:>3} subidos · {v['videos_ready']:>4} listos · {n[:60]} "
                     f"({', '.join(v['channels'])})")
        L.append("")
    L.append(f"TOTAL: {tot['ready']} vídeos listos · {tot['up']} subidos · {tot['views']} visitas")
    if rep["notes"]:
        L += ["", "FALTA PARA TENER MÁS DATOS:"] + [f"  - {n}" for n in rep["notes"]]
    return "\n".join(L)


def main(slugs: list[str] | None = None, as_json: bool = False) -> str:
    rep = build(slugs)
    return json.dumps(rep, ensure_ascii=False, indent=1) if as_json else render(rep)
