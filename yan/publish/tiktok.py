"""TikTok Content Posting API: upload Shorts as drafts (inbox), never auto-publish.

Facts checked 2026-11-25 against TikTok for Developers docs (last updated 2026-08-04):
  * Draft/inbox: POST https://open.tiktokapis.com/v2/post/publish/inbox/video/init/
    scope video.upload, source FILE_UPLOAD, then PUT chunks to upload_url.
  * Status: POST https://open.tiktokapis.com/v2/post/publish/status/fetch/
    SEND_TO_USER_INBOX = notification in the creator inbox (the user must open it
    and finish the post in the TikTok app). This module never calls Direct Post
    (/v2/post/publish/video/init/) and never requests the video.publish scope.
  * Chunks: <5 MB must be a single PUT with chunk_size = file size; 5-64 MB may
    be one chunk; >64 MB must be split. Non-final chunks 5-64 MB; last chunk may
    exceed chunk_size up to 128 MB. total_chunk_count = floor(size / chunk_size).
    Sequential PUTs. upload_url is valid for one hour. Init limit 6 req/min;
    status 30 req/min.
  * Desktop Login Kit: https://www.tiktok.com/v2/auth/authorize/ with PKCE;
    code_challenge = SHA256(code_verifier) as hex (not base64url). Token
    exchange/refresh: POST https://open.tiktokapis.com/v2/oauth/token/.
Client key/secret come only from TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET (env).
The user token is stored like YouTube: secrets/tiktok/token.json (git-ignored).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .. import db
from ..config import ROOT, settings

log = logging.getLogger(__name__)

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
INIT_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"
SCOPES = "user.info.basic,video.upload"
DEFAULT_REDIRECT = "http://127.0.0.1:8787/callback/"
MIN_CHUNK = 5 * 1024 * 1024
MAX_CHUNK = 64 * 1024 * 1024
MAX_LAST_CHUNK = 128 * 1024 * 1024
DEFAULT_CHUNK = 10 * 1000 * 1000  # 10_000_000, same as TikTok's media-transfer example
MAX_CHUNKS = 1000
MAX_FILE = 4 * 1024 * 1024 * 1024
CAPTION_MAX = 2200
DROP_HASHTAGS = {"shorts", "youtubeshorts", "ytshorts", "youtube", "short", "youtubeshort"}
DRAFT_OK = {"SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"}
RETRY_STATUS = {500, 502, 503, 504}


class TikTokError(RuntimeError):
    """User-facing failure (missing keys, ineligible video, API error). Never includes secrets."""


def cfg() -> dict:
    return dict(settings().get("tiktok") or {})


def secrets_dir() -> Path:
    return ROOT / (cfg().get("secrets_dir") or "secrets/tiktok")


def token_path() -> Path:
    return secrets_dir() / "token.json"


def redirect_uri() -> str:
    return (cfg().get("redirect_uri") or DEFAULT_REDIRECT).strip()


def duration_window() -> tuple[float, float]:
    return float(cfg().get("min_duration_s", 30)), float(cfg().get("max_duration_s", 58))


def client_credentials() -> tuple[str, str]:
    key = (os.environ.get("TIKTOK_CLIENT_KEY") or "").strip()
    secret = (os.environ.get("TIKTOK_CLIENT_SECRET") or "").strip()
    if not key or not secret:
        raise TikTokError(
            "Faltan TIKTOK_CLIENT_KEY y/o TIKTOK_CLIENT_SECRET. "
            "Defínelas con setx en una ventana nueva; no las pongas en ningún archivo."
        )
    return key, secret


def request(method: str, url: str, *, headers: dict | None = None, data=None,
            json_body=None, timeout: int = 60) -> tuple[int, dict, bytes]:
    """HTTP helper (stdlib). Tests monkeypatch this. Never logs bodies (may hold tokens)."""
    hdrs = {"User-Agent": "yan-tiktok/1.0", **(headers or {})}
    body = data
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=UTF-8")
    if isinstance(body, str):
        body = body.encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict((e.headers or {}).items()), e.read()


# ----- chunking (TikTok media transfer rules, 2026-08-04) -----
def plan_chunks(video_size: int, chunk_size: int | None = None) -> tuple[int, int]:
    """Return (chunk_size, total_chunk_count) satisfying TikTok's FILE_UPLOAD rules."""
    if video_size <= 0:
        raise TikTokError("el fichero está vacío")
    if video_size > MAX_FILE:
        raise TikTokError(f"el vídeo supera el máximo de TikTok (4 GB): {video_size} bytes")
    if video_size < MIN_CHUNK:
        return video_size, 1
    if video_size <= MAX_CHUNK:
        return video_size, 1
    cs = int(chunk_size or DEFAULT_CHUNK)
    if cs < MIN_CHUNK or cs > MAX_CHUNK:
        raise TikTokError("chunk_size must be between 5 MB and 64 MB")
    count = video_size // cs
    if count < 2:
        count = 2
        cs = video_size // 2
        if cs < MIN_CHUNK:
            cs = MIN_CHUNK
            count = video_size // cs
    last = video_size - (count - 1) * cs
    if last > MAX_LAST_CHUNK or count > MAX_CHUNKS or count < 1:
        raise TikTokError(f"no se puede trocear {video_size} bytes con las reglas de TikTok")
    # total_chunk_count must equal floor(video_size / chunk_size)
    if count != video_size // cs:
        cs = DEFAULT_CHUNK
        count = video_size // cs
        last = video_size - (count - 1) * cs
        if last > MAX_LAST_CHUNK or count < 2 or count > MAX_CHUNKS:
            raise TikTokError(f"no se puede trocear {video_size} bytes con las reglas de TikTok")
    return cs, count


def chunk_ranges(video_size: int, chunk_size: int, total_chunk_count: int) -> list[tuple[int, int]]:
    """Inclusive byte ranges (first, last) for each sequential PUT."""
    ranges = []
    for i in range(total_chunk_count):
        start = i * chunk_size
        end = video_size - 1 if i == total_chunk_count - 1 else start + chunk_size - 1
        ranges.append((start, end))
    return ranges


# ----- captions -----
_URL_RE = re.compile(r"https?://\S+")
_FUENTE_HEAD = re.compile(r"(?i)^(fuente|fuentes)\s*:\s*(.*)$")
_SECTION_STOP = re.compile(r"(?i)^(im[aá]genes|hashtags|#shorts)\b")


def _hashtag_token(tag: str) -> str | None:
    t = re.sub(r"^#", "", (tag or "").strip())
    if not t or t.lower() in DROP_HASHTAGS:
        return None
    return "#" + t.replace(" ", "")


def _is_youtube_url(url: str) -> bool:
    low = (url or "").lower()
    return "youtube.com" in low or "youtu.be" in low


def _clean_url(url: str) -> str:
    return (url or "").strip().rstrip(").,;]")


def _add_source_url(urls: list[str], url: str) -> None:
    u = _clean_url(url)
    if not u.startswith("http") or _is_youtube_url(u) or u in urls:
        return
    urls.append(u)


def source_urls_from_text(text: str) -> list[str]:
    """URLs from the YouTube description/pinned comment Fuente/Fuentes block."""
    urls: list[str] = []
    lines = (text or "").splitlines()
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        m = _FUENTE_HEAD.match(s)
        if not m:
            i += 1
            continue
        if m.group(2).strip():
            for u in _URL_RE.findall(m.group(2)):
                _add_source_url(urls, u)
        j = i + 1
        while j < len(lines):
            nxt = lines[j].strip()
            if not nxt:
                break
            if _SECTION_STOP.match(nxt) and not nxt.lower().startswith("http"):
                break
            found = _URL_RE.findall(nxt)
            if not found:
                break
            for u in found:
                _add_source_url(urls, u)
            j += 1
        i = j
    return urls


def source_urls_from_seo(seo: dict, run_dir: Path | None = None) -> list[str]:
    """Same news sources as the YouTube description: script claims, then Fuente/Fuentes in SEO text."""
    urls: list[str] = []
    if run_dir:
        script_p = Path(run_dir) / "script.json"
        if script_p.exists():
            try:
                script = json.loads(script_p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                script = {}
            for c in script.get("claims") or []:
                if isinstance(c, dict):
                    _add_source_url(urls, c.get("source_url") or "")
        if not urls:
            opp_p = Path(run_dir) / "opportunity.json"
            if opp_p.exists():
                try:
                    opp = json.loads(opp_p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    opp = {}
                signals = opp.get("sources") or []
                if isinstance(signals, str):
                    try:
                        signals = json.loads(signals)
                    except json.JSONDecodeError:
                        signals = []
                claimed = [x for x in signals if isinstance(x, dict) and x.get("url")
                           and (x.get("extra") or {}).get("claims")]
                pool = claimed or [x for x in signals if isinstance(x, dict) and x.get("url")]
                for x in pool[:3]:
                    _add_source_url(urls, x.get("url") or "")
    # Always merge what already went into the YouTube description (same order, no dups).
    for text in (seo.get("description") or "", seo.get("pinned_comment") or ""):
        for u in source_urls_from_text(text):
            _add_source_url(urls, u)
    return urls


def suggest_caption(seo: dict, run_dir: Path | None = None) -> str:
    """Suggested in-app caption. Draft mode does not send this to TikTok; the user pastes it.

    Always includes the main news source URL (Fuente: <url>) when one is known, even though
    TikTok does not make links in captions clickable.
    """
    title = (seo.get("title") or "").strip()
    desc = (seo.get("description") or "").strip()
    # first paragraph, drop YouTube-only lines, bare URLs, and the Fuente block (added below)
    lines = []
    for raw in desc.splitlines():
        s = raw.strip()
        if not s:
            if lines:
                break
            continue
        low = s.lower()
        if "youtube.com" in low or "youtu.be" in low or low.startswith("http"):
            continue
        if _FUENTE_HEAD.match(s) or _SECTION_STOP.match(s):
            break
        if re.fullmatch(r"#?(shorts|youtubeshorts|ytshorts)", low):
            continue
        lines.append(s)
        if len(" ".join(lines)) > 400:
            break
    body = "\n".join(lines).strip()
    tags = []
    seen = set()
    for src in (seo.get("hashtags") or []) + (seo.get("tags") or []):
        tok = _hashtag_token(src if isinstance(src, str) else str(src))
        if not tok:
            continue
        key = tok.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append(tok)
        if len(tags) >= 5:
            break
    urls = source_urls_from_seo(seo, run_dir)
    fuente = f"Fuente: {urls[0]}" if urls else ""
    if not fuente:
        log.warning("tiktok caption: no news source URL found; omitting the Fuente line")
    tag_line = " ".join(tags)
    # Keep the source URL intact: trim body, then tags, if we exceed 2200 characters.
    def assemble(body_s: str, tag_s: str) -> str:
        return "\n\n".join(p for p in (title, body_s, fuente, tag_s) if p).strip()
    text = assemble(body, tag_line)
    if len(text) > CAPTION_MAX:
        text = assemble(body, "")
    if len(text) > CAPTION_MAX:
        reserved = (4 if fuente else 0) + len(fuente) + (2 if title else 0) + len(title) + 1
        room = max(0, CAPTION_MAX - reserved)
        if room and body:
            cut = body[:room].rstrip()
            if cut:
                cut = cut[:-1].rstrip() + "…" if len(body) > len(cut) else cut
            text = assemble(cut, "")
        else:
            text = assemble("", "")
    if len(text) > CAPTION_MAX:
        text = text[: CAPTION_MAX - 1].rstrip() + "…"
    return text


# ----- eligibility -----
def _resolution_from_qa(qa: dict) -> tuple[int | None, int | None]:
    for c in qa.get("checks") or []:
        if str(c.get("check") or "").startswith("resolution"):
            m = re.search(r"(\d+)\s*x\s*(\d+)", str(c.get("value") or ""))
            if m:
                return int(m.group(1)), int(m.group(2))
    return None, None


def media_info(run_dir: Path) -> dict:
    video = run_dir / "final.mp4"
    duration = width = height = None
    qa_path = run_dir / "qa.json"
    if qa_path.exists():
        qa = json.loads(qa_path.read_text(encoding="utf-8"))
        duration = qa.get("duration")
        width, height = _resolution_from_qa(qa)
    if (duration is None or width is None) and video.exists():
        from ..production.qa import probe
        info = probe(video)
        duration = duration if duration is not None else float(info["format"]["duration"])
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        width = width if width is not None else int(v["width"])
        height = height if height is not None else int(v["height"])
    return {"path": video, "duration": duration, "width": width, "height": height}


def is_eligible(duration, width, height) -> tuple[bool, str]:
    lo, hi = duration_window()
    if duration is None:
        return False, "no se conoce la duración del vídeo"
    if not (lo <= float(duration) <= hi):
        return False, f"solo Shorts de {lo:.0f}–{hi:.0f} s (este dura {float(duration):.1f} s)"
    if width is None or height is None:
        return False, "no se conocen el ancho y el alto"
    if height <= width:
        return False, f"tiene que ser vertical (este es {width}x{height})"
    return True, "ok"


# ----- OAuth (Login Kit desktop + PKCE) -----
def pkce_pair() -> tuple[str, str]:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(64))
    challenge = hashlib.sha256(verifier.encode("ascii")).hexdigest()
    return verifier, challenge


def authorize_url(client_key: str, redirect: str, state: str, challenge: str,
                  scopes: str = SCOPES) -> str:
    q = urllib.parse.urlencode({
        "client_key": client_key,
        "response_type": "code",
        "scope": scopes,
        "redirect_uri": redirect,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return AUTH_URL + "?" + q


def _token_payload(raw: bytes) -> dict:
    try:
        obj = json.loads(raw.decode("utf-8") or "{}")
    except json.JSONDecodeError as e:
        raise TikTokError("respuesta de token ilegible") from e
    if "access_token" in obj:
        return obj
    data = obj.get("data") or {}
    err = obj.get("error")
    if isinstance(err, dict) and err.get("code") and err.get("code") != "ok":
        raise TikTokError(f"TikTok token: {err.get('code')} {err.get('message') or ''}".strip())
    if "access_token" in data:
        return data
    if obj.get("error"):
        raise TikTokError(f"TikTok token: {obj.get('error')} {obj.get('error_description') or ''}".strip())
    raise TikTokError("TikTok no devolvió un access_token")


def exchange_code(code: str, *, redirect: str, verifier: str) -> dict:
    key, secret = client_credentials()
    body = urllib.parse.urlencode({
        "client_key": key,
        "client_secret": secret,
        "code": urllib.parse.unquote(code),
        "grant_type": "authorization_code",
        "redirect_uri": redirect,
        "code_verifier": verifier,
    }).encode("utf-8")
    status, _, raw = request("POST", TOKEN_URL, headers={
        "Content-Type": "application/x-www-form-urlencoded",
    }, data=body)
    if status != 200:
        raise TikTokError(f"intercambio de código: HTTP {status}")
    return _token_payload(raw)


def refresh_access_token(refresh_tok: str) -> dict:
    key, secret = client_credentials()
    body = urllib.parse.urlencode({
        "client_key": key,
        "client_secret": secret,
        "grant_type": "refresh_token",
        "refresh_token": refresh_tok,
    }).encode("utf-8")
    status, _, raw = request("POST", TOKEN_URL, headers={
        "Content-Type": "application/x-www-form-urlencoded",
    }, data=body)
    if status != 200:
        raise TikTokError(f"renovación de token: HTTP {status}")
    return _token_payload(raw)


def save_token(payload: dict, path: Path | None = None) -> Path:
    path = path or token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    rec = {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "open_id": payload.get("open_id"),
        "scope": payload.get("scope"),
        "token_type": payload.get("token_type") or "Bearer",
        "expires_in": payload.get("expires_in"),
        "refresh_expires_in": payload.get("refresh_expires_in"),
        "expires_at": now + int(payload.get("expires_in") or 86400) - 60,
        "refresh_expires_at": (now + int(payload["refresh_expires_in"])) if payload.get("refresh_expires_in") else None,
        "obtained_at": now,
    }
    path.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    return path


def load_token(path: Path | None = None, refresh: bool = True) -> dict:
    path = path or token_path()
    if not path.exists():
        raise TikTokError("no hay token de TikTok. Ejecuta: python -m yan tiktok auth")
    rec = json.loads(path.read_text(encoding="utf-8"))
    if refresh and rec.get("expires_at") and rec["expires_at"] <= time.time():
        if not rec.get("refresh_token"):
            raise TikTokError("el access_token ha caducado y no hay refresh_token; vuelve a autenticarte")
        rec = json.loads(save_token(refresh_access_token(rec["refresh_token"]), path).read_text(encoding="utf-8"))
    return rec


def access_token() -> str:
    return load_token()["access_token"]


def _wait_for_callback(redirect: str, expected_state: str, timeout: int = 300) -> str:
    """Local loopback HTTP server; binds 127.0.0.1 only. Returns the authorization code."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import urlparse, parse_qs

    parts = urlparse(redirect)
    host, port = parts.hostname or "127.0.0.1", parts.port or 8787
    if host not in {"127.0.0.1", "localhost"}:
        raise TikTokError("el redirect_uri tiene que ser 127.0.0.1 o localhost (Login Kit desktop)")
    box: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if q.get("error") or q.get("error_description"):
                box["error"] = (q.get("error_description") or q.get("error") or ["error"])[0]
            elif q.get("state", [None])[0] != expected_state:
                box["error"] = "state CSRF no coincide"
            elif q.get("code"):
                box["code"] = q["code"][0]
            else:
                box["error"] = "callback sin code"
            ok = "code" in box
            page = ("<html><body><p>Autorización recibida. Ya puedes cerrar esta ventana.</p></body></html>"
                    if ok else f"<html><body><p>Error: {box.get('error')}</p></body></html>")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(page.encode("utf-8"))

        def log_message(self, fmt, *args):
            return

    httpd = HTTPServer((host, port), Handler)
    httpd.timeout = 1
    deadline = time.time() + timeout
    try:
        while time.time() < deadline and "code" not in box and "error" not in box:
            httpd.handle_request()
    finally:
        httpd.server_close()
    if box.get("error"):
        raise TikTokError(f"autorización TikTok: {box['error']}")
    if "code" not in box:
        raise TikTokError("se agotó el tiempo de espera del callback de TikTok")
    return box["code"]


def auth(open_browser: bool = True) -> dict:
    """Interactive Login Kit desktop flow. Opens the browser; stores token.json locally."""
    import webbrowser
    key, _secret = client_credentials()
    redirect = redirect_uri()
    state = secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    url = authorize_url(key, redirect, state, challenge)
    if open_browser:
        webbrowser.open(url)
    code = _wait_for_callback(redirect, state)
    payload = exchange_code(code, redirect=redirect, verifier=verifier)
    path = save_token(payload)
    return {"status": "authorized", "open_id": payload.get("open_id"),
            "scope": payload.get("scope"), "token_file": str(path)}


# ----- API (inbox draft) -----
def _api_json(method: str, url: str, token: str, body: dict, timeout: int = 60) -> dict:
    status, _, raw = request(method, url, headers={
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
    }, json_body=body, timeout=timeout)
    try:
        obj = json.loads(raw.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        raise TikTokError(f"TikTok HTTP {status}: respuesta no JSON")
    err = obj.get("error") or {}
    code = err.get("code") if isinstance(err, dict) else None
    if status != 200 or (code and code != "ok"):
        msg = err.get("message") if isinstance(err, dict) else ""
        raise TikTokError(f"TikTok {code or status}: {msg}".strip())
    return obj.get("data") or {}


def init_inbox_upload(token: str, video_size: int, chunk_size: int, total_chunk_count: int) -> dict:
    data = _api_json("POST", INIT_URL, token, {
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": int(video_size),
            "chunk_size": int(chunk_size),
            "total_chunk_count": int(total_chunk_count),
        }
    })
    if not data.get("publish_id") or not data.get("upload_url"):
        raise TikTokError("init no devolvió publish_id/upload_url")
    return data


def put_chunks(upload_url: str, path: Path, video_size: int, chunk_size: int,
               total_chunk_count: int) -> None:
    ranges = chunk_ranges(video_size, chunk_size, total_chunk_count)
    with open(path, "rb") as f:
        for i, (start, end) in enumerate(ranges):
            length = end - start + 1
            f.seek(start)
            blob = f.read(length)
            if len(blob) != length:
                raise TikTokError("no se ha podido leer el trozo completo del vídeo")
            expect = 201 if i == len(ranges) - 1 else 206
            headers = {
                "Content-Type": "video/mp4",
                "Content-Length": str(length),
                "Content-Range": f"bytes {start}-{end}/{video_size}",
            }
            status = None
            raw = b""
            for attempt in range(6):
                status, _, raw = request("PUT", upload_url, headers=headers, data=blob, timeout=300)
                if status == expect or (expect == 201 and status in (200, 201)):
                    break
                if status not in RETRY_STATUS or attempt == 5:
                    raise TikTokError(f"subida del trozo {i + 1}/{len(ranges)}: HTTP {status}")
                time.sleep(min(32, 2 ** attempt))
            del blob


def fetch_status(token: str, publish_id: str) -> dict:
    return _api_json("POST", STATUS_URL, token, {"publish_id": publish_id})


def poll_status(token: str, publish_id: str, timeout: float = 180, interval: float = 5) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = fetch_status(token, publish_id)
        st = last.get("status")
        if st in DRAFT_OK or st == "FAILED":
            return last
        time.sleep(interval)
    return last


def _write_caption(run_dir: Path, seo: dict) -> tuple[str, Path]:
    text = suggest_caption(seo, run_dir)
    path = run_dir / "tiktok_caption.txt"
    path.write_text(text + "\n", encoding="utf-8")
    return text, path


def _update_video(video_id: str, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    with db.connect() as con:
        con.execute(f"UPDATE videos SET {cols} WHERE id=?", (*fields.values(), video_id))


def upload_draft(channel, video_id: str, *, dry_run: bool = True,
                 force: bool = False, run_dir: Path | None = None) -> dict:
    """Upload a vertical Short as an inbox draft. dry_run (default) makes no TikTok HTTP calls."""
    class _RunDir:
        def __init__(self, d: Path):
            self.dir = Path(d)
        def read(self, name):
            return json.loads((self.dir / name).read_text(encoding="utf-8"))

    if run_dir is not None:
        run = _RunDir(Path(run_dir))
    else:
        from ..pipeline import Run
        run = Run(channel, video_id)
    video = run.dir / "final.mp4"
    if not video.exists():
        raise TikTokError(f"no está el vídeo: {video}")
    seo = {}
    if (run.dir / "seo.json").exists():
        seo = run.read("seo.json")
    caption, caption_path = _write_caption(run.dir, seo)
    info = media_info(run.dir)
    ok, why = is_eligible(info["duration"], info["width"], info["height"])
    if not ok:
        return {"status": "ineligible", "reason": why, "caption_path": str(caption_path)}
    qa_path = run.dir / "qa.json"
    if qa_path.exists() and not run.read("qa.json").get("pass", True) and not dry_run:
        raise TikTokError("el vídeo no pasó el QA; no se sube el borrador")
    size = video.stat().st_size
    chunk_size, nchunks = plan_chunks(size)
    plan = {
        "endpoint": INIT_URL,
        "source": "FILE_UPLOAD",
        "video_size": size,
        "chunk_size": chunk_size,
        "total_chunk_count": nchunks,
        "ranges": [{"Content-Range": f"bytes {a}-{b}/{size}"} for a, b in chunk_ranges(size, chunk_size, nchunks)],
        "file": str(video),
        "duration": info["duration"],
        "resolution": f"{info['width']}x{info['height']}",
        "caption_path": str(caption_path),
        "note": "Modo borrador (inbox). El pie de foto no se envía; pégalo en la app de TikTok.",
    }
    (run.dir / "tiktok_upload.json").write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")

    if dry_run:  # no DB writes, no HTTP
        return {"status": "dry_run", "dry_run": True, **plan, "caption": caption}

    with db.connect() as con:
        row = con.execute("SELECT tiktok_publish_id, tiktok_status FROM videos WHERE id=?", (video_id,)).fetchone()
    if row and row["tiktok_status"] in DRAFT_OK and not force:
        return {"status": "already", "tiktok_publish_id": row["tiktok_publish_id"],
                "tiktok_status": row["tiktok_status"], "caption_path": str(caption_path)}

    token = access_token()
    if row and row["tiktok_publish_id"] and row["tiktok_status"] == "PROCESSING_UPLOAD" and not force:
        # 03-12: a previous run crashed after TikTok accepted the init; ask TikTok before creating a second draft.
        prev = fetch_status(token, row["tiktok_publish_id"])      # an API error raises: nothing is re-sent
        if prev.get("status") in DRAFT_OK:
            _update_video(video_id, tiktok_status=prev["status"], tiktok_uploaded_at=db.now(), tiktok_error=None)
            return {"status": "already", "tiktok_publish_id": row["tiktok_publish_id"],
                    "tiktok_status": prev["status"], "caption_path": str(caption_path)}
    init = init_inbox_upload(token, size, chunk_size, nchunks)
    publish_id, upload_url = init["publish_id"], init["upload_url"]
    _update_video(video_id, tiktok_publish_id=publish_id, tiktok_status="PROCESSING_UPLOAD",
                  tiktok_error=None)
    try:
        put_chunks(upload_url, video, size, chunk_size, nchunks)
        st = poll_status(token, publish_id)
    except Exception as e:
        _update_video(video_id, tiktok_status="FAILED", tiktok_error=str(e)[:500],
                      tiktok_publish_id=publish_id)
        raise
    status = st.get("status") or "UNKNOWN"
    err = st.get("fail_reason") if status == "FAILED" else None
    _update_video(video_id, tiktok_publish_id=publish_id, tiktok_status=status,
                  tiktok_uploaded_at=db.now(), tiktok_error=err)
    with db.connect() as con:
        db.add_usage(con, "tiktok_inbox_init", 1)
    result = {"status": "inbox" if status in DRAFT_OK else status.lower(),
              "tiktok_publish_id": publish_id, "tiktok_status": status,
              "fail_reason": err, "caption_path": str(caption_path),
              "uploaded_bytes": st.get("uploaded_bytes")}
    return result


def list_statuses(video_id: str | None = None, refresh: bool = False) -> list[dict]:
    with db.connect() as con:
        if video_id:
            rows = con.execute(
                "SELECT id, channel, title, status, tiktok_publish_id, tiktok_status, "
                "tiktok_uploaded_at, tiktok_error FROM videos WHERE id=?",
                (video_id,),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT id, channel, title, status, tiktok_publish_id, tiktok_status, "
                "tiktok_uploaded_at, tiktok_error FROM videos "
                "WHERE tiktok_publish_id IS NOT NULL OR tiktok_status IS NOT NULL "
                "ORDER BY tiktok_uploaded_at IS NULL, tiktok_uploaded_at DESC LIMIT 50"
            ).fetchall()
    out = [dict(r) for r in rows]
    if refresh:
        token = access_token()
        for item in out:
            pid = item.get("tiktok_publish_id")
            if not pid:
                continue
            st = fetch_status(token, pid)
            item["tiktok_status"] = st.get("status") or item.get("tiktok_status")
            item["fail_reason"] = st.get("fail_reason")
            _update_video(item["id"], tiktok_status=item["tiktok_status"],
                          tiktok_error=st.get("fail_reason"))
    return out
