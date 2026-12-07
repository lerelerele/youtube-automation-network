"""Idempotent YouTube uploads: crash after insert -> retry must not upload twice (mocked API)."""
import pytest

from yan import db
from yan.publish import youtube as yt_mod


class _Ex:
    def __init__(self, v=None, exc=None):
        self.v, self.exc = v, exc

    def execute(self):
        if self.exc:
            raise self.exc
        return self.v


class FakeYT:
    def __init__(self, existing=None, list_error=None, crash_after_insert=False):
        self.videos_store = list(existing or [])       # dicts with id + snippet
        self.inserts, self.list_error, self.crash = 0, list_error, crash_after_insert

    def channels(self):
        outer = self
        class C:
            def list(self, **kw):
                return _Ex({"items": [{"id": "UC1", "snippet": {"title": "t"},
                                       "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})
        return C()

    def playlistItems(self):
        outer = self
        class P:
            def list(self, **kw):
                if outer.list_error:
                    return _Ex(exc=outer.list_error)
                return _Ex({"items": [{"contentDetails": {"videoId": v["id"]}} for v in outer.videos_store]})
        return P()

    def videos(self):
        outer = self
        class V:
            def list(self, part, id):
                want = id.split(",")
                return _Ex({"items": [v for v in outer.videos_store if v["id"] in want]})

            def insert(self, part, body, media_body):
                outer.inserts += 1
                class R:
                    def next_chunk(s):
                        outer.videos_store.append({"id": f"yt{outer.inserts}", "snippet": {
                            "title": body["snippet"]["title"], "tags": body["snippet"]["tags"],
                            "publishedAt": "2099-01-01T00:00:00Z"}})
                        if outer.crash:
                            raise KeyboardInterrupt("process died after YouTube accepted the video")
                        return None, {"id": f"yt{outer.inserts}", "status": {"privacyStatus": "private"}}
                return R()
        return V()


class Ch:
    slug = "ch"
    language = "es"
    secrets_dir = None

    def get(self, *a):
        if a == ("publish",):
            return {"category_id": "28"}
        return {"channel_id": "UC1"}[a[1]] if len(a) > 1 else {}


@pytest.fixture
def env(tmp_path, monkeypatch):
    import yan.config as cfg
    monkeypatch.setattr(cfg, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(yt_mod, "credentials", lambda ch: None)
    monkeypatch.setattr(yt_mod, "check_gates", lambda *a, **k: None)
    import googleapiclient.http as http
    monkeypatch.setattr(http, "MediaFileUpload", lambda *a, **k: object())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video-bytes")
    return tmp_path, video


def _run(monkeypatch, fake, video):
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: fake)
    return yt_mod.upload({}, Ch(), "vid1", video, {"title": "Mi título", "description": "d", "tags": ["a"]})


def _row():
    with db.connect() as con:
        return dict(con.execute("SELECT * FROM publications").fetchone())


def test_crash_after_insert_then_retry_does_not_upload_twice(env, monkeypatch):
    tmp, video = env
    fake = FakeYT(crash_after_insert=True)
    with pytest.raises(KeyboardInterrupt):
        _run(monkeypatch, fake, video)
    assert fake.inserts == 1 and _row()["status"] == "uploading" and _row()["youtube_id"] is None
    fake.crash = False
    res = _run(monkeypatch, fake, video)                       # retry
    assert fake.inserts == 1                                    # no second videos.insert
    assert res["status"] == "duplicate" and res["youtube_id"] == "yt1"
    r = _row()
    assert r["status"] == "uploaded" and r["youtube_id"] == "yt1"
    assert "yan-" in str(fake.videos_store[0]["snippet"]["tags"])
    assert "ya existia" in (tmp / "alerts" / "alertas.log").read_text(encoding="utf-8")


def test_reconcile_by_title_when_no_marker(env, monkeypatch):
    tmp, video = env
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) "
                    "VALUES('vid1','ch','private',?, 'pending', 1000)", (yt_mod.sha256(video),))
    fake = FakeYT(existing=[{"id": "old", "snippet": {"title": "Mi título", "tags": [],
                                                      "publishedAt": "2099-01-01T00:00:00Z"}}])
    res = _run(monkeypatch, fake, video)
    assert fake.inserts == 0 and res["youtube_id"] == "old"


def test_same_title_published_before_the_pending_record_is_not_adopted(env, monkeypatch):
    tmp, video = env
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at) "
                    "VALUES('vid1','ch','private',?, 'pending', 4102444800)", (yt_mod.sha256(video),))  # year 2100
    fake = FakeYT(existing=[{"id": "old", "snippet": {"title": "Mi título", "tags": [],
                                                      "publishedAt": "2020-01-01T00:00:00Z"}}])
    res = _run(monkeypatch, fake, video)
    assert fake.inserts == 1 and res["status"] == "uploaded"


def test_reconcile_api_error_means_no_upload_and_alert(env, monkeypatch):
    tmp, video = env
    fake = FakeYT(list_error=RuntimeError("quota"))
    with pytest.raises(yt_mod.ReconcileError):
        _run(monkeypatch, fake, video)
    assert fake.inserts == 0 and _row()["status"] == "pending"
    assert "NO se sube" in (tmp / "alerts" / "alertas.log").read_text(encoding="utf-8")


def test_second_process_cannot_claim_a_file_in_flight(env, monkeypatch):
    tmp, video = env
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,privacy,file_sha256,status,created_at,locked_at) "
                    "VALUES('vid1','ch','private',?, 'uploading', 1, ?)", (yt_mod.sha256(video), db.now()))
    fake = FakeYT()
    res = _run(monkeypatch, fake, video)
    assert res["status"] == "in_progress" and fake.inserts == 0


def test_clean_upload_saves_id_and_marker(env, monkeypatch):
    tmp, video = env
    fake = FakeYT()
    res = _run(monkeypatch, fake, video)
    assert res["status"] == "uploaded" and fake.inserts == 1
    assert _row()["youtube_id"] == "yt1" and _row()["marker"].startswith("yan-")
