"""Impressions and impressions CTR via the YouTube Reporting API (bulk daily CSV reports).

reports.query (Analytics API) does not expose them; the Reporting API report type
`channel_reach_basic_a1` does (dimensions date, channel_id, video_id; metrics
video_thumbnail_impressions, video_thumbnail_impressions_ctr). How it works:
  1. once per channel, create a reporting job for that report type (idempotent here);
  2. YouTube generates one CSV per day; the first ones appear roughly a day or two later;
  3. each run downloads the reports not yet imported and upserts metrics.impressions / ctr.
"""
from __future__ import annotations

import csv
import io

from .. import db

REPORT_TYPE = "channel_reach_basic_a1"


def parse_csv(text: str) -> list[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        if not r.get("video_id"):
            continue
        d = r["date"]
        day = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d
        rows.append({"youtube_id": r["video_id"], "day": day,
                     "impressions": int(float(r.get("video_thumbnail_impressions") or 0)),
                     "ctr": float(r.get("video_thumbnail_impressions_ctr") or 0)})
    return rows


def store(channel_slug: str, rows: list[dict]) -> int:
    with db.connect() as con:
        for r in rows:
            con.execute("INSERT INTO metrics(channel, youtube_id, day, impressions, ctr) VALUES(?,?,?,?,?) "
                        "ON CONFLICT(youtube_id, day) DO UPDATE SET impressions=excluded.impressions, ctr=excluded.ctr",
                        (channel_slug, r["youtube_id"], r["day"], r["impressions"], r["ctr"]))
    return len(rows)


def sync(channel) -> dict:
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload
    from ..publish.youtube import credentials

    svc = build("youtubereporting", "v1", credentials=credentials(channel), cache_discovery=False)
    jobs = svc.jobs().list().execute().get("jobs", [])
    job = next((j for j in jobs if j["reportTypeId"] == REPORT_TYPE), None)
    if not job:
        job = svc.jobs().create(body={"reportTypeId": REPORT_TYPE, "name": f"yan-{channel.slug}-reach"}).execute()
        return {"job": job["id"], "created": True, "imported": 0,
                "note": "job created; first daily reports appear after YouTube generates them"}
    with db.connect() as con:
        con.execute("CREATE TABLE IF NOT EXISTS reporting_imports(report_id TEXT PRIMARY KEY, channel TEXT, at REAL)")
        done = {r["report_id"] for r in con.execute("SELECT report_id FROM reporting_imports WHERE channel=?",
                                                    (channel.slug,))}
    reports = svc.jobs().reports().list(jobId=job["id"]).execute().get("reports", [])
    imported = 0
    for rep in reports:
        if rep["id"] in done:
            continue
        buf = io.BytesIO()
        req = svc.media().download(resourceName="")
        req.uri = rep["downloadUrl"]  # same pattern as Google's official Reporting API Python sample
        dl = MediaIoBaseDownload(buf, req, chunksize=1 << 20)
        fin = False
        while not fin:
            _, fin = dl.next_chunk()
        imported += store(channel.slug, parse_csv(buf.getvalue().decode("utf-8")))
        with db.connect() as con:
            con.execute("INSERT OR IGNORE INTO reporting_imports VALUES(?,?,?)", (rep["id"], channel.slug, db.now()))
    return {"job": job["id"], "created": False, "reports": len(reports), "imported_rows": imported}
