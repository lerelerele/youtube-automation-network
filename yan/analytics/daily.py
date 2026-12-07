"""Daily, read-only Analytics sync for the learning weights (02-12-2026, owner: «Activar el aprendizaje con Analytics»).

    .venv\\Scripts\\pythonw.exe -m yan.analytics.daily     # tarea programada YAN-analytics, una vez al día

Only reads YouTube: Data API videos.list (1 unit per 50 videos), Analytics reports.query (views, watch time,
average view duration and percentage, retention curve) and the Reporting API job list. It never creates a
reporting job (init_reporting_job=False) and never touches a video. CTR and impressions are not asked for
(reports.query answers 400 for them on this channel); the learner uses views + retention instead.
Analytics lags 2-3 days: today's numbers are partial, which is why [analytics] min_age_days ignores new videos.
Result: data/logs/analytics-YYYYMMDD.log (no keys or tokens are written).
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime

from ..config import data_dir, settings


def main() -> int:
    st = settings()
    an = st.get("analytics") or {}
    logs = data_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    path = logs / f"analytics-{datetime.now():%Y%m%d}.log"
    with open(path, "a", encoding="utf-8") as fh:
        def w(msg):
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
        if not an.get("enabled"):
            w("analytics desactivado en settings.toml: no sincronizo")
            return 0
        logging.basicConfig(level=logging.WARNING)
        try:
            from .sync import sync
            res = sync(days=int(an.get("sync_days", 28)), init_reporting_job=False)
        except Exception as e:                       # never a traceback with secrets: type + message only
            w(f"sync falló: {type(e).__name__}: {str(e)[:400]}")
            return 1
        brief = {k: res.get(k) for k in ("synced_day", "candidates", "privacy_counts", "updated_meta")}
        brief["data_api"] = {k: (res.get("data_api") or {}).get(k) for k in ("ok", "calls", "error")}
        brief["analytics_api"] = {k: (res.get("analytics_api") or {}).get(k)
                                  for k in ("ok", "calls", "synced_videos", "metric_rows_saved", "retention_curves_saved", "error")}
        brief["reporting_api"] = {k: (res.get("reporting_api") or {}).get(k) for k in ("ok", "imported_rows", "note", "error")}
        brief["warnings"] = res.get("warnings")
        w("sync: " + json.dumps(brief, ensure_ascii=False))
        try:
            from .learner import analytics_hook_adjust, analytics_topic_adjust, cfg
            c = cfg(st)
            w(f"aprendizaje activo={c['enabled']} topic_weight={c['topic_weight']} hook_weight={c['hook_weight']} "
              f"ejemplo tema: {analytics_topic_adjust('motor-es', 'Tank 300 llega a España', st=st)} "
              f"ejemplo gancho: {analytics_hook_adjust('The Question', '¿Por qué?', channel_slug='motor-es', st=st)}")
        except Exception as e:
            w(f"aprendizaje: {type(e).__name__}: {str(e)[:300]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
