"""TikTok inbox-draft upload (EERS-7). HTTP is always mocked; nothing is sent to TikTok."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

from yan.db import connect
from yan.publish import tiktok as tt


@pytest.fixture
def tok_env(monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "test_client_key")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "test_client_secret")
    yield


def _seo():
    return {
        "title": "El SUV de SEAT que nadie esperaba",
        "description": "Una prueba rápida en ciudad.\n\nhttps://youtu.be/abc123\n#Shorts",
        "hashtags": ["#Shorts", "#coches", "motor"],
        "tags": ["youtube", "SEAT", "coches"],
    }


def test_plan_chunks_follows_tiktok_rules():
    assert tt.plan_chunks(4_194_304) == (4_194_304, 1)          # < 5 MB: whole file
    assert tt.plan_chunks(5 * 1024 * 1024) == (5 * 1024 * 1024, 1)
    assert tt.plan_chunks(64 * 1024 * 1024) == (64 * 1024 * 1024, 1)
    size = 80_000_123  # > 64 MB must be split; trailing bytes merge into the last chunk
    cs, n = tt.plan_chunks(size)
    assert n == size // cs and n >= 2
    ranges = tt.chunk_ranges(size, cs, n)
    assert ranges[0][0] == 0 and ranges[-1][1] == size - 1
    assert all((b - a + 1) == cs for a, b in ranges[:-1])
    last = ranges[-1][1] - ranges[-1][0] + 1
    assert last >= cs and last <= tt.MAX_LAST_CHUNK
    big = 64 * 1024 * 1024 + 1
    cs2, n2 = tt.plan_chunks(big)
    assert n2 >= 2 and n2 == big // cs2


def test_pkce_is_hex_sha256_not_base64():
    verifier, challenge = tt.pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert challenge == hashlib.sha256(verifier.encode("ascii")).hexdigest()
    assert len(challenge) == 64
    assert set(challenge) <= set("0123456789abcdef")


def test_authorize_url_has_scopes_pkce_and_no_secret(tok_env):
    url = tt.authorize_url("test_client_key", tt.DEFAULT_REDIRECT, "st8", "challengehex")
    u = urlparse(url)
    q = parse_qs(u.query)
    assert u.scheme == "https" and u.netloc == "www.tiktok.com"
    assert u.path.rstrip("/") == "/v2/auth/authorize"
    assert q["client_key"] == ["test_client_key"]
    assert q["response_type"] == ["code"]
    assert q["scope"] == ["user.info.basic,video.upload"]
    assert q["redirect_uri"] == [tt.DEFAULT_REDIRECT]
    assert q["state"] == ["st8"]
    assert q["code_challenge"] == ["challengehex"]
    assert q["code_challenge_method"] == ["S256"]
    assert "client_secret" not in q
    assert "video.publish" not in q["scope"][0]


def test_caption_drops_youtube_shorts_and_stays_short():
    text = tt.suggest_caption(_seo())
    assert "El SUV de SEAT que nadie esperaba" in text
    assert "prueba rápida" in text
    assert "youtu.be" not in text.lower()
    assert "#Shorts" not in text and "#youtube" not in text.lower()
    assert "#coches" in text
    assert len(text) <= tt.CAPTION_MAX
    assert "Fuente:" not in text  # no news URL in this fixture


def test_caption_includes_main_source_url_from_youtube_description(caplog):
    seo = {
        "title": "La verdad detrás de la oveja Dolly",
        "description": (
            "Descubre por qué Dolly envejeció más rápido.\n\n"
            "Fuente: https://muyinteresante.okdiario.com/ciencia/dolly.html\n\n"
            "Imágenes: planos generados con IA\n\n"
            "#shorts #ciencia"
        ),
        "hashtags": ["#shorts", "#ciencia"],
        "tags": ["ciencia"],
    }
    text = tt.suggest_caption(seo)
    assert "Fuente: https://muyinteresante.okdiario.com/ciencia/dolly.html" in text
    assert "Imágenes:" not in text
    assert "#shorts" not in text.lower()
    assert text.index("Fuente:") < text.index("#ciencia")
    assert len(text) <= tt.CAPTION_MAX


def test_caption_uses_first_source_when_several():
    seo = {
        "title": "Título",
        "description": "Cuerpo.\n\nFuentes:\nhttps://example.com/a\nhttps://example.com/b",
        "hashtags": ["#ciencia"],
    }
    text = tt.suggest_caption(seo)
    assert "Fuente: https://example.com/a" in text
    assert "example.com/b" not in text


def test_caption_ignores_youtube_links_as_source():
    seo = {
        "title": "Título",
        "description": "Cuerpo.\n\nFuente: https://youtu.be/abc123",
        "hashtags": ["#coches"],
    }
    text = tt.suggest_caption(seo)
    assert "Fuente:" not in text
    assert "youtu.be" not in text


def test_caption_falls_back_to_script_claims(tmp_path, caplog):
    seo = {"title": "Título", "description": "Solo el texto, sin Fuente.", "hashtags": ["#ciencia"]}
    (tmp_path / "script.json").write_text(
        '{"claims":[{"source_url":"https://news.example/story","text":"dato"}]}',
        encoding="utf-8",
    )
    text = tt.suggest_caption(seo, tmp_path)
    assert "Fuente: https://news.example/story" in text


def test_caption_omits_fuente_and_logs_when_no_source(caplog):
    with caplog.at_level("WARNING", logger="yan.publish.tiktok"):
        text = tt.suggest_caption(_seo())
    assert "Fuente:" not in text
    assert any("no news source URL" in r.message for r in caplog.records)


def test_caption_keeps_source_url_under_limit():
    url = "https://example.com/" + "p" * 80
    seo = {
        "title": "T",
        "description": ("B" * 2500) + "\n\nFuente: " + url,
        "hashtags": ["#ciencia", "#genetica"],
    }
    text = tt.suggest_caption(seo)
    assert len(text) <= tt.CAPTION_MAX
    assert f"Fuente: {url}" in text
    assert text.endswith(url)


def test_eligibility_vertical_shorts_30_to_58s():
    assert tt.is_eligible(29.9, 1080, 1920)[0] is False
    assert tt.is_eligible(30, 1080, 1920) == (True, "ok")
    assert tt.is_eligible(58, 1080, 1920) == (True, "ok")
    assert tt.is_eligible(58.1, 1080, 1920)[0] is False
    assert tt.is_eligible(45, 1920, 1080)[0] is False  # landscape
    assert tt.is_eligible(45, 1080, 1080)[0] is False


def test_missing_env_keys_raise_without_inventing_them(monkeypatch):
    monkeypatch.delenv("TIKTOK_CLIENT_KEY", raising=False)
    monkeypatch.delenv("TIKTOK_CLIENT_SECRET", raising=False)
    with pytest.raises(tt.TikTokError, match="TIKTOK_CLIENT_KEY"):
        tt.client_credentials()


def test_token_refresh_when_expired(tmp_path, tok_env, monkeypatch):
    path = tmp_path / "token.json"
    tt.save_token({
        "access_token": "old", "refresh_token": "ref1", "open_id": "oid",
        "scope": tt.SCOPES, "expires_in": 1, "refresh_expires_in": 3600,
    }, path)
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["expires_at"] = 1  # already expired
    path.write_text(json.dumps(rec), encoding="utf-8")

    def fake_request(method, url, **kw):
        assert method == "POST" and url == tt.TOKEN_URL
        body = (kw.get("data") or b"").decode()
        q = parse_qs(body)
        assert q["grant_type"] == ["refresh_token"]
        assert q["refresh_token"] == ["ref1"]
        assert q["client_key"] == ["test_client_key"]
        payload = json.dumps({
            "access_token": "new", "refresh_token": "ref2", "open_id": "oid",
            "scope": tt.SCOPES, "expires_in": 86400, "token_type": "Bearer",
        }).encode()
        return 200, {}, payload

    monkeypatch.setattr(tt, "request", fake_request)
    got = tt.load_token(path, refresh=True)
    assert got["access_token"] == "new"


def _write_short(run: Path, duration=45.0, width=1080, height=1920, size=2_000_000):
    run.mkdir(parents=True, exist_ok=True)
    (run / "final.mp4").write_bytes(b"0" * size)
    (run / "seo.json").write_text(json.dumps(_seo()), encoding="utf-8")
    (run / "qa.json").write_text(json.dumps({
        "pass": True, "duration": duration,
        "checks": [{"check": f"resolution {width}x{height}", "pass": True, "blocking": True,
                    "value": f"{width}x{height}"}],
    }), encoding="utf-8")


def test_dry_run_writes_caption_and_makes_no_http(tmp_path, monkeypatch):
    run = tmp_path / "run"
    _write_short(run)
    called = []
    monkeypatch.setattr(tt, "request", lambda *a, **k: called.append((a, k)) or (500, {}, b""))
    with connect(tmp_path / "yan.sqlite3") as con:
        con.execute("INSERT INTO videos(id, channel, status, title, created_at) VALUES(?,?,?,?,?)",
                    ("vid1", "tech-es", "ready", "t", 0))
    monkeypatch.setattr(tt, "token_path", lambda: tmp_path / "token.json")
    out = tt.upload_draft(None, "vid1", dry_run=True, run_dir=run)
    assert out["status"] == "dry_run" and out["dry_run"] is True
    assert out["source"] == "FILE_UPLOAD"
    assert out["endpoint"] == tt.INIT_URL
    assert "/inbox/video/init/" in out["endpoint"]
    assert "publish/video/init" not in out["endpoint"]
    assert out["total_chunk_count"] == 1
    assert (run / "tiktok_caption.txt").exists()
    assert "El SUV de SEAT" in (run / "tiktok_caption.txt").read_text(encoding="utf-8")
    assert (run / "tiktok_upload.json").exists()
    assert called == []


def test_mocked_chunked_inbox_upload_and_status(tmp_path, tok_env, monkeypatch):
    run = tmp_path / "run"
    size = 12_000_000  # > 5 MB, <= 64 MB: one chunk
    _write_short(run, size=size)
    token_file = tmp_path / "token.json"
    tt.save_token({"access_token": "act.tok", "refresh_token": "r", "open_id": "oid",
                   "expires_in": 86400, "scope": tt.SCOPES}, token_file)
    monkeypatch.setattr(tt, "token_path", lambda: token_file)
    db_path = tmp_path / "yan.sqlite3"
    with connect(db_path) as con:
        con.execute("INSERT INTO videos(id, channel, status, title, created_at) VALUES(?,?,?,?,?)",
                    ("vid2", "tech-es", "ready", "t", 0))

    # point db.connect used by the module at this temp db
    import yan.db as ydb
    orig = ydb.connect

    def connect_tmp(path=None):
        return orig(db_path)

    monkeypatch.setattr(ydb, "connect", connect_tmp)
    monkeypatch.setattr(tt.db, "connect", connect_tmp)

    calls = []

    def fake_request(method, url, **kw):
        calls.append((method, url, kw))
        if url == tt.INIT_URL:
            body = kw["json_body"]
            assert body["source_info"]["source"] == "FILE_UPLOAD"
            assert body["source_info"]["video_size"] == size
            assert kw["headers"]["Authorization"] == "Bearer act.tok"
            return 200, {}, json.dumps({
                "data": {"publish_id": "v_inbox_file~v2.999",
                         "upload_url": "https://open-upload.tiktokapis.com/video/?upload_id=1&upload_token=x"},
                "error": {"code": "ok", "message": "", "log_id": "1"},
            }).encode()
        if url.startswith("https://open-upload.tiktokapis.com/"):
            assert method == "PUT"
            assert "Authorization" not in (kw.get("headers") or {})
            rng = kw["headers"]["Content-Range"]
            assert rng == f"bytes 0-{size - 1}/{size}"
            assert kw["headers"]["Content-Type"] == "video/mp4"
            assert len(kw["data"]) == size
            return 201, {}, b""
        if url == tt.STATUS_URL:
            assert kw["json_body"]["publish_id"] == "v_inbox_file~v2.999"
            return 200, {}, json.dumps({
                "data": {"status": "SEND_TO_USER_INBOX", "uploaded_bytes": size,
                         "publicaly_available_post_id": []},
                "error": {"code": "ok", "message": ""},
            }).encode()
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(tt, "request", fake_request)
    out = tt.upload_draft(None, "vid2", dry_run=False, run_dir=run)
    assert out["status"] == "inbox"
    assert out["tiktok_publish_id"] == "v_inbox_file~v2.999"
    assert out["tiktok_status"] == "SEND_TO_USER_INBOX"
    methods_urls = [(m, u) for m, u, _ in calls]
    assert methods_urls[0][0] == "POST" and methods_urls[0][1] == tt.INIT_URL
    assert methods_urls[1][0] == "PUT"
    assert methods_urls[2][1] == tt.STATUS_URL
    with connect_tmp() as con:
        row = con.execute("SELECT tiktok_publish_id, tiktok_status FROM videos WHERE id='vid2'").fetchone()
        assert row["tiktok_publish_id"] == "v_inbox_file~v2.999"
        assert row["tiktok_status"] == "SEND_TO_USER_INBOX"


def test_ineligible_landscape_is_not_uploaded(tmp_path, monkeypatch):
    run = tmp_path / "run"
    _write_short(run, width=1920, height=1080)
    monkeypatch.setattr(tt, "request", lambda *a, **k: (_ for _ in ()).throw(AssertionError("HTTP")))
    out = tt.upload_draft(None, "vid3", dry_run=False, run_dir=run)
    assert out["status"] == "ineligible"


def test_maybe_hook_is_off_by_default(monkeypatch):
    from yan import pipeline
    monkeypatch.setattr(pipeline, "settings", lambda: {"tiktok": {"enabled": False}})
    assert pipeline.maybe_tiktok_draft(None, "x") is None


def test_cli_tiktok_upload_defaults_to_dry_run(tmp_path, monkeypatch):
    from yan import cli
    run = tmp_path / "run"
    _write_short(run)
    with connect(tmp_path / "db.sqlite") as con:
        con.execute("INSERT INTO videos(id, channel, status, created_at) VALUES(?,?,?,?)",
                    ("vid4", "tech-es", "ready", 0))

    captured = {}

    def fake_upload(ch, vid, dry_run=True, force=False):
        captured["dry_run"] = dry_run
        captured["vid"] = vid
        return {"status": "dry_run", "dry_run": dry_run}

    class Ch:
        slug = "tech-es"

    monkeypatch.setattr("yan.publish.tiktok.upload_draft", fake_upload)
    monkeypatch.setattr(cli, "load_channel", lambda s: Ch())
    import yan.db as ydb
    monkeypatch.setattr(ydb, "connect", lambda path=None: connect(tmp_path / "db.sqlite"))
    cli.main(["tiktok", "upload", "vid4", "-c", "tech-es"])
    assert captured == {"dry_run": True, "vid": "vid4"}
