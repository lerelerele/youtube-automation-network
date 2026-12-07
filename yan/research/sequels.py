"""Second parts of the channel's own hits (06-12-2026, dueño: «repite lo que ya ha funcionado haciendo segundas partes»).

A hit = one of this channel's uploads with at least `min_views` and `ratio` times the channel's median views.
A second part is only queued when there is something NEW to tell: fresh news (last `fresh_days`) about the
hit's subject. Without fresh facts there is no second part (no rehash of the same facts: the variety gate
would hold it anyway). The opportunity is inserted as 'new' with a high score, so pipeline.select takes it next.

    channel.toml  [sequels]  enabled = true, min_views = 300, ratio = 5, max_age_days = 45, fresh_days = 14,
                             per_run = 2, score = 92
    python -m yan secuelas -c games-es [--n 3] [--dry]      (the factory also calls queue() after research)
"""
from __future__ import annotations

import json
import logging
import re
import statistics
import time
import urllib.parse
from pathlib import Path

from .. import db
from ..config import data_dir
from .base import domain, fingerprint, normalize

log = logging.getLogger(__name__)
DEFAULTS = {"enabled": False, "min_views": 300, "ratio": 5.0, "max_age_days": 45, "fresh_days": 14, "per_run": 2,
            "score": 92, "max_parts": 3}
STOP = set("""el la los las un una de del en y o que por para con como qué cómo por qué su sus se es al lo te tu
más ya este esta 2026 2027 vs""".split())


def cfg(channel) -> dict:
    return {**DEFAULTS, **(channel.cfg.get("sequels") or {})}


def _done_file() -> Path:
    return data_dir() / "sequels.json"


def _done() -> dict:
    f = _done_file()
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def hits(channel, c: dict) -> list[dict]:
    """This channel's videos that clearly outperformed it, best first (parts already queued counted)."""
    since = time.time() - float(c["max_age_days"]) * 86400
    with db.connect() as con:
        rows = [dict(r) for r in con.execute(
            "SELECT youtube_id, video_id, title, views, published_at FROM yt_videos WHERE channel=? AND views IS NOT NULL",
            (channel.slug,))]
    if len(rows) < 5:
        return []
    med = statistics.median(r["views"] for r in rows) or 1
    done = _done()
    out = []
    for r in rows:
        pub = r.get("published_at") or 0
        if isinstance(pub, str):
            try:
                from datetime import datetime
                pub = datetime.fromisoformat(pub.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pub = 0
        if pub and pub < since:
            continue
        if r["views"] >= c["min_views"] and r["views"] >= c["ratio"] * med \
                and len(done.get(r["youtube_id"], [])) < int(c["max_parts"]) - 1:
            out.append({**r, "median": med})
    return sorted(out, key=lambda r: -r["views"])


def subject(title: str) -> str:
    """Search words of a title: «Vicki en GTA 6: Trucos» -> «Vicki GTA 6 Trucos»."""
    t = re.sub(r"#\S+", " ", title)
    words = [w for w in re.findall(r"[\wáéíóúñü]+", t, re.I) if w.lower() not in STOP]
    return " ".join(words[:6])


def fresh_news(query: str, days: int, fetch=None) -> list[dict]:
    """Bing News RSS (free, no key): [{title, url, published, text}] of the last `days`, direct article URLs."""
    from .news import _days_old, _get, parse_feed
    fetch = fetch or _get
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": query, "format": "rss", "setlang": "es",
                                                                         "cc": "ES"})
    try:
        items = parse_feed(fetch(url))
    except Exception as e:
        log.warning("secuelas: búsqueda de noticias falló (%s): %s", query, str(e)[:150])
        return []
    out = []
    for it in items:
        q = urllib.parse.parse_qs(urllib.parse.urlparse(it["url"]).query)
        real = (q.get("url") or [it["url"]])[0]
        age = _days_old(it.get("published") or "")
        if real.startswith("http") and (age is None or age <= days):
            out.append({**it, "url": real})
    return out


def opportunity_for(channel, hit: dict, c: dict, news: list[dict]) -> dict:
    from .news import enrich, facts_from_text
    part = len(_done().get(hit["youtube_id"], [])) + 2
    sigs = [{"collector": "sequels", "topic": n["title"], "title": n["title"], "url": n["url"],
             "published_at": n.get("published", ""), "metrics": {}, "evidence": "verified",
             "source_domain": domain(n["url"]),
             "extra": {"claims": facts_from_text(n["text"]) if n.get("text") else [],
                       "sequel": {"parent_title": hit["title"], "parent_youtube_id": hit["youtube_id"],
                                  "parent_views": hit["views"], "part": part}}} for n in news[:4]]
    try:
        sigs, _ = enrich(sigs, max_pages=3, want=3)
    except Exception as e:
        log.warning("secuelas: no pude leer los artículos: %s", str(e)[:150])
    topic = f"{subject(hit['title'])} (parte {part}): {news[0]['title'][:90]}"
    return {"topic": topic, "angle": f"Segunda parte de «{hit['title']}» con lo nuevo", "sources": sigs,
            "part": part}


def queue(channel, n: int | None = None, dry: bool = False, force: bool = False) -> list[dict]:
    c = cfg(channel)
    if not (c["enabled"] or force or dry or n):
        return []
    want = int(n or c["per_run"])
    out = []
    for hit in hits(channel, c):
        if len(out) >= want:
            break
        news = fresh_news(subject(hit["title"]), int(c["fresh_days"]))
        if not news:
            log.info("secuelas: «%s» sin novedades recientes, no hay segunda parte", hit["title"])
            continue
        o = opportunity_for(channel, hit, c, news)
        claims = sum(len((s.get("extra") or {}).get("claims") or []) for s in o["sources"])
        if claims < 3:
            log.info("secuelas: «%s» con pocos datos nuevos (%d), no hay segunda parte", hit["title"], claims)
            continue
        row = {"views": hit["views"], "parent": hit["title"][:50], "topic": o["topic"], "part": o["part"]}
        if not dry:
            fp = fingerprint(o["topic"])
            with db.connect() as con:
                con.execute("INSERT OR IGNORE INTO opportunities(channel,topic,angle,score,factors,sources,fingerprint,"
                            "status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                            (channel.slug, o["topic"], o["angle"], float(c["score"]),
                             db.j({"score": c["score"], "sequel_of": hit["youtube_id"], "part": o["part"]}),
                             db.j(o["sources"]), fp, "new", db.now()))
            d = _done()
            d.setdefault(hit["youtube_id"], []).append(o["topic"])
            _done_file().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        out.append(row)
    return out


SEQUEL_ADDENDUM = (
    "\nSECOND PART: this video is part {part} of «{parent}», one of the channel's most watched videos. Open by "
    "saying so in a few words (e.g. «Segunda parte de lo de…» / «Vuelve…») so returning viewers recognise it, then "
    "tell ONLY what is new in the evidence. Title: keep the subject of «{parent}» recognisable and add «(Parte {part})» "
    "or «2ª parte» at the end.")


def sequel_info(signals) -> dict | None:
    for x in signals or []:
        sq = (x.get("extra") or {}).get("sequel")
        if sq:
            return sq
    return None


def sequel_addendum(signals) -> str:
    sq = sequel_info(signals)
    return SEQUEL_ADDENDUM.format(part=sq["part"], parent=sq["parent_title"][:80]) if sq else ""
