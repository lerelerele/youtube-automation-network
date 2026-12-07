"""Outliers: videos of SMALL channels of the niche with far more views than the channel has subscribers.

The idea (Paul, "4 pasos"): when YouTube pushes a small channel's video well beyond its audience, the
topic has demand that the big channels are not covering. Here such videos do not become topics by
themselves (they carry no facts with a source); they RAISE the score of our topics that talk about the
same thing (pipeline.research -> attach()).

Free, no API key: yt-dlp searches YouTube and reads each channel's subscriber count. Results are kept
for `cache_hours` so YouTube is asked once a day per channel, not on every research run.

    channel.toml
        [research]
        collectors = [..., "outliers"]
        [research.outliers]
        queries = [...]            # default: seed_topics
        max_subs = 100000          # "small channel"
        min_views = 5000
        min_multiple = 3.0         # views / subscribers
        cache_hours = 24
"""
from __future__ import annotations

import json
import subprocess
import sys
import time

from ..config import data_dir
from .base import Collector, Signal, normalize


def _ytdlp(args: list[str], timeout: int = 180) -> dict:
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "-J", "--no-warnings", *args],
                       capture_output=True, text=True, timeout=timeout, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "")[-300:])
    return json.loads(r.stdout)


class Outliers(Collector):
    name = "outliers"

    def cfg(self) -> dict:
        c = {"max_subs": 100000, "min_views": 5000, "min_multiple": 3.0, "cache_hours": 24, "per_query": 25,
             "max_channel_lookups": 40}
        c.update(self.channel.get("research", "outliers", {}) or {})
        return c

    def queries(self) -> list[str]:
        return list(self.cfg().get("queries") or self.channel.get("research", "seed_topics", []) or [])

    def available(self):
        import importlib.util
        if not importlib.util.find_spec("yt_dlp"):
            return False, "pip install yt-dlp"
        return (True, "ok") if self.queries() else (False, "add [research.outliers] queries or seed_topics")

    def cache_path(self):
        return data_dir() / "research" / self.channel.slug / "outliers-cache.json"

    def search(self, query: str, n: int) -> list[dict]:
        d = _ytdlp([f"ytsearch{n}:{query}"])
        return [{"id": e.get("id"), "title": e.get("title") or "", "views": e.get("view_count") or 0,
                 "channel_id": e.get("channel_id"), "channel": e.get("channel") or e.get("uploader") or "",
                 "url": e.get("url") or f"https://www.youtube.com/watch?v={e.get('id')}", "query": query}
                for e in d.get("entries", []) if e and e.get("id")]

    def subscribers(self, channel_id: str) -> int | None:
        d = _ytdlp(["--playlist-end", "1", f"https://www.youtube.com/channel/{channel_id}"], timeout=90)
        return d.get("channel_follower_count")

    def pick(self, videos: list[dict], subs: dict) -> list[dict]:
        c, out, seen = self.cfg(), [], set()
        for v in videos:
            if v["id"] in seen:                     # the same video found by several queries
                continue
            seen.add(v["id"])
            s = subs.get(v["channel_id"])
            if s is None or s > c["max_subs"] or v["views"] < c["min_views"]:
                continue
            mult = v["views"] / max(s, 100)
            if mult >= c["min_multiple"]:
                out.append({**v, "subs": s, "multiple": round(mult, 1)})
        return sorted(out, key=lambda x: -x["multiple"])

    def collect(self) -> list[Signal]:
        c, p = self.cfg(), self.cache_path()
        try:
            cache = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        if time.time() - cache.get("at", 0) > c["cache_hours"] * 3600:
            videos, subs, self.status = [], dict(cache.get("subs", {})), []
            for q in self.queries():
                try:
                    videos += self.search(q, int(c["per_query"]))
                    self.status.append({"query": q, "ok": True})
                except Exception as e:
                    self.status.append({"query": q, "ok": False, "reason": str(e)[:160]})
            todo = [ch for ch in dict.fromkeys(v["channel_id"] for v in videos if v["channel_id"]) if ch not in subs]
            for ch in todo[:int(c["max_channel_lookups"])]:
                try:
                    subs[ch] = self.subscribers(ch)
                except Exception:
                    subs[ch] = None
            cache = {"at": time.time(), "outliers": self.pick(videos, subs), "subs": subs}
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        return [Signal(self.name, o["title"], o["title"], o["url"], "",
                       {"views": o["views"], "subs": o["subs"], "multiple": o["multiple"]}, "estimate",
                       "youtube.com", {"boost_only": True, "channel": o["channel"], "query": o.get("query")})
                for o in cache.get("outliers", [])]


def _tokens(text: str) -> set[str]:
    return {t for t in normalize(text) if len(t) >= 4 and not t.isdigit()}


def attach(by_topic: dict, min_shared: int = 2) -> dict:
    """Move boost-only outlier signals onto the topics they talk about (>= 2 shared content words).
    Outliers that match nothing are dropped: they never become topics on their own."""
    boosts = [s for sigs in by_topic.values() for s in sigs if (s.extra or {}).get("boost_only")]
    out = {}
    for topic, sigs in by_topic.items():
        own = [s for s in sigs if not (s.extra or {}).get("boost_only")]
        if not own:
            continue
        words = _tokens(topic + " " + " ".join(s.title for s in own[:5]))
        match = [b for b in boosts if len(words & _tokens(b.title)) >= min_shared]
        out[topic] = own + sorted(match, key=lambda b: -b.metrics.get("multiple", 0))[:3]
    return out
