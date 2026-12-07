"""Script SRT -> official Spanish caption track on YouTube (04-12-2026, dueño: aprobado tras la auditoría de IA).

Why: YouTube only had auto-generated (ASR) tracks, which garble proper names (UCO, Ferraz, Vicki) in exactly
the text that search engines and AI assistants read. The farm already writes captions.srt for every run; this
uploads it right after a NEW video is accepted. captions.insert costs 400 units of the shared 10 000/day pool
(see https://developers.google.com/youtube/v3/determine_quota_cost), so a daily ceiling keeps room for
thumbnails, pinned comments, analytics and reconcile calls. Longs have priority over Shorts (higher ceiling).

A failure here (scope, quota, API error) is logged and NEVER blocks or undoes the upload.
Settings: [publish.captions] in settings.toml. Off unless enabled = true.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

log = logging.getLogger("yan.publish.captions")

SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"
INSERT_COST = 400
DEFAULTS = {
    "enabled": False,
    "name": "Español",
    "ceiling_long": 8000,     # do not insert when today's youtube_data units + 400 would pass this (longs)
    "ceiling_short": 5000,    # same for Shorts: leaves the last part of the pool for longs
}
_TIME = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{3})\s*-->\s*(\d+):(\d\d):(\d\d)[,.](\d{3})")


def cfg(settings: dict | None) -> dict:
    return {**DEFAULTS, **((settings or {}).get("publish", {}).get("captions", {}) or {})}


def _secs(h, m, s, ms) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    cues = []
    for block in re.split(r"\r?\n\s*\r?\n", text.strip().lstrip("\ufeff")):
        lines = [x for x in block.splitlines() if x.strip()]
        for i, line in enumerate(lines):
            m = _TIME.search(line)
            if m:
                body = " ".join(x.strip() for x in lines[i + 1:])
                body = re.sub(r"\s+", " ", body).strip()
                if body:
                    g = m.groups()
                    cues.append((_secs(*g[:4]), _secs(*g[4:]), body))
                break
    return cues


def _stamp(t: float) -> str:
    ms = int(round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def merge_cues(cues, max_chars: int = 84, max_dur: float = 6.5, min_dur: float = 1.2):
    """2-4 word karaoke cues -> readable blocks (<= 2 lines), cut at sentence ends."""
    out, cur = [], None
    for st, en, tx in cues:
        if cur is None:
            cur = [st, en, tx]
            continue
        ended = re.search(r"[.!?…]['\"»)]*$", cur[2]) is not None
        fits = len(cur[2]) + 1 + len(tx) <= max_chars and (en - cur[0]) <= max_dur
        if fits and not (ended and cur[1] - cur[0] >= min_dur):
            cur[1], cur[2] = en, cur[2] + " " + tx
        else:
            out.append(tuple(cur))
            cur = [st, en, tx]
    if cur:
        out.append(tuple(cur))
    return out


def wrap(text: str, width: int = 42) -> str:
    if len(text) <= width:
        return text
    mid = len(text) / 2
    spaces = [i for i, c in enumerate(text) if c == " "]
    if not spaces:
        return text
    cut = min(spaces, key=lambda i: abs(i - mid))
    return text[:cut] + "\n" + text[cut + 1:]


def build_upload_srt(src: Path | str) -> str:
    cues = merge_cues(parse_srt(Path(src).read_text(encoding="utf-8")))
    return "".join(f"{i}\n{_stamp(st)} --> {_stamp(en)}\n{wrap(tx)}\n\n" for i, (st, en, tx) in enumerate(cues, 1))


def plain_text(srt_text: str) -> list[str]:
    """Transcript paragraphs (sentences grouped 4 by 4) for the transcripts site."""
    joined = " ".join(c[2] for c in parse_srt(srt_text))
    joined = re.sub(r"\s+([,.;:!?])", r"\1", re.sub(r"\s+", " ", joined)).strip()
    sentences = [x.strip() for x in re.split(r"(?<=[.!?…])[\"'»)]*\s+", joined) if x.strip()]   # "10.000" stays whole
    return [" ".join(sentences[i:i + 4]) for i in range(0, len(sentences), 4)]


def _alert(text: str) -> None:
    from .youtube import _alert as a
    a("[subtitulos] " + text)


def maybe_upload(yt, creds, settings: dict, channel, youtube_id: str, run_dir: Path | None, kind: str = "short") -> str:
    """Returns a short status string; never raises."""
    try:
        c = cfg(settings)
        if not c["enabled"]:
            return "disabled"
        if run_dir is None:
            return "skipped: sin carpeta de montaje"
        src = Path(run_dir) / "captions.srt"
        if not src.exists():
            return "skipped: no captions.srt"
        scopes = getattr(creds, "scopes", None)
        if scopes and SCOPE not in scopes:
            msg = "falta el permiso youtube.force-ssl en el token; reautoriza con python -m yan youtube-login"
            log.warning("captions: %s", msg)
            return "skipped: " + msg
        from .. import db
        ceiling = c["ceiling_long"] if kind == "long" else c["ceiling_short"]
        with db.connect() as con:
            if db.usage_today(con, "captions_blocked") > 0:
                return "skipped: cuota o permiso agotado hoy"
            used = db.usage_today(con, "youtube_data")
        if used + INSERT_COST > ceiling:
            return f"skipped: cuota diaria ({used} + {INSERT_COST} > {ceiling})"
        out = Path(run_dir) / "captions_upload.srt"
        out.write_text(build_upload_srt(src), encoding="utf-8")
        from googleapiclient.http import MediaFileUpload
        body = {"snippet": {"videoId": youtube_id, "language": getattr(channel, "language", "es") or "es",
                            "name": c["name"], "isDraft": False}}
        yt.captions().insert(part="snippet", body=body,
                             media_body=MediaFileUpload(str(out), mimetype="application/octet-stream")).execute()
        with db.connect() as con:
            db.add_usage(con, "youtube_data", INSERT_COST)
            db.add_usage(con, "captions_uploaded", 1)
        return "uploaded"
    except Exception as e:                     # quota, scope, network: log and move on
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        log.warning("captions %s: %s", youtube_id, msg)
        try:
            from .. import db
            first = False
            with db.connect() as con:
                if db.usage_today(con, "captions_failed") == 0:
                    first = True
                db.add_usage(con, "captions_failed", 1)
                if any(w in msg for w in ("quota", "Quota", "403", "insufficient", "forbidden")):
                    db.add_usage(con, "captions_blocked", 1)
            if first:
                _alert(f"{getattr(channel, 'slug', '?')} {youtube_id}: subtitulos no subidos ({msg}); el video se subio bien")
        except Exception:
            pass
        return "failed: " + msg