"""Per-video YouTube category and topic playlists (04-12-2026, PROPUESTA: code ready, DISABLED).

Off unless settings.toml [publish.organize] enabled = true. Nothing here creates playlists: the ids of the
existing ones go in [publish.organize.playlists] (channel slug -> playlist id) and optional series rules in
[[publish.organize.series]] (pattern + playlist_id).

Cost (YouTube Data API v3 quota table): the category rides on videos.insert at no extra cost;
playlistItems.insert = 50 units per playlist per video; videos.update (backfill only) = 50 units.
A failure is logged and never blocks or undoes an upload.

Category rules (channel.toml category_id stays the default):
  * 25 News & Politics only when the TITLE has a strong politics term (or the description has two).
  * 20 Gaming when a tech/other channel publishes a title that is clearly about games or consoles.
  * otherwise the channel default (games 20, ciencia 28, historia 27, motor 2, naturaleza 15, tech 28).
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger("yan.publish.organize")
INSERT_COST = 50
DEFAULTS = {"enabled": False, "apply_category": True, "add_to_playlists": True, "ceiling": 8000,
            "playlists": {}, "series": []}

POLITICS = re.compile(r"\b(UCO|PSOE|Pedro S[aá]nchez|Feij[oó]o|Vox|Moncloa|Audiencia Nacional|"
                      r"elecciones generales|Ferraz|Ábalos|Cerdán|Koldo)\b", re.I)
POLITICS_DESC = re.compile(r"\b(PSOE|Pedro S[aá]nchez|Congreso|Moncloa|Audiencia Nacional|elecciones|Fiscal[ií]a)\b", re.I)
GAMING = re.compile(r"\b(GTA|Game Pass|PlayStation|PS ?[3-6]|PS Plus|Xbox|Nintendo|Switch 2|Steam|videojuegos?|"
                    r"consolas?|Call of Duty|Rockstar|Warhammer|Cyberpunk|Witcher|Dawn of War|The Game Awards)\b", re.I)


def _series_file() -> list:
    """Series playlists created by scripts/organize_backfill.py (data/organize_series.json)."""
    try:
        import json
        from pathlib import Path
        p = Path(__file__).resolve().parent.parent.parent / "data" / "organize_series.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
    except Exception:
        return []


def cfg(settings: dict | None) -> dict:
    c = {**DEFAULTS, **((settings or {}).get("publish", {}).get("organize", {}) or {})}
    c["series"] = list(c.get("series") or []) + _series_file()
    return c


def category_for(default: str, title: str, description: str = "") -> str:
    strong_title = bool(POLITICS.search(title or ""))
    desc_hits = len({m.lower() for m in POLITICS_DESC.findall(description or "")})
    if strong_title or desc_hits >= 2:
        return "25"
    if str(default) != "20" and GAMING.search(title or ""):
        return "20"
    return str(default)


def playlists_for(c: dict, channel_slug: str, title: str) -> list[str]:
    ids = []
    pl = (c.get("playlists") or {}).get(channel_slug)
    if pl:
        ids.append(pl)
    for rule in c.get("series") or []:
        if rule.get("playlist_id") and re.search(rule.get("pattern", "$^"), title or "", re.I):
            ids.append(rule["playlist_id"])
    return list(dict.fromkeys(ids))


def apply_category(body: dict, settings: dict, seo: dict) -> dict:
    c = cfg(settings)
    if c["enabled"] and c["apply_category"]:
        sn = body["snippet"]
        sn["categoryId"] = category_for(sn.get("categoryId", "28"), seo.get("title", ""), seo.get("description", ""))
    return body


def maybe_add_to_playlists(yt, settings: dict, channel, youtube_id: str, seo: dict) -> str:
    """Returns a status string; never raises."""
    try:
        c = cfg(settings)
        if not (c["enabled"] and c["add_to_playlists"]):
            return "disabled"
        owner = c.get("playlists_owner")   # 07-12-2026: YouTube channel that owns the lists ([publish.organize])
        if owner and channel is not None and channel.get("publish", "channel_id") != owner:
            return "skipped: las listas son de otro canal de YouTube (cada tema tiene ya su canal)"
        ids = playlists_for(c, getattr(channel, "slug", ""), seo.get("title", ""))
        if not ids:
            return "skipped: sin lista configurada"
        from .. import db
        with db.connect() as con:
            used = db.usage_today(con, "youtube_data")
        done = 0
        for pid in ids:
            if used + INSERT_COST > c["ceiling"]:
                return f"skipped: cuota diaria ({used} + {INSERT_COST} > {c['ceiling']}); {done} listas hechas"
            yt.playlistItems().insert(part="snippet", body={"snippet": {
                "playlistId": pid, "resourceId": {"kind": "youtube#video", "videoId": youtube_id}}}).execute()
            used += INSERT_COST
            done += 1
            with db.connect() as con:
                db.add_usage(con, "youtube_data", INSERT_COST)
        return f"added to {done} playlist(s)"
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        log.warning("playlist %s: %s", youtube_id, msg)
        return "failed: " + msg