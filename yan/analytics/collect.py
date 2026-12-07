"""Metrics + learning loop.

collect(): YouTube Analytics API reports.query per uploaded video (views, watch time, average view
duration/percentage, subscribers, likes, comments, shares). Impressions and impressions CTR are NOT
exposed by reports.query; analytics/reporting.py imports them from the bulk Reporting API.

compare(): groups a channel's own videos by one attribute at a time (hook formula, length bucket,
title score band) and reports medians with n. It labels everything with n<5 as insufficient and
never claims causation: it proposes the next controlled experiment instead.
"""
from __future__ import annotations

import json
import statistics
from datetime import date, timedelta

from .. import db
from ..config import data_dir

# The SQL in compare() reads impressions/ctr written by reporting.py into the same rows.

METRICS = "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,subscribersGained,likes,comments,shares"


def collect(channel, days: int = 28) -> int:
    from googleapiclient.discovery import build
    from ..publish.youtube import credentials
    yta = build("youtubeAnalytics", "v2", credentials=credentials(channel), cache_discovery=False)
    end, start = date.today(), date.today() - timedelta(days=days)
    n = 0
    with db.connect() as con:
        vids = con.execute("SELECT youtube_id FROM publications WHERE channel=? AND status='uploaded'",
                           (channel.slug,)).fetchall()
        for v in vids:
            r = yta.reports().query(ids="channel==MINE", startDate=start.isoformat(), endDate=end.isoformat(),
                                    metrics=METRICS, dimensions="day", filters=f"video=={v['youtube_id']}").execute()
            cols = [c["name"] for c in r.get("columnHeaders", [])]
            for row in r.get("rows", []):
                d = dict(zip(cols, row))
                con.execute("INSERT INTO metrics(channel, youtube_id, day, views, avg_view_duration, "
                            "avg_view_pct, watch_minutes, subs_gained, likes, comments, shares) VALUES(?,?,?,?,?,?,?,?,?,?,?) "
                            "ON CONFLICT(youtube_id, day) DO UPDATE SET views=excluded.views, "
                            "avg_view_duration=excluded.avg_view_duration, avg_view_pct=excluded.avg_view_pct, "
                            "watch_minutes=excluded.watch_minutes, subs_gained=excluded.subs_gained, "
                            "likes=excluded.likes, comments=excluded.comments, shares=excluded.shares",
                            (channel.slug, v["youtube_id"], d["day"], d["views"], d["averageViewDuration"],
                             d["averageViewPercentage"], d["estimatedMinutesWatched"], d["subscribersGained"],
                             d["likes"], d["comments"], d["shares"]))
                n += 1
    return n


def _attrs(channel_slug: str, video_id: str) -> dict:
    p = data_dir() / "runs" / channel_slug / video_id / "script.json"
    if not p.exists():
        return {}
    s = json.loads(p.read_text(encoding="utf-8"))
    secs = s.get("estimated_seconds", 0)
    return {"hook_formula": s["hook_scores"][0].get("formula"),
            "length": "<35s" if secs < 35 else "35-50s" if secs <= 50 else ">50s",
            "title_band": "title>=80" if s["title_scores"][0]["score"] >= 80 else "title<80"}


def compare(channel_slug: str) -> dict:
    with db.connect() as con:
        rows = con.execute("""SELECT p.video_id, p.youtube_id, SUM(m.views) views, AVG(m.avg_view_pct) pct, AVG(m.ctr) ctr
                              FROM publications p JOIN metrics m ON m.youtube_id=p.youtube_id
                              WHERE p.channel=? GROUP BY p.youtube_id""", (channel_slug,)).fetchall()
    vids = [{**dict(r), **_attrs(channel_slug, r["video_id"])} for r in rows]
    report = {"videos": len(vids), "groups": {}, "note": "correlation only; n<5 per group = insufficient"}
    for attr in ("hook_formula", "length", "title_band"):
        g = {}
        for v in vids:
            g.setdefault(v.get(attr), []).append(v)
        report["groups"][attr] = {
            str(k): {"n": len(vs), "median_views": statistics.median(x["views"] for x in vs),
                     "median_view_pct": round(statistics.median(x["pct"] or 0 for x in vs), 1),
                     "median_ctr": round(statistics.median(x["ctr"] or 0 for x in vs), 2),
                     "sufficient": len(vs) >= 5} for k, vs in g.items()}
    weakest = min(report["groups"].get("length", {}).items(), key=lambda kv: kv[1]["n"], default=None)
    report["next_experiment"] = (
        "Not enough data yet: publish >=10 Shorts before comparing." if len(vids) < 10 else
        f"Alternate the least-tested length bucket ({weakest[0]}) with the current default for the next 6 Shorts, "
        "same topic family, same posting hour; compare median view %.")
    return report
