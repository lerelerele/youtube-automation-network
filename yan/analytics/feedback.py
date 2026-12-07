"""What the owner and the audience say about the videos, turned into score adjustments.

1. Folders (no extra work for the owner): after export the owner moves each video in listos/<canal>/
   to "Publicados" (published) or to a rejection folder. [feedback] reject_folders lists the folders
   that mean "I do not want this topic" (default "Publicidad o política"); any other folder, such as
   "Voz robótica", is ignored: it says nothing about the topic.
2. YouTube (free API key, no OAuth): public views/likes/comments of every upload of the owner's
   channel ([feedback] youtube_channel = "@handle"), matched to our videos by title.

learned_adjust() uses both when a topic is scored:
- a topic close to one the owner rejected (same channel) is rejected;
- words that keep showing up in rejected topics and almost never in published ones are rejected in
  every channel (they are usually politics or advertising), unless they are one of the channel's
  own niche keywords;
- with enough published videos with views in the channel, the topic gets up to +-10 points from
  how the most similar published topics did (views percentile of their k nearest neighbours).
Everything is explained in the score's "why", with n, so a thin sample is visible as such.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.parse
from collections import Counter
from pathlib import Path

from .. import db
from ..config import data_dir, settings
from ..research.base import jaccard, normalize

log = logging.getLogger("yan.feedback")

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
  video_id TEXT PRIMARY KEY, channel TEXT NOT NULL, label TEXT, folder TEXT, topic TEXT, title TEXT,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS yt_videos (
  youtube_id TEXT PRIMARY KEY, video_id TEXT, channel TEXT, title TEXT, published_at TEXT,
  views INTEGER, likes INTEGER, comments INTEGER, fetched_at REAL
);
"""
DEFAULTS = {"reject_folders": ["Publicidad o política"], "published_prefix": "publicad", "youtube_channel": "",
            "max_pages": 10, "fetch_every_hours": 6, "reject_similarity": 0.5, "word_min_rejected": 3,
            "word_max_published_share": 0.2, "min_with_views": 8, "min_age_days": 2, "neighbours": 5,
            "max_points": 10}
_WORD_STOP = set("""ahora tras sobre entre hasta desde cuando donde quien quienes cual cuales todo todos toda
todas nuevo nueva nuevos nuevas años año dias día hace puede pueden tiene tienen este esta estos estas
ese esa eso esos esas muy menos solo sólo ser son era fue han hay asi así porque pero""".split())


def cfg(st: dict | None = None) -> dict:
    st = st if st is not None else settings()
    return {**DEFAULTS, **(st.get("feedback") or {})}


def _ensure(con):
    con.executescript(SCHEMA)


def _run_info(channel: str, video_id: str) -> tuple[str, str]:
    run = data_dir() / "runs" / channel / video_id
    topic = title = ""
    try:
        topic = json.loads((run / "opportunity.json").read_text(encoding="utf-8")).get("topic", "")
    except (OSError, ValueError):
        pass
    try:
        title = json.loads((run / "seo.json").read_text(encoding="utf-8")).get("title", "")
    except (OSError, ValueError):
        pass
    return topic, title


# --------------------------------------------------------------------------- 1. folders
def scan_folders(st: dict | None = None) -> Counter:
    """Label every exported video by the folder the owner moved it to. Returns counts per label."""
    from ..export import export_root
    st = st if st is not None else settings()
    c = cfg(st)
    root = export_root(st)
    reject = {f.lower() for f in c["reject_folders"]}
    where: dict[str, Path] = {}
    if root.exists():
        for p in root.rglob("*.mp4"):
            where.setdefault(p.name.lower(), p)
    counts: Counter = Counter()
    with db.connect() as con:
        _ensure(con)
        for r in con.execute("SELECT video_id, channel, path FROM exports").fetchall():
            p = where.get(Path(r["path"] or "").name.lower())
            if p is None:
                label, folder = "missing", ""                       # deleted or renamed by the owner
            else:
                rel = p.parent.relative_to(root).parts
                folder = rel[-1] if len(rel) > 1 else ""
                if not folder:
                    label = "pending"
                elif folder.lower().startswith(c["published_prefix"]):
                    label = "published"
                elif folder.lower() in reject:
                    label = "rejected"
                else:
                    label = "ignored"
            topic, title = _run_info(r["channel"], r["video_id"])
            con.execute("INSERT INTO feedback(video_id,channel,label,folder,topic,title,updated_at) VALUES(?,?,?,?,?,?,?) "
                        "ON CONFLICT(video_id) DO UPDATE SET label=excluded.label, folder=excluded.folder, "
                        "topic=excluded.topic, title=excluded.title, updated_at=excluded.updated_at",
                        (r["video_id"], r["channel"], label, folder, topic, title, db.now()))
            counts[label] += 1
    return counts


# --------------------------------------------------------------------------- 2. YouTube public stats
def _get_json(url: str, timeout: int = 25) -> dict:
    from ..research.news import _get
    return json.loads(_get(url, timeout=timeout))


def fetch_youtube(st: dict | None = None, get=None) -> dict:
    """Views/likes/comments of the owner's uploads, matched to our videos by title. ~1 quota unit per
    50 videos. Needs YAN_YT_API_KEY and [feedback] youtube_channel."""
    c = cfg(st)
    handle, key = (c["youtube_channel"] or "").strip(), os.environ.get("YAN_YT_API_KEY", "")
    if not handle:
        return {"ok": False, "reason": "falta [feedback] youtube_channel = \"@tucanal\" en settings.toml"}
    if not key:
        return {"ok": False, "reason": "falta YAN_YT_API_KEY"}
    # channels.list + playlistItems + videos.list (1 unit each); do not start if the 10 000 pool is gone
    with db.connect() as con:
        if not db.can_spend_data(con, 1):
            return {"ok": False, "reason": "skipped: cuota diaria youtube_data agotada"}
    get = get or _get_json
    base = "https://www.googleapis.com/youtube/v3/"
    units = 0

    def call(ep, **params):
        nonlocal units
        units += 1
        return get(base + ep + "?" + urllib.parse.urlencode({**params, "key": key}))

    q = {"id": handle} if handle.startswith("UC") else {"forHandle": handle if handle.startswith("@") else "@" + handle}
    ch = call("channels", part="contentDetails", **q).get("items") or []
    if not ch:
        return {"ok": False, "reason": f"YouTube no encuentra el canal {handle}"}
    uploads = ch[0]["contentDetails"]["relatedPlaylists"]["uploads"]
    items, token = [], None
    for _ in range(int(c["max_pages"])):
        page = call("playlistItems", part="snippet", playlistId=uploads, maxResults=50, **({"pageToken": token} if token else {}))
        items += [(i["snippet"]["resourceId"]["videoId"], i["snippet"]["title"], i["snippet"].get("publishedAt", ""))
                  for i in page.get("items", [])]
        token = page.get("nextPageToken")
        if not token:
            break
    stats = {}
    for i in range(0, len(items), 50):
        for v in call("videos", part="statistics", id=",".join(x[0] for x in items[i:i + 50])).get("items", []):
            stats[v["id"]] = v.get("statistics", {})
    with db.connect() as con:
        _ensure(con)
        db.add_usage(con, "youtube_data", units)
        ours = [dict(r) for r in con.execute("SELECT video_id, channel, topic, title, label FROM feedback")]
        taken, matched = set(), 0
        for yid, ytitle, pub in items:
            bare = re.sub(r"#\w+", " ", ytitle).strip()      # hashtags added when uploading
            best, bs = None, 0.0
            for o in ours:
                s = max(jaccard(bare, o["title"] or ""), jaccard(bare, o["topic"] or ""))
                if normalize(bare) in (normalize(o["title"] or ""), normalize(o["topic"] or "")):
                    s = 1.0                                   # exact: also a second upload of the same video
                elif o["video_id"] in taken:
                    continue
                if s > bs:
                    best, bs = o, s
            vid = best["video_id"] if best and bs >= 0.6 else None
            if vid:
                taken.add(vid)
                matched += 1
            s = stats.get(yid, {})
            con.execute("INSERT INTO yt_videos(youtube_id,video_id,channel,title,published_at,views,likes,comments,fetched_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(youtube_id) DO UPDATE SET video_id=excluded.video_id, "
                        "channel=excluded.channel, title=excluded.title, views=excluded.views, likes=excluded.likes, "
                        "comments=excluded.comments, fetched_at=excluded.fetched_at",
                        (yid, vid, best["channel"] if vid else None, ytitle, pub[:10], int(s.get("viewCount", 0)),
                         int(s.get("likeCount", 0)), int(s.get("commentCount", 0)), db.now()))
    return {"ok": True, "uploads": len(items), "matched": matched, "units": units}


def refresh(st: dict | None = None, force: bool = False) -> dict:
    """Folders every call (cheap); YouTube at most every fetch_every_hours."""
    st = st if st is not None else settings()
    out = {"folders": dict(scan_folders(st))}
    c = cfg(st)
    stamp = data_dir() / "feedback_fetch.txt"
    last = float(stamp.read_text()) if stamp.exists() else 0.0
    if force or time.time() - last > float(c["fetch_every_hours"]) * 3600:
        try:
            out["youtube"] = fetch_youtube(st)
        except Exception as e:                 # network/quota: try again next time
            out["youtube"] = {"ok": False, "reason": f"{type(e).__name__}: {e}"[:200]}
        if out["youtube"].get("ok"):
            stamp.write_text(str(time.time()))
    return out


# --------------------------------------------------------------------------- model
def _model(con, c: dict) -> dict:
    rows = [dict(r) for r in con.execute("SELECT channel, label, topic, title FROM feedback WHERE label IN ('published','rejected')")]
    rej_words: dict[str, Counter] = {}
    pub_words: dict[str, Counter] = {}
    for r in rows:
        words = {w for w in normalize(r["topic"] or "") if len(w) >= 4 and w not in _WORD_STOP and not w.isdigit()}
        (rej_words if r["label"] == "rejected" else pub_words).setdefault(r["channel"], Counter()).update(words)
    bad = {}                                   # per channel: what you reject in tech says nothing about science
    for ch, rc in rej_words.items():
        pc = pub_words.get(ch, Counter())
        bad[ch] = {w for w, n in rc.items()
                   if n >= int(c["word_min_rejected"]) and pc[w] <= float(c["word_max_published_share"]) * (n + pc[w])}
    age_cut = time.strftime("%Y-%m-%d", time.localtime(time.time() - float(c["min_age_days"]) * 86400))
    views = [dict(r) for r in con.execute(
        "SELECT y.channel, y.views, f.topic FROM yt_videos y JOIN feedback f ON f.video_id=y.video_id "
        "WHERE y.video_id IS NOT NULL AND y.published_at<=?", (age_cut,))]
    return {"rejected": [r for r in rows if r["label"] == "rejected"], "bad_words": bad, "views": views,
            "rej_counts": rej_words, "pub_counts": pub_words}


def learned_adjust(channel_slug: str, topic: str, channel_cfg: dict, st: dict | None = None,
                   model: dict | None = None) -> dict:
    """{'points': float, 'reject': bool, 'why': str, 'evidence': 'verified'|'hypothesis'}"""
    c = cfg(st)
    if model is None:
        with db.connect() as con:
            _ensure(con)
            model = _model(con, c)
    toks = set(normalize(topic))
    sim = max(((jaccard(topic, r["topic"] or ""), r["topic"]) for r in model["rejected"] if r["channel"] == channel_slug),
              default=(0.0, ""))
    if sim[0] >= float(c["reject_similarity"]):
        return {"points": 0.0, "reject": True, "evidence": "verified",
                "why": f"se parece ({sim[0]:.2f}) a un tema que descartaste: {sim[1][:80]}"}
    own = {w for k in channel_cfg.get("research", {}).get("keywords", []) for w in normalize(k)}
    hit = sorted((toks & model["bad_words"].get(channel_slug, set())) - own)
    if hit:
        rc, pc = model["rej_counts"].get(channel_slug, Counter()), model["pub_counts"].get(channel_slug, Counter())
        info = ", ".join(f"{w} ({rc[w]} descartados/{pc[w]} publicados)" for w in hit[:3])
        return {"points": 0.0, "reject": True, "evidence": "verified", "why": f"palabras que sueles descartar: {info}"}
    mine = [v for v in model["views"] if v["channel"] == channel_slug]
    if len(mine) < int(c["min_with_views"]):
        return {"points": 0.0, "reject": False, "evidence": "hypothesis",
                "why": f"aún pocos vídeos con visitas en este canal ({len(mine)}/{c['min_with_views']})"}
    ranked = sorted(v["views"] for v in mine)
    near = sorted(((jaccard(topic, v["topic"] or ""), v["views"]) for v in mine), reverse=True)[:int(c["neighbours"])]
    near = [n for n in near if n[0] > 0.05]
    if not near:
        return {"points": 0.0, "reject": False, "evidence": "hypothesis",
                "why": f"ningún vídeo publicado parecido ({len(mine)} con visitas)"}
    pct = sum(sum(1 for x in ranked if x < v) / len(ranked) for _, v in near) / len(near)
    pts = round((pct - 0.5) * 2 * float(c["max_points"]), 1)
    return {"points": pts, "reject": False, "evidence": "verified",
            "why": f"los {len(near)} publicados más parecidos están en el percentil {pct*100:.0f} de visitas "
                   f"del canal (n={len(mine)})"}


def load_model(st: dict | None = None) -> dict:
    c = cfg(st)
    with db.connect() as con:
        _ensure(con)
        return _model(con, c)


def report(st: dict | None = None) -> str:
    c = cfg(st)
    with db.connect() as con:
        _ensure(con)
        m = _model(con, c)
        lab = con.execute("SELECT channel, label, COUNT(*) n FROM feedback GROUP BY channel, label ORDER BY channel").fetchall()
        yt = con.execute("SELECT channel, COUNT(*) n, SUM(views) v, MAX(views) mx FROM yt_videos "
                         "WHERE video_id IS NOT NULL GROUP BY channel").fetchall()
        unmatched = con.execute("SELECT COUNT(*) FROM yt_videos WHERE video_id IS NULL").fetchone()[0]
        top = con.execute("SELECT y.channel, y.views, y.title FROM yt_videos y WHERE y.video_id IS NOT NULL "
                          "ORDER BY y.views DESC LIMIT 5").fetchall()
    out = ["Carpetas:"]
    per: dict = {}
    for r in lab:
        per.setdefault(r["channel"], []).append(f"{r['label']} {r['n']}")
    out += [f"  {ch}: " + ", ".join(v) for ch, v in per.items()]
    from ..config import load_channel
    for ch, words in sorted(m["bad_words"].items()):
        try:
            own = {w for k in load_channel(ch).cfg.get("research", {}).get("keywords", []) for w in normalize(k)}
        except Exception:
            own = set()
        live = sorted(words - own)
        out.append(f"Palabras que {ch} rechaza solo: " + (", ".join(live) or "ninguna todavía")
                   + (f" (no se aplican por ser del nicho: {', '.join(sorted(words & own))})" if words & own else ""))
    out.append("YouTube:" + ("" if yt else " sin datos (configura [feedback] youtube_channel)"))
    out += [f"  {r['channel']}: {r['n']} vídeos, {r['v']} visitas, máximo {r['mx']}" for r in yt]
    if yt:
        out.append(f"  subidas sin emparejar con un vídeo de YAN: {unmatched}")
        out += [f"  top: {r['views']:>7} · {r['channel']} · {r['title'][:70]}" for r in top]
    return "\n".join(out)
