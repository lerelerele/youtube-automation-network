"""Channel upload limit (uploadLimitExceeded) circuit breaker and one-attempt drain (04-12-2026)."""
import time

import pytest

from yan import db
from yan.publish import pacing
from yan.publish import youtube as yt_mod
from test_upload_idempotente import Ch, FakeYT

ST = {"publish": {"pacing": {"enabled": True, "max_uploads_per_day": 50, "min_interval_minutes": 0,
                             "channel_limit_probe_hours": 2}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    import yan.config as cfg
    monkeypatch.setattr(cfg, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(yt_mod, "credentials", lambda ch: None)
    monkeypatch.setattr(yt_mod, "check_gates", lambda *a, **k: None)
    import googleapiclient.http as http
    monkeypatch.setattr(http, "MediaFileUpload", lambda *a, **k: object())
    return tmp_path


class Resp:
    def __init__(self, status):
        self.status, self.reason = status, "x"


def http_error(status, body):
    from googleapiclient.errors import HttpError
    return HttpError(Resp(status), body)


LIMIT_BODY = (b'{"error": {"code": 400, "message": "The user has exceeded the number of videos they may upload.",'
              b' "errors": [{"reason": "uploadLimitExceeded"}]}}')


class LimitYT(FakeYT):
    def videos(self):
        base = super().videos()
        outer = self

        class V:
            def list(self, **kw):
                return base.list(**kw)

            def insert(self, part, body, media_body):
                outer.inserts += 1

                class R:
                    def next_chunk(s):
                        raise http_error(400, LIMIT_BODY)
                return R()
        return V()


def _upload(monkeypatch, fake, video, vid="vid1"):
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: fake)
    return yt_mod.upload(ST, Ch(), vid, video, {"title": "t " + vid, "description": "d", "tags": []})


def test_channel_limit_error_detected_and_not_confused_with_quota():
    e = http_error(400, LIMIT_BODY)
    assert pacing.is_channel_limit_error(e)
    assert not pacing.is_quota_error(e)


def test_channel_limit_leaves_video_pending_and_opens_breaker(env, monkeypatch):
    video = env / "v.mp4"
    video.write_bytes(b"v")
    with pytest.raises(Exception):
        _upload(monkeypatch, LimitYT(), video)
    with db.connect() as con:
        assert con.execute("SELECT status FROM publications").fetchone()[0] == "pending"
        g = dict(con.execute("SELECT * FROM upload_pacing WHERE id=1").fetchone())
    assert g["channel_blocked"] == 1 and g["probe_at"] > time.time() + 3600


def test_breaker_blocks_every_path_until_probe_time_then_allows_one(env):
    now = time.time()
    pacing.trip_channel_breaker("x", ST, now)
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) "
                    "VALUES('a-S','ch','private','a','pending',?)", (now,))
        pid = con.execute("SELECT id FROM publications").fetchone()[0]
    ok, why = pacing.check(ST, pid, now + 60)
    assert not ok and "límite de subidas del canal" in why
    ok, why = pacing.check(ST, pid, now + 2 * 3600 + 5)
    assert ok, why


def test_breaker_logged_only_once(env):
    now = time.time()
    assert pacing.trip_channel_breaker("x", ST, now) is True
    assert pacing.trip_channel_breaker("x", ST, now + 10) is False


def test_success_clears_breaker(env, monkeypatch):
    pacing.trip_channel_breaker("x", ST, time.time() - 3 * 3600)   # probe time already passed
    video = env / "v.mp4"
    video.write_bytes(b"v")
    res = _upload(monkeypatch, FakeYT(), video)
    assert res["status"] == "uploaded"
    with db.connect() as con:
        assert con.execute("SELECT channel_blocked FROM upload_pacing WHERE id=1").fetchone()[0] == 0


def test_drain_makes_at_most_one_attempt_per_pass(env, monkeypatch):
    now = time.time()
    with db.connect() as con:
        for i in range(5):
            con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) "
                        "VALUES(?, 'ch','private',?, 'pending', ?)", (f"v{i}-S", f"s{i}", now + i))
    calls = []

    def fake_publish(ch, vid, dry_run, privacy):
        calls.append(vid)
        raise RuntimeError("The user has exceeded the number of videos they may upload. uploadLimitExceeded")

    import yan.pipeline as pl
    import yan.config as cfg
    monkeypatch.setattr(pl, "publish", fake_publish)
    monkeypatch.setattr(cfg, "load_channel", lambda s: object())
    out = pacing.drain(ST, limit=10)
    assert len(calls) == 1 and len(out) == 1 and out[0]["status"] == "error"


def test_long_videos_first_in_queue(env):
    now = time.time()
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) VALUES('s1-S','ch','private','1','pending',?)", (now,))
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) VALUES('l1-L','ch','private','2','pending',?)", (now + 50,))
        q = [r["video_id"] for r in pacing.queue(con)]
    assert q[0] == "l1-L"


def test_429_and_channel_limit_bump_interval_without_touching_probe(env, monkeypatch):
    from googleapiclient.errors import HttpError

    class Resp429:
        status, reason = 429, "Too Many Requests"

    err429 = HttpError(Resp429(), b'{"error": {"message": "Quota exceeded for quota metric \'Video Uploads\'", "errors": [{"reason": "rateLimitExceeded"}]}}')

    class QuotaYT(FakeYT):
        def videos(self):
            base = super().videos()
            class V:
                def list(self, **kw):
                    return base.list(**kw)
                def insert(self, part, body, media_body):
                    class R:
                        def next_chunk(s):
                            raise err429
                    return R()
            return V()

    video = env / "v.mp4"
    video.write_bytes(b"v")
    st = {"publish": {"pacing": {**ST["publish"]["pacing"], "min_interval_minutes": 15,
                                 "interval_step_minutes": 1, "interval_max_minutes": 120}}}
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: QuotaYT())
    import pytest as _pytest
    with _pytest.raises(HttpError):
        yt_mod.upload(st, Ch(), "q1", video, {"title": "t q1", "description": "d", "tags": []})
    assert pacing.current_interval_minutes(st) == 16

    now = time.time()
    pacing.trip_channel_breaker("x", st, now)
    with db.connect() as con:
        probe = dict(con.execute("SELECT probe_at, channel_blocked FROM upload_pacing WHERE id=1").fetchone())
    assert pacing.bump_interval(st) == 17
    with db.connect() as con:
        g = dict(con.execute("SELECT probe_at, channel_blocked, interval_minutes FROM upload_pacing WHERE id=1").fetchone())
    assert g["channel_blocked"] == 1 and g["probe_at"] == probe["probe_at"] and g["interval_minutes"] == 17


def test_probe_defaults_to_thirty_minutes(env):
    now = time.time()
    st = {"publish": {"pacing": {"enabled": True, "channel_limit_probe_hours": 0.5}}}
    pacing.trip_channel_breaker("x", st, now)
    with db.connect() as con:
        g = dict(con.execute("SELECT probe_at FROM upload_pacing WHERE id=1").fetchone())
    assert abs(g["probe_at"] - (now + 30 * 60)) < 2
    pid_ok_after = now + 30 * 60 + 5
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) "
                    "VALUES('p-S','ch','private','p','pending',?)", (now,))
        pid = con.execute("SELECT id FROM publications").fetchone()[0]
    ok, why = pacing.check(st, pid, now + 60)
    assert not ok and "límite de subidas del canal" in why
    ok, why = pacing.check(st, pid, pid_ok_after)
    assert ok, why

