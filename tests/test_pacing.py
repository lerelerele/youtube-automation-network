"""Upload pacing and queue (yan/publish/pacing.py): ceiling, interval, not_before, 429 -> pending, priority."""
import time
from datetime import datetime

import pytest

from yan import db
from yan.publish import pacing
from yan.publish import youtube as yt_mod
from test_upload_idempotente import Ch, FakeYT

ST = {"publish": {"pacing": {"enabled": True, "max_uploads_per_day": 95, "min_interval_minutes": 15}}}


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


def add(video_id, status="pending", created=None, uploaded=None, sha=None, err=None):
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at,uploaded_at,last_error) "
                    "VALUES(?,?,?,?,?,?,?,?)", (video_id, "ch", "private", sha or video_id, status, created, uploaded, err))
        return con.execute("SELECT id FROM publications WHERE video_id=?", (video_id,)).fetchone()[0]


def status_of(pid):
    with db.connect() as con:
        return con.execute("SELECT status FROM publications WHERE id=?", (pid,)).fetchone()[0]


def test_queue_order_long_first_then_oldest_and_orphan_without_date_excluded(env):
    add("a-S", created=100)
    add("b-L", created=300)
    add("c-S", created=200)
    add("orphan", created=None)
    with db.connect() as con:
        q = [r["video_id"] for r in pacing.queue(con)]
    assert q == ["b-L", "a-S", "c-S"]


def test_daily_ceiling_and_interval(env):
    now = time.time()
    pid = add("new-S", created=now)
    assert pacing.check(ST, pid, now)[0]
    add("prev-S", status="uploaded", created=now - 100, uploaded=now - 60)      # 1 min ago
    ok, why = pacing.check(ST, pid, now)
    assert not ok and "intervalo" in why
    st2 = {"publish": {"pacing": {**ST["publish"]["pacing"], "max_uploads_per_day": 1, "min_interval_minutes": 0}}}
    ok, why = pacing.check(st2, pid, now)
    assert not ok and "techo" in why


def test_not_before(env):
    pid = add("x-S", created=time.time())
    st = {"publish": {"pacing": {**ST["publish"]["pacing"], "not_before": "2099-01-01 09:00"}}}
    ok, why = pacing.check(st, pid)
    assert not ok and "antes de" in why


def test_pt_day_bounds():
    # 04-12-2026 08:00 Madrid = 03-12 23:00 PT ; 10:00 Madrid = 04-12 01:00 PT
    a = datetime(2026, 12, 4, 8, 0).timestamp()
    b = datetime(2026, 12, 4, 10, 0).timestamp()
    assert pacing.pt_bounds(a)[0] != pacing.pt_bounds(b)[0]
    assert pacing.pt_bounds(b)[0] == datetime(2026, 12, 4, 9, 0).timestamp()


def _upload(monkeypatch, fake, video, settings):
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: fake)
    return yt_mod.upload(settings, Ch(), "vid1", video, {"title": "Mi título", "description": "d", "tags": ["a"]})


def test_upload_is_queued_not_attempted_before_not_before(env, monkeypatch):
    video = env / "v.mp4"
    video.write_bytes(b"video")
    fake = FakeYT()
    st = {"publish": {"pacing": {**ST["publish"]["pacing"], "not_before": "2099-01-01 09:00"}}}
    res = _upload(monkeypatch, fake, video, st)
    assert res["status"] == "queued" and fake.inserts == 0
    with db.connect() as con:
        assert con.execute("SELECT status FROM publications").fetchone()[0] == "pending"


def test_429_leaves_video_pending_and_blocks_until_reset(env, monkeypatch):
    from googleapiclient.errors import HttpError

    class Resp:
        status, reason = 429, "Too Many Requests"

    err = HttpError(Resp(), b'{"error": {"message": "Quota exceeded for quota metric \'Video Uploads\'", "errors": [{"reason": "rateLimitExceeded"}]}}')

    class QuotaYT(FakeYT):
        def videos(self):
            base = super().videos()
            outer = self
            class V:
                def list(self, **kw):
                    return base.list(**kw)
                def insert(self, part, body, media_body):
                    class R:
                        def next_chunk(s):
                            raise err
                    return R()
            return V()

    video = env / "v.mp4"
    video.write_bytes(b"video")
    with pytest.raises(HttpError):
        _upload(monkeypatch, QuotaYT(), video, ST)
    with db.connect() as con:
        assert con.execute("SELECT status FROM publications").fetchone()[0] == "pending"
        g = con.execute("SELECT blocked_until FROM upload_pacing WHERE id=1").fetchone()
    assert g[0] > time.time()
    pid = 1
    ok, why = pacing.check(ST, pid)
    assert not ok and "429" in why


def test_slot_released_after_upload(env, monkeypatch):
    video = env / "v.mp4"
    video.write_bytes(b"video")
    res = _upload(monkeypatch, FakeYT(), video, ST)
    assert res["status"] == "uploaded"
    with db.connect() as con:
        assert con.execute("SELECT slot_owner FROM upload_pacing WHERE id=1").fetchone()[0] is None


def test_daily_ceiling_disabled_when_zero(env):
    now = time.time()
    pid = add("new-S", created=now)
    add("prev-S", status="uploaded", created=now - 100, uploaded=now - 3600)
    st = {"publish": {"pacing": {"enabled": True, "max_uploads_per_day": 0, "min_interval_minutes": 0}}}
    ok, why = pacing.check(st, pid, now)
    assert ok, why


def test_adaptive_interval_starts_at_base_bumps_and_caps(env):
    st = {"publish": {"pacing": {"enabled": True, "max_uploads_per_day": 0, "min_interval_minutes": 15,
                                 "interval_step_minutes": 1, "interval_max_minutes": 18,
                                 "interval_ease_after_successes": 0}}}
    assert pacing.current_interval_minutes(st) == 15
    assert pacing.bump_interval(st) == 16
    assert pacing.bump_interval(st) == 17
    assert pacing.bump_interval(st) == 18
    assert pacing.bump_interval(st) == 18          # cap
    assert pacing.current_interval_minutes(st) == 18
    # ease off: successes do not lower it
    assert pacing.note_success(st) == 18
    assert pacing.note_success(st) == 18
    with db.connect() as con:
        g = dict(con.execute("SELECT interval_minutes, successes_since_step FROM upload_pacing WHERE id=1").fetchone())
    assert g["interval_minutes"] == 18


def test_decide_uses_bumped_interval(env):
    now = time.time()
    pid = add("new-S", created=now)
    add("prev-S", status="uploaded", created=now - 100, uploaded=now - 15 * 60)   # 15 min ago: cabe en 15, no en 16
    st = {"publish": {"pacing": {"enabled": True, "max_uploads_per_day": 0, "min_interval_minutes": 15,
                                 "interval_step_minutes": 1, "interval_max_minutes": 120}}}
    ok, why = pacing.check(st, pid, now)
    assert ok, why
    pacing.bump_interval(st)   # 15 -> 16
    ok, why = pacing.check(st, pid, now)
    assert not ok and "16 min" in why


def test_ease_interval_after_n_successes_when_enabled(env):
    st = {"publish": {"pacing": {"enabled": True, "min_interval_minutes": 15, "interval_step_minutes": 1,
                                 "interval_max_minutes": 120, "interval_ease_after_successes": 2}}}
    pacing.bump_interval(st)   # 16
    assert pacing.note_success(st) == 16
    assert pacing.note_success(st) == 15          # after 2 successes, down 1, not below base
    assert pacing.note_success(st) == 15
    assert pacing.current_interval_minutes(st) == 15

