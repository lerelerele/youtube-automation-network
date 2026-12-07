"""06-12-2026 (el dueño): «noticias musicales en Shorts y que cuando termine el Short sugiera una de mis canciones».

Each Short of a channel with `[promo] enabled = true` ends (after the closing question and the subscribe line,
if any) with one short spoken line that suggests one of el dueño's songs, a big card with its title, and the link
at the top of the description and of the pinned comment.

Songs rotate by weight: the one with the fewest suggestions per unit of weight goes next (state in
data/promo_songs.json, per channel), so the best song can be suggested more often without repeating it.

    [promo]
    enabled = true
    say = "Y si te gusta la música, escucha «{title}», una canción mía: la tienes en mi canal."
    big = "ESCUCHA «{TITLE}»"
    link_line = "🎵 Escucha «{title}» del dueño: {url}"
    songs = [ { title = "We are infinite", id = "rdML0wLUWRo", weight = 3 }, ... ]
"""
from __future__ import annotations

import json
import logging
import os

from ..config import data_dir

log = logging.getLogger(__name__)
DEFAULTS = {
    "enabled": False,
    "say": "Y si te gusta la música, escucha «{title}», una canción mía: la tienes en mi canal.",
    "big": "ESCUCHA «{TITLE}»",
    "link_line": "🎵 Escucha «{title}»: {url}",
    "songs": [],
}


def cfg(channel) -> dict:
    try:
        return {**DEFAULTS, **(channel.get("promo") or {})}
    except Exception:
        return dict(DEFAULTS)


def _state_path():
    return data_dir() / "promo_songs.json"


def _state() -> dict:
    p = _state_path()
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def url_of(song: dict) -> str:
    return song.get("url") or f"https://youtu.be/{song['id']}"


def pick(channel, advance: bool = True) -> dict | None:
    """Next song for this channel (fewest suggestions per unit of weight; list order breaks ties)."""
    songs = [x for x in cfg(channel)["songs"] if x.get("title") and (x.get("id") or x.get("url"))]
    if not songs:
        return None
    st = _state()
    used = st.get(channel.slug, {})
    song = min(songs, key=lambda x: used.get(x["title"], 0) / max(float(x.get("weight", 1)), 0.1))
    if advance:
        used[song["title"]] = used.get(song["title"], 0) + 1
        st[channel.slug] = used
        p = _state_path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    return song


def apply_promo(s: dict, channel, opp: dict | None = None) -> dict | None:
    """Append the song suggestion as the LAST line of a Short. If it does not fit with a subscribe line, the
    subscribe line goes (the song is what this channel is for). Never fails a script."""
    c = cfg(channel)
    if not c["enabled"] or (channel.get("format") or {}).get("kind", "short") != "short" or s.get("promo_song"):
        return None
    song = pick(channel)
    if not song:
        return None
    title = song["title"]
    if not c.get("spoken", True):      # 06-12 (el dueño: «no es necesario que diga… no me gusta la idea»): link only
        s["promo_song"] = {"title": title, "id": song.get("id"), "url": url_of(song)}
        return s["promo_song"]
    say = c["say"].format(title=title)
    big = c["big"].format(title=title, TITLE=title.upper())
    from .script import WPS
    extra = len(say.split()) / WPS.get(channel.language, 2.7)
    max_s = float((channel.get("format") or {}).get("max_seconds", 58))
    est = float(s.get("estimated_seconds") or 0)
    if est + extra > max_s and s.get("series_cta"):            # drop the subscribe line to make room
        for o in list(s.get("outro") or []):
            if "SUSCR" in (o.get("big") or "").upper():
                s["outro"].remove(o)
                if o.get("say") in (s.get("narration") or []):
                    s["narration"].remove(o["say"])
                est -= len((o.get("say") or "").split()) / WPS.get(channel.language, 2.7)
        s["series_cta_dropped"] = s.pop("series_cta")
    s.setdefault("outro", []).append({"say": say, "big": big})
    s.setdefault("narration", []).append(say)
    s["estimated_seconds"] = round(est + extra, 1)
    s["promo_song"] = {"title": title, "id": song.get("id"), "url": url_of(song)}
    if est + extra > max_s:
        log.info("promo: el Short pasa de %.0f s con la canción (%.1f s)", max_s, est + extra)
    return s["promo_song"]


def link_line(s: dict, channel) -> str:
    """«🎵 Escucha «X»: https://youtu.be/…» for the description and the pinned comment ('' if no promo)."""
    p = s.get("promo_song")
    if not p:
        return ""
    return cfg(channel)["link_line"].format(title=p["title"], url=p["url"])
