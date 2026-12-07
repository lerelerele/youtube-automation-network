"""Official YouTube Data API v3 upload (OAuth 2.0, resumable). No browser automation.

Facts checked on 2026-11-15 (see docs/AUDIT.md for sources):
  * Since 1 June 2026 videos.insert has its own bucket: 100 calls/day/project, 1 unit each.
  * Every video uploaded from an UNVERIFIED API project created after 28 Jul 2020 is locked to
    private until the project passes the YouTube API compliance audit. That is why the default
    privacy here is 'private' and why public publishing needs the audit, not a code change.
Guards: global + per-channel `publish.enabled`, authenticated channel must match channel.toml,
the same file (sha256) is never uploaded twice to a channel, public needs allow_public=true.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import re
import time
from pathlib import Path

from .. import db

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly",
          "https://www.googleapis.com/auth/yt-analytics.readonly",
          "https://www.googleapis.com/auth/youtube.force-ssl"]   # commentThreads.insert (source comments, 20-11-2026)
RETRY_STATUS = {500, 502, 503, 504}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def has_token(channel) -> bool:
    return (channel.secrets_dir / "token.json").exists()


def credentials(channel, interactive: bool = False):
    """Per-channel OAuth. Only `youtube-login` (interactive=True) opens the browser; token.json is then refreshed
    silently. 07-12-2026: background jobs (queue, analytics) never open a browser: without a token they raise."""
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    sec = channel.secrets_dir
    tok = sec / "token.json"
    creds = Credentials.from_authorized_user_file(str(tok), SCOPES) if tok.exists() else None
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        cs = sec / "client_secret.json"
        if not cs.exists():      # 06-12: a channel with its own token folder reuses the shared OAuth client
            from ..config import ROOT, settings
            shared = (settings().get("publish", {}) or {}).get("secrets_dir", "") or "secrets/youtube"
            if (ROOT / shared / "client_secret.json").exists():
                cs = ROOT / shared / "client_secret.json"
        if not cs.exists():
            raise FileNotFoundError(f"{cs} missing: create an OAuth 'Desktop app' client in Google Cloud")
        if not interactive:
            raise PermissionError(f"{channel.slug}: falta iniciar sesión en YouTube "
                                  f"(python -m yan youtube-login -c {channel.slug})")
        creds = InstalledAppFlow.from_client_secrets_file(str(cs), SCOPES).run_local_server(port=0)
    sec.mkdir(parents=True, exist_ok=True)
    tok.write_text(creds.to_json(), encoding="utf-8")
    return creds


def build_body(channel, seo: dict, privacy: str, publish_at: str | None) -> dict:
    pub = channel.get("publish")
    body = {
        "snippet": {"title": seo["title"][:100], "description": seo["description"][:5000],
                    "tags": seo["tags"], "categoryId": str(pub.get("category_id", "28")),
                    "defaultLanguage": channel.language, "defaultAudioLanguage": channel.language},
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(pub.get("made_for_kids", False)),
                   "containsSyntheticMedia": bool(pub.get("contains_synthetic_media", True)),
                   "embeddable": True},
    }
    if publish_at:
        if privacy != "private":
            raise ValueError("publishAt requires privacyStatus=private (YouTube publishes it at that time)")
        body["status"]["publishAt"] = publish_at
    return body


def check_gates(settings: dict, channel, privacy: str):
    if not settings.get("publish", {}).get("enabled", False):
        raise PermissionError("publishing disabled globally (settings.toml [publish].enabled=false)")
    pub = channel.get("publish")
    if not pub.get("enabled", False):
        raise PermissionError(f"publishing disabled for channel {channel.slug}")
    if privacy in ("public", "unlisted") and not pub.get("allow_public", False):
        raise PermissionError("public/unlisted needs publish.allow_public=true (owner authorisation)")


class ReconcileError(RuntimeError):
    """The channel could not be queried to check whether a pending upload already exists. Nothing is uploaded."""


LOCK_STALE_S = 3 * 3600      # an 'uploading' claim older than this (and not found on the channel) may be retaken
RECONCILE_PAGES = 4          # 4 x 50 most recent uploads; enough for any recent crash
RECONCILE_CACHE_HOURS = 24   # reuse the last walk + refresh page 1 (newest 50) instead of 4 pages every time
READS_API = "youtube_data_reads"


def _add_reads(units: int) -> None:
    if units <= 0:
        return
    with db.connect() as con:
        db.add_usage(con, READS_API, units)


def _reconcile_cache_path(uploads_playlist: str) -> Path:
    from ..config import data_dir
    d = data_dir() / "cache" / "yt-reconcile"
    d.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", uploads_playlist)[:80]
    return d / f"{safe}.json"


def _load_reconcile_cache(uploads_playlist: str) -> list[dict] | None:
    path = _reconcile_cache_path(uploads_playlist)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if raw.get("playlist") != uploads_playlist:
        return None
    try:
        age = time.time() - float(raw.get("at") or 0)
    except (TypeError, ValueError):
        return None
    if age > RECONCILE_CACHE_HOURS * 3600:
        return None
    items = raw.get("items")
    return items if isinstance(items, list) else None


def _save_reconcile_cache(uploads_playlist: str, items: list[dict]) -> None:
    try:
        path = _reconcile_cache_path(uploads_playlist)
        path.write_text(json.dumps({"playlist": uploads_playlist, "at": time.time(), "items": items},
                                   ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _match_existing(items: list[dict], title: str, marker: str, since: float | None,
                    known_ids: set[str]) -> str | None:
    want = title[:100]
    for v in items:
        sn = v.get("snippet") or {}
        vid = v.get("id")
        if not vid:
            continue
        if marker in (sn.get("tags") or []):
            return vid
        if vid in known_ids or sn.get("title") != want:
            continue
        if since is None:
            return vid
        try:
            from datetime import datetime
            pub = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00")).timestamp()
        except Exception:
            continue
        if pub >= since - 300:
            return vid
    return None




def marker_for(digest: str) -> str:
    """Tag embedded in every new upload: stable per file, lets a retry find the video YouTube already accepted."""
    return "yan-" + digest[:16]


def _alert(text: str) -> None:
    """Local alert (same log the watchdog uses). Nothing leaves the PC."""
    try:
        from ..config import data_dir
        d = data_dir() / "alerts"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "alertas.log", "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S") + " [publicar] " + text + "\n")
    except Exception:
        pass


def with_marker(body: dict, marker: str) -> dict:
    tags = [t for t in (body["snippet"].get("tags") or []) if t != marker]
    while tags and sum(len(t) + 1 for t in tags) + len(marker) + 1 > 480:
        tags.pop()
    body["snippet"]["tags"] = tags + [marker]
    return body


def find_existing(yt, uploads_playlist: str, title: str, marker: str, since: float | None,
                  known_ids: set[str]) -> str | None:
    """Look in the channel's most recent uploads (owner view, includes private) for the video a crashed run
    may have left: same marker tag, or same title published since the pending record was created.
    Raises on any API error (the caller must then NOT upload).
    When a 24 h cache of the last walk exists, only page 1 (newest 50) is fetched and merged; a crash mid-upload
    always lands on that first page. The rest of the cache is still searched for the marker."""
    cached = _load_reconcile_cache(uploads_playlist)
    pages = 1 if cached else RECONCILE_PAGES
    ids, token, list_calls, video_calls = [], None, 0, 0
    try:
        for _ in range(pages):
            kw = {"playlistId": uploads_playlist, "part": "contentDetails", "maxResults": 50}
            if token:
                kw["pageToken"] = token
            page = yt.playlistItems().list(**kw).execute()
            list_calls += 1
            ids += [i["contentDetails"]["videoId"] for i in page.get("items", [])]
            token = page.get("nextPageToken")
            if not token:
                break
        fresh: list[dict] = []
        for k in range(0, len(ids), 50):
            batch = yt.videos().list(part="snippet", id=",".join(ids[k:k + 50])).execute().get("items", [])
            video_calls += 1
            fresh.extend(batch)
    finally:
        _add_reads(list_calls + video_calls)
    merged: list[dict] = list(fresh)
    seen = {v.get("id") for v in fresh if v.get("id")}
    if cached:
        for v in cached:
            vid = v.get("id")
            if vid and vid not in seen:
                merged.append(v)
                seen.add(vid)
    _save_reconcile_cache(uploads_playlist, merged)
    return _match_existing(merged, title, marker, since, known_ids)


def _claim(con, pid: int, owner: str) -> bool:
    """Atomic per-file lock: only one process moves a record to 'uploading'."""
    t = db.now()
    cur = con.execute(
        "UPDATE publications SET status='uploading', locked_at=?, lock_owner=?, created_at=COALESCE(created_at, ?) "
        "WHERE id=? AND (status IN ('pending','failed') OR (status='uploading' AND COALESCE(locked_at,0) < ?))",
        (t, owner, t, pid, t - LOCK_STALE_S))
    return cur.rowcount == 1


def _wait_for_processing(yt, video_id: str, timeout: int = 600, interval: int = 10) -> str:
    """Short thumbnails are accepted reliably only after YouTube reports processing succeeded."""
    deadline = time.monotonic() + timeout
    status = "unknown"
    while True:
        try:
            response = yt.videos().list(part="processingDetails", id=video_id).execute()
        finally:
            _add_reads(1)
        items = response.get("items") or []
        if not items:
            return "unavailable"
        status = ((items[0].get("processingDetails") or {}).get("processingStatus") or "unknown")
        if status == "succeeded" or status in {"failed", "terminated"}:
            return status
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout" if status == "unknown" else status
        time.sleep(min(interval, remaining))


def upload(settings, channel, video_id: str, video: Path, seo: dict, privacy: str = "private",
           publish_at: str | None = None, dry_run: bool = False, out_dir: Path | None = None) -> dict:
    digest = sha256(video)
    marker = marker_for(digest)
    body = with_marker(build_body(channel, seo, privacy, publish_at), marker)
    from . import organize
    body = organize.apply_category(body, settings, seo)      # no-op unless [publish.organize] enabled
    with db.connect() as con:
        dup = con.execute("SELECT youtube_id, status FROM publications WHERE channel=? AND file_sha256=?",
                          (channel.slug, digest)).fetchone()
        if dup and dup["status"] == "uploaded":
            return {"status": "duplicate", "youtube_id": dup["youtube_id"]}
    if dry_run:
        req = {"dry_run": True, "file": str(video), "sha256": digest, "body": body,
               "quota_bucket": "videos.insert (100/day/project)"}
        if out_dir:
            (out_dir / "upload_request.json").write_text(json.dumps(req, ensure_ascii=False, indent=1), encoding="utf-8")
        return req

    check_gates(settings, channel, privacy)
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id, channel, privacy, publish_at, file_sha256, status, "
                    "created_at, marker) VALUES(?,?,?,?,?,'pending',?,?) ON CONFLICT(channel, file_sha256) DO NOTHING",
                    (video_id, channel.slug, privacy, publish_at, digest, db.now(), marker))
        row = con.execute("SELECT id, status, youtube_id, created_at FROM publications WHERE channel=? AND file_sha256=?",
                          (channel.slug, digest)).fetchone()
    if row["status"] == "uploaded":
        return {"status": "duplicate", "youtube_id": row["youtube_id"]}
    from . import pacing
    ok, why, slot = pacing.admit(settings, row["id"])
    if not ok:                                   # en cola: se sube más tarde (largos primero, luego el más antiguo)
        return {"status": "queued", "reason": why}
    try:
        return _upload_admitted(settings, channel, video_id, video, seo, privacy, publish_at, out_dir, digest, marker, body)
    finally:
        pacing.release(slot)


def _upload_admitted(settings, channel, video_id, video, seo, privacy, publish_at, out_dir, digest, marker, body) -> dict:
    from . import pacing, organize
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload

    creds = credentials(channel)
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    me = yt.channels().list(part="id,snippet,contentDetails", mine=True).execute()["items"][0]
    _add_reads(1)
    want = channel.get("publish", "channel_id")
    if not want or me["id"] != want:
        raise PermissionError(f"OAuth token is for channel {me['id']} ({me['snippet']['title']}), "
                              f"channel.toml expects {want!r}. Refusing to upload to the wrong channel.")
    with db.connect() as con:
        row = con.execute("SELECT id, status, youtube_id, created_at FROM publications WHERE channel=? AND file_sha256=?",
                          (channel.slug, digest)).fetchone()
        known = {r[0] for r in con.execute("SELECT youtube_id FROM publications WHERE channel=? AND youtube_id IS NOT NULL",
                                           (channel.slug,))}
    if row["status"] == "uploaded":
        return {"status": "duplicate", "youtube_id": row["youtube_id"]}

    # 1) Reconcile: a pending/uploading/failed record means an earlier run may have got the video accepted.
    try:
        playlist = me["contentDetails"]["relatedPlaylists"]["uploads"]
        found = find_existing(yt, playlist, seo["title"], marker, row["created_at"], known)
    except Exception as e:
        msg = f"{channel.slug} {video_id}: no se pudo comprobar si ya estaba subido ({type(e).__name__}: {str(e)[:200]}); NO se sube"
        _alert(msg)
        with db.connect() as con:
            con.execute("UPDATE publications SET last_error=? WHERE id=?", ("reconcile: " + msg[:450], row["id"]))
        raise ReconcileError(msg) from e
    if found:
        with db.connect() as con:
            con.execute("UPDATE publications SET status='uploaded', youtube_id=?, uploaded_at=COALESCE(uploaded_at, ?), "
                        "last_error='reconciliado: ya existia en el canal' WHERE id=?", (found, db.now(), row["id"]))
        _alert(f"{channel.slug} {video_id}: ya existia en YouTube como {found}; marcado como subido, no se sube otra vez")
        return {"status": "duplicate", "youtube_id": found, "reconciled": True}

    # 2) Per-file lock.
    owner = f"{os.getpid()}-{time.time():.0f}"
    with db.connect() as con:
        if not _claim(con, row["id"], owner):
            return {"status": "in_progress", "reason": "otro proceso esta subiendo este archivo"}

    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=8 << 20, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp, attempt = None, 0
    while resp is None:
        try:
            _, resp = req.next_chunk()
        except HttpError as e:
            if e.resp.status not in RETRY_STATUS or attempt >= 5:
                quota = pacing.is_quota_error(e)
                chan_limit = pacing.is_channel_limit_error(e)
                with db.connect() as con:
                    con.execute("UPDATE publications SET status=?, attempts=attempts+1, last_error=? "
                                "WHERE channel=? AND file_sha256=?",
                                ("pending" if (quota or chan_limit) else "failed", str(e)[:500], channel.slug, digest))
                if quota:                        # en cola, no fallido; nada más se sube hasta el reinicio del cupo
                    pacing.block_until_reset(str(e)[:200])
                if chan_limit:                   # 07-12: límite de ESE canal; los demás canales siguen subiendo
                    pacing.trip_channel_breaker(str(e)[:200], settings, channel=channel.slug)
                if quota:
                    pacing.bump_interval(settings)
                raise
            attempt += 1
            time.sleep(min(64, 2 ** attempt) + random.random())
    # 3) youtube_id saved at once, before thumbnails or anything else.
    with db.connect() as con:
        con.execute("UPDATE publications SET status='uploaded', youtube_id=?, uploaded_at=?, attempts=attempts+1 "
                    "WHERE channel=? AND file_sha256=?", (resp["id"], db.now(), channel.slug, digest))
        db.add_usage(con, "youtube_insert_calls", 1)
    pacing.clear_channel_breaker(channel.slug)
    pacing.note_success(settings)
    result = {"status": "uploaded", "youtube_id": resp["id"], "privacy": resp["status"]["privacyStatus"]}
    thumb = seo.get("thumbnail")
    if thumb and Path(thumb).exists():
        # Custom thumbnails need a phone-verified channel; a refusal must not undo a good upload.
        # Do not call thumbnails.set once the 10 000-unit Data API pool is gone: a failed call still
        # counts against the quota.
        spend = True
        with db.connect() as con:
            spend = db.can_spend_data(con, 50)
        if not spend:
            result["thumbnail"] = "skipped: cuota diaria"
        else:
            try:
                processing = "succeeded"
                if seo.get("kind") == "short":
                    try:
                        processing = _wait_for_processing(yt, resp["id"])
                    except HttpError:
                        raise                       # handled below (quota bookkeeping included)
                    except Exception as e:      # network/API hiccup while polling: the upload itself is good
                        log.warning("estado de procesamiento de %s no disponible: %s", resp["id"], str(e)[:200])
                        processing = "error"
                if processing != "succeeded":
                    result["thumbnail"] = f"skipped: processing_{processing}"
                else:
                    yt.thumbnails().set(videoId=resp["id"], media_body=MediaFileUpload(thumb, mimetype="image/jpeg")).execute()
                    result["thumbnail"] = "set"
                    with db.connect() as con:
                        db.add_usage(con, "youtube_data", 50)
            except HttpError as e:
                from . import pacing
                if pacing.is_quota_error(e):
                    with db.connect() as con:
                        db.mark_data_quota_blocked(con)
                result["thumbnail"] = f"refused: {str(e)[:200]}"
        if result.get("thumbnail") != "set":
            # The JPG stays in data/runs (and its copy in listos/<canal>/) to upload it by hand in Studio.
            result["thumbnail_file"] = str(thumb)
            log.warning("miniatura de %s sin fijar (%s): súbela en YouTube Studio desde %s",
                        resp["id"], result.get("thumbnail"), thumb)
    # Optional extras after a good upload: each logs its own failure and never blocks or undoes it.
    from . import captions
    result["captions"] = captions.maybe_upload(yt, creds, settings, channel, resp["id"], out_dir,
                                               seo.get("kind", "short"))
    result["playlists"] = organize.maybe_add_to_playlists(yt, settings, channel, resp["id"], seo)
    return result
