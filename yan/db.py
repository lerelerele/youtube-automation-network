"""SQLite persistence. One file for the whole network; every row is keyed by channel slug,
so channels never share opportunities, videos, publications or metrics."""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager

from .config import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY, channel TEXT NOT NULL, collector TEXT NOT NULL, topic TEXT,
  title TEXT, url TEXT, metrics TEXT, published_at TEXT, collected_at REAL,
  evidence TEXT CHECK(evidence IN ('verified','estimate','hypothesis')) DEFAULT 'verified',
  UNIQUE(channel, collector, url)
);
CREATE TABLE IF NOT EXISTS opportunities (
  id INTEGER PRIMARY KEY, channel TEXT NOT NULL, topic TEXT NOT NULL, angle TEXT,
  score REAL, factors TEXT, sources TEXT, fingerprint TEXT NOT NULL,
  status TEXT DEFAULT 'new', created_at REAL, UNIQUE(channel, fingerprint)
);
CREATE TABLE IF NOT EXISTS videos (
  id TEXT PRIMARY KEY, channel TEXT NOT NULL, opportunity_id INTEGER, status TEXT,
  title TEXT, file_path TEXT, file_sha256 TEXT, run_dir TEXT, created_at REAL, updated_at REAL,
  tiktok_publish_id TEXT, tiktok_status TEXT, tiktok_uploaded_at REAL, tiktok_error TEXT
);
CREATE TABLE IF NOT EXISTS stages (
  video_id TEXT, stage TEXT, status TEXT, started REAL, finished REAL, error TEXT, artifact TEXT,
  PRIMARY KEY(video_id, stage)
);
CREATE TABLE IF NOT EXISTS publications (
  id INTEGER PRIMARY KEY, video_id TEXT, channel TEXT NOT NULL, youtube_id TEXT, privacy TEXT,
  publish_at TEXT, file_sha256 TEXT, status TEXT, attempts INTEGER DEFAULT 0, last_error TEXT,
  uploaded_at REAL, UNIQUE(channel, file_sha256)
);
CREATE TABLE IF NOT EXISTS metrics (
  channel TEXT, youtube_id TEXT, day TEXT, views INTEGER, impressions INTEGER, ctr REAL,
  avg_view_duration REAL, avg_view_pct REAL, watch_minutes REAL, subs_gained INTEGER,
  likes INTEGER, comments INTEGER, shares INTEGER, extra TEXT, PRIMARY KEY(youtube_id, day)
);
CREATE TABLE IF NOT EXISTS api_usage (day TEXT, api TEXT, units INTEGER, PRIMARY KEY(day, api));
CREATE TABLE IF NOT EXISTS exports (
  video_id TEXT PRIMARY KEY, channel TEXT NOT NULL, path TEXT, exported_at REAL
);
CREATE TABLE IF NOT EXISTS retention_curves (
  youtube_id TEXT NOT NULL,
  day TEXT NOT NULL,
  elapsed_ratio REAL NOT NULL,
  watch_ratio REAL NOT NULL,
  relative_performance REAL,
  PRIMARY KEY (youtube_id, day, elapsed_ratio)
);
CREATE TABLE IF NOT EXISTS video_analytics_meta (
  youtube_id TEXT PRIMARY KEY,
  video_id TEXT,
  channel TEXT,
  format TEXT,
  topic TEXT,
  topic_type TEXT,
  hook TEXT,
  hook_score REAL,
  hook_formula TEXT,
  title TEXT,
  title_score REAL,
  thumbnail_path TEXT,
  has_custom_thumbnail INTEGER,
  voice TEXT,
  duration_s REAL,
  privacy TEXT,
  published_at TEXT,
  hook_ret_15s REAL,
  hook_ret_30s REAL,
  hook_drop_15s REAL,
  hook_drop_30s REAL,
  last_synced_day TEXT,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS video_snapshots (
  youtube_id TEXT NOT NULL,
  day TEXT NOT NULL,
  views INTEGER,
  likes INTEGER,
  comments INTEGER,
  impressions INTEGER,
  ctr REAL,
  watch_minutes REAL,
  avg_view_duration REAL,
  avg_view_pct REAL,
  subs_gained INTEGER,
  hook_ret_15s REAL,
  hook_ret_30s REAL,
  privacy TEXT,
  fetched_at REAL,
  PRIMARY KEY (youtube_id, day)
);
"""

# columns added after the first release: (table, column, declaration)
MIGRATIONS = [("opportunities", "attempts", "INTEGER DEFAULT 0"), ("opportunities", "last_error", "TEXT"),
              ("videos", "tiktok_publish_id", "TEXT"), ("videos", "tiktok_status", "TEXT"),
              ("videos", "tiktok_uploaded_at", "REAL"), ("videos", "tiktok_error", "TEXT"),
              ("videos", "hold", "TEXT"),
              # 03-12: idempotent uploads (publications: pending -> uploading -> uploaded)
              ("publications", "created_at", "REAL"), ("publications", "marker", "TEXT"),
              ("publications", "locked_at", "REAL"), ("publications", "lock_owner", "TEXT")]     # 02-12: why a finished video must not be uploaded (TTS gate)
_migrated: set[str] = set()


def _migrate(con, key: str):
    if key in _migrated:
        return
    for table, col, decl in MIGRATIONS:
        if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    _migrated.add(key)


@contextmanager
def connect(path=None):
    path = path or (data_dir() / "yan.sqlite3")
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    _migrate(con, str(path))
    try:
        yield con
        con.commit()
    finally:
        con.close()


def now() -> float:
    return time.time()


def j(x) -> str:
    return json.dumps(x, ensure_ascii=False)


def add_usage(con, api: str, units: int):
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 8 * 3600))  # quota resets at PT midnight
    con.execute("INSERT INTO api_usage(day,api,units) VALUES(?,?,?) ON CONFLICT(day,api) "
                "DO UPDATE SET units=units+excluded.units", (day, api, units))


def usage_today(con, api: str) -> int:
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 8 * 3600))
    r = con.execute("SELECT units FROM api_usage WHERE day=? AND api=?", (day, api)).fetchone()
    return r["units"] if r else 0


DATA_QUOTA_LIMIT = 10_000
DATA_QUOTA_BLOCKED_API = "youtube_data_blocked"


def data_units_today(con) -> int:
    """Tracked Data API writes (youtube_data). Reads are stored separately as youtube_data_reads."""
    return usage_today(con, "youtube_data")


def can_spend_data(con, units: int, limit: int = DATA_QUOTA_LIMIT) -> bool:
    """False if a previous call already got quotaExceeded today, or if used + units would pass the 10 000 cap."""
    if units <= 0:
        return True
    if usage_today(con, DATA_QUOTA_BLOCKED_API) > 0:
        return False
    return data_units_today(con) + units <= limit


def mark_data_quota_blocked(con) -> None:
    if usage_today(con, DATA_QUOTA_BLOCKED_API) == 0:
        add_usage(con, DATA_QUOTA_BLOCKED_API, 1)
