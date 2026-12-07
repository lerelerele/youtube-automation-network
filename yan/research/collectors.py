"""Research collectors. Each turns one source into Signals. All are free unless noted.

| collector       | cost | key needed            | what it gives                                     |
|-----------------|------|-----------------------|---------------------------------------------------|
| last30days      | 0 €  | none (Reddit/HN/GitHub/Polymarket keyless) | 30-day social evidence via mvanhorn/last30days |
| google_trends   | 0 €  | none                  | daily trending searches per country (RSS)         |
| youtube_popular | 0 €  | free YouTube API key  | mostPopular chart per region, 1 unit/call         |
| youtube_search  | 0 €  | free YouTube API key  | niche search, 100 units/call (quota-guarded)      |
| competitors     | 0 €  | none (yt-dlp)         | competitor Shorts ranked by multiple over median  |
| scrapecreators  | PAID | SCRAPECREATORS_API_KEY | TikTok/IG/YT outliers; 100 free credits then paid |
| manual          | 0 €  | none                  | a research JSON written by a human or by Claude    |
| news            | 0 €  | none                  | publisher RSS/Atom feeds of the niche, with facts (research/news.py) |
| hackernews      | 0 €  | none                  | Hacker News front page (English tech)             |
"""
from __future__ import annotations

import importlib.util
import json
import os
import time as time_mod
import shutil
import statistics
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from ..config import ROOT
from .base import Collector, Signal, domain

UA = {"User-Agent": "Mozilla/5.0 (YAN research bot; +https://github.com/)"}


def _get(url, headers=None, timeout=30) -> bytes:
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# --------------------------------------------------------------------------- last30days
class Last30Days(Collector):
    """Runs the last30days engine headless (no agent planner) and keeps raw results.

    Requires a checkout of mvanhorn/last30days-skill (settings.research.last30days_dir).
    LAST30DAYS_ALLOW_ENGINE_PLAN=1 is mandatory for cron: without it the engine refuses to run
    when it detects an agent host (verified: exit 2, 'LAW 7')."""
    name = "last30days"

    def _script(self) -> Path:
        d = Path(self.settings.get("research", {}).get("last30days_dir", "vendor/last30days-skill"))
        d = d if d.is_absolute() else ROOT / d
        return d / "skills" / "last30days" / "scripts" / "last30days.py"

    def available(self):
        if not self._script().exists():
            return False, f"clone mvanhorn/last30days-skill into {self._script().parents[3]}"
        return True, "ok"

    def run_topic(self, topic: str, mock: bool = False) -> dict:
        cfg = self.channel.get("research", "last30days", {}) or {}
        cmd = [sys.executable, str(self._script()), topic, "--emit=json", "--quick",
               "--days", str(cfg.get("days", 30))]
        if cfg.get("search"):
            cmd += ["--search", ",".join(cfg["search"])]
        if mock:
            cmd.append("--mock")
        env = {**os.environ, "LAST30DAYS_ALLOW_ENGINE_PLAN": "1"}
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=600, encoding="utf-8")
        if r.returncode != 0:
            raise RuntimeError(f"last30days rc={r.returncode}: {r.stderr[-800:]}")
        return json.loads(r.stdout)

    def collect(self, mock: bool = False) -> list[Signal]:
        out = []
        for topic in self.channel.get("research", "seed_topics", []):
            data = self.run_topic(topic, mock=mock)
            status = data.get("source_status") or {}
            if not data.get("results") and status and all(v != "ok" for v in status.values()):
                raise RuntimeError(f"last30days ran but every source failed: {status}")
            for it in data.get("results", []):
                out.append(Signal(
                    collector=self.name, topic=topic, title=it.get("title", ""), url=it.get("url", ""),
                    published_at=it.get("published_at", ""), metrics=it.get("engagement", {}),
                    evidence="verified", source_domain=domain(it.get("url", "")),
                    extra={"source": it.get("source"), "relevance": it.get("relevance_score"),
                           "mock": mock, "source_status": data.get("source_status")}))
        return out


# --------------------------------------------------------------------------- Google Trends RSS
class GoogleTrends(Collector):
    name = "google_trends"
    NS = {"ht": "https://trends.google.com/trending/rss"}

    def parse(self, xml_bytes: bytes) -> list[Signal]:
        root = ET.fromstring(xml_bytes)
        out = []
        for item in root.iter("item"):
            title = item.findtext("title", "")
            traffic = item.findtext("ht:approx_traffic", "", self.NS).replace("+", "").replace(",", "")
            try:
                pub = parsedate_to_datetime(item.findtext("pubDate", "")).date().isoformat()
            except (TypeError, ValueError):
                pub = ""
            news = [{"title": n.findtext("ht:news_item_title", "", self.NS),
                     "url": n.findtext("ht:news_item_url", "", self.NS),
                     "source": n.findtext("ht:news_item_source", "", self.NS)}
                    for n in item.findall("ht:news_item", self.NS)]
            url = news[0]["url"] if news else ""
            out.append(Signal(self.name, title, title, url, pub,
                              {"approx_traffic": int(traffic) if traffic.isdigit() else None},
                              evidence="estimate",  # Google publishes a coarse bucket, not a count
                              source_domain=domain(url), extra={"news": news}))
        return out

    def collect(self) -> list[Signal]:
        geo = self.channel.get("research", "geo", "ES")
        return self.parse(_get(f"https://trends.google.com/trending/rss?geo={geo}"))


# --------------------------------------------------------------------------- YouTube Data API
class YouTubeAPI(Collector):
    """Free API key (Google Cloud console). Quota is tracked in api_usage."""
    name = "youtube_api"
    BASE = "https://www.googleapis.com/youtube/v3/"

    def key(self):
        return os.environ.get("YAN_YT_API_KEY", "")

    def available(self):
        return (True, "ok") if self.key() else (False, "set YAN_YT_API_KEY (free)")

    def _cache_path(self) -> Path:
        from ..config import data_dir
        d = data_dir() / "research" / self.channel.slug
        d.mkdir(parents=True, exist_ok=True)
        return d / "youtube_api-cache.json"

    def _cache_hours(self) -> float:
        cfg = self.channel.get("research", "youtube", {}) or {}
        try:
            return float(cfg.get("cache_hours", 24))
        except (TypeError, ValueError):
            return 24.0

    def _call(self, ep, **params):
        from .. import db
        cost = 100 if ep == "search" else 1
        with db.connect() as con:
            if not db.can_spend_data(con, cost):
                raise RuntimeError(f"cuota diaria youtube_data agotada; no se llama {ep}.list")
        params["key"] = self.key()
        data = json.loads(_get(self.BASE + ep + "?" + urllib.parse.urlencode(params)))
        with db.connect() as con:
            db.add_usage(con, "youtube_data", cost)
        return data

    def popular(self, region: str, category: str | None = None, n: int = 50) -> list[Signal]:
        p = dict(part="snippet,statistics,contentDetails", chart="mostPopular", regionCode=region,
                 maxResults=min(n, 50))
        if category:
            p["videoCategoryId"] = category
        return [self._sig(v, "mostPopular:" + region) for v in self._call("videos", **p).get("items", [])]

    def search(self, query: str, days: int = 30, n: int = 25) -> list[Signal]:
        from datetime import timedelta
        after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        res = self._call("search", part="id", q=query, type="video", order="viewCount",
                         publishedAfter=after, maxResults=n,
                         relevanceLanguage=self.channel.language, videoDuration="short")
        ids = ",".join(i["id"]["videoId"] for i in res.get("items", []))
        if not ids:
            return []
        vids = self._call("videos", part="snippet,statistics,contentDetails", id=ids)
        return [self._sig(v, query) for v in vids.get("items", [])]

    def _sig(self, v, topic):
        st = v.get("statistics", {})
        sn = v.get("snippet", {})
        return Signal(self.name, topic, sn.get("title", ""), f"https://youtu.be/{v['id']}",
                      sn.get("publishedAt", "")[:10],
                      {k: int(st[k]) for k in ("viewCount", "likeCount", "commentCount") if k in st},
                      "verified", "youtube.com",
                      {"channel": sn.get("channelTitle"), "channel_id": sn.get("channelId"),
                       "duration": v.get("contentDetails", {}).get("duration")})

    def collect(self) -> list[Signal]:
        cfg = self.channel.get("research", "youtube", {}) or {}
        hours = self._cache_hours()
        path = self._cache_path()
        if hours > 0 and path.exists():
            try:
                cache = json.loads(path.read_text(encoding="utf-8"))
                if time_mod.time() - float(cache.get("at") or 0) <= hours * 3600:
                    return [Signal(**s) for s in cache.get("signals") or []]
            except Exception:
                pass
        out = []
        try:
            if cfg.get("region"):
                out += self.popular(cfg["region"], cfg.get("category"))
            budget = int(cfg.get("max_searches_per_run", 2))
            for q in self.channel.get("research", "seed_topics", [])[:budget]:
                out += self.search(q)
        except RuntimeError as e:
            if "cuota diaria" not in str(e):
                raise
        if hours > 0:
            try:
                path.write_text(json.dumps({"at": time_mod.time(), "signals": [s.to_dict() for s in out]},
                                           ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
        return out


# --------------------------------------------------------------------------- competitors (yt-dlp + swipe.py)
def _swipe_module():
    p = ROOT / "vendor" / "youtube_agent_skill" / "skills" / "yt-viral" / "swipe.py"
    spec = importlib.util.spec_from_file_location("yt_swipe", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Competitors(Collector):
    """Competitor Shorts ranked by multiple over each channel's own median (yt-viral method)."""
    name = "competitors"

    def available(self):
        import importlib.util
        return (True, "ok") if importlib.util.find_spec("yt_dlp") else (False, "pip install yt-dlp")

    def fetch(self, handle: str, n: int = 40) -> list[dict]:
        url = f"https://www.youtube.com/@{handle.lstrip('@')}/shorts"
        r = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "-J", "--playlist-end", str(n), url],
                           capture_output=True, text=True, timeout=300, encoding="utf-8")
        if r.returncode != 0:
            raise RuntimeError(r.stderr[-500:])
        data = json.loads(r.stdout)
        return [{"channel": handle, "title": e.get("title", ""), "views": e.get("view_count") or 0,
                 "url": e.get("url") or f"https://youtu.be/{e.get('id')}", "duration": e.get("duration")}
                for e in data.get("entries", []) if e]

    @staticmethod
    def outliers(rows: list[dict], min_multiple: float = 2.0) -> list[dict]:
        sw = _swipe_module()
        by = {}
        for r in rows:
            by.setdefault(r["channel"], []).append(r)
        out = []
        for ch, vids in by.items():
            views = [v["views"] for v in vids if v["views"]]
            if len(views) < 4:  # same rule as swipe.py: a median of <4 videos means nothing
                continue
            med = statistics.median(views)
            for v in vids:
                mult = v["views"] / med if med else 0
                if mult >= min_multiple:
                    out.append({**v, "median": med, "multiple": round(mult, 2), "formula": sw.classify(v["title"])})
        return sorted(out, key=lambda x: -x["multiple"])

    def collect(self) -> list[Signal]:
        rows = []
        for h in self.channel.get("research", "competitors", []):
            rows += self.fetch(h)
        return [Signal(self.name, o["title"], o["title"], o["url"], "",
                       {"views": o["views"], "channel_median": o["median"], "multiple": o["multiple"]},
                       "estimate", "youtube.com", {"formula": o["formula"], "channel": o["channel"]})
                for o in self.outliers(rows)]


# --------------------------------------------------------------------------- ScrapeCreators (paid, off by default)
class ScrapeCreators(Collector):
    """Paid API: 100 free signup credits, then credit packs. Disabled unless
    settings.research.scrapecreators_max_credits_per_run > 0 AND a key is set."""
    name = "scrapecreators"

    def available(self):
        if not os.environ.get("SCRAPECREATORS_API_KEY"):
            return False, "no SCRAPECREATORS_API_KEY (paid service; optional)"
        if int(self.settings.get("research", {}).get("scrapecreators_max_credits_per_run", 0)) <= 0:
            return False, "credit budget is 0 (set scrapecreators_max_credits_per_run to enable spending)"
        return True, "ok"

    def collect(self) -> list[Signal]:
        budget = int(self.settings["research"]["scrapecreators_max_credits_per_run"])
        rows = []
        for h in self.channel.get("research", "competitors", [])[:budget]:
            d = json.loads(_get(f"https://api.scrapecreators.com/v1/youtube/channel/shorts?handle={h}",
                                {"x-api-key": os.environ["SCRAPECREATORS_API_KEY"]}))
            for s in d.get("shorts", d.get("items", [])):
                rows.append({"channel": h, "title": s.get("title", ""), "url": s.get("url", ""),
                             "views": int(s.get("viewCountInt") or s.get("viewCount") or 0), "duration": None})
        return [Signal(self.name, o["title"], o["title"], o["url"], "",
                       {"views": o["views"], "channel_median": o["median"], "multiple": o["multiple"]},
                       "estimate", "youtube.com", {"formula": o["formula"]})
                for o in Competitors.outliers(rows)]


# --------------------------------------------------------------------------- manual research file
class Manual(Collector):
    """A research JSON written by a person or by Claude with web search. Same schema as Signals,
    plus 'topic' and 'angle'. Every claim must carry a URL."""
    name = "manual"

    def __init__(self, channel, settings, path: Path):
        super().__init__(channel, settings)
        self.path = Path(path)

    def collect(self) -> list[Signal]:
        d = json.loads(self.path.read_text(encoding="utf-8"))
        return [Signal(collector=s.get("collector", "manual"), topic=d["topic"], title=s["title"],
                       url=s.get("url", ""), published_at=s.get("published_at", ""),
                       metrics=s.get("metrics", {}), evidence=s.get("evidence", "verified"),
                       source_domain=domain(s.get("url", "")), extra={"claims": s.get("claims", [])})
                for s in d["signals"]]


from .news import HackerNews, News  # noqa: E402  (free, keyless niche news)

from .evergreen import Evergreen  # noqa: E402
from .outliers import Outliers  # noqa: E402

REGISTRY = {"evergreen": Evergreen, "outliers": Outliers, "news": News, "hackernews": HackerNews, "last30days": Last30Days, "google_trends": GoogleTrends,
            "youtube_api": YouTubeAPI, "competitors": Competitors, "scrapecreators": ScrapeCreators}
