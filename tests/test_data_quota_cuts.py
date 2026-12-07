"""Safe YouTube Data API quota cuts: skip calls at the 10 000 cap, cache reconcile and search."""
import json
import time

import pytest

from yan import db
from yan.publish import youtube as yt_mod
from yan.research.collectors import YouTubeAPI
from yan.research.base import Signal


@pytest.fixture
def env(tmp_path, monkeypatch):
    import yan.config as cfg
    monkeypatch.setattr(cfg, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "data_dir", lambda: tmp_path)
    return tmp_path


def test_can_spend_data_respects_cap_and_blocked_flag(env):
    with db.connect() as con:
        assert db.can_spend_data(con, 50) is True
        db.add_usage(con, "youtube_data", 9951)
        assert db.can_spend_data(con, 50) is False
        assert db.can_spend_data(con, 49) is True
        db.mark_data_quota_blocked(con)
        assert db.can_spend_data(con, 1) is False


class _Ex:
    def __init__(self, v=None, exc=None):
        self.v, self.exc = v, exc

    def execute(self):
        if self.exc:
            raise self.exc
        return self.v


class FakePlaylist:
    def __init__(self):
        self.list_calls = 0
        self.video_calls = 0
        self.pages = [
            {"items": [{"contentDetails": {"videoId": "a"}}, {"contentDetails": {"videoId": "b"}}],
             "nextPageToken": "p2"},
            {"items": [{"contentDetails": {"videoId": "c"}}]},
        ]
        self.video_store = {
            "a": {"id": "a", "snippet": {"title": "A", "tags": [], "publishedAt": "2026-01-01T00:00:00Z"}},
            "b": {"id": "b", "snippet": {"title": "B", "tags": ["yan-abc"], "publishedAt": "2026-01-02T00:00:00Z"}},
            "c": {"id": "c", "snippet": {"title": "C", "tags": [], "publishedAt": "2026-01-03T00:00:00Z"}},
        }

    def playlistItems(self):
        outer = self

        class P:
            def list(self, **kw):
                outer.list_calls += 1
                idx = 1 if kw.get("pageToken") == "p2" else 0
                return _Ex(outer.pages[idx])
        return P()

    def videos(self):
        outer = self

        class V:
            def list(self, part, id):
                outer.video_calls += 1
                want = id.split(",")
                return _Ex({"items": [outer.video_store[i] for i in want if i in outer.video_store]})
        return V()


def test_find_existing_second_call_only_refreshes_page_one(env):
    yt = FakePlaylist()
    found = yt_mod.find_existing(yt, "UU1", "B", "yan-abc", None, set())
    assert found == "b"
    assert yt.list_calls == 2 and yt.video_calls == 1  # two playlist pages, one videos.list (3 ids < 50)
    yt.list_calls = yt.video_calls = 0
    found2 = yt_mod.find_existing(yt, "UU1", "B", "yan-abc", None, set())
    assert found2 == "b"
    assert yt.list_calls == 1 and yt.video_calls == 1  # cache hit: only page 1
    with db.connect() as con:
        assert db.usage_today(con, "youtube_data_reads") == 2 + 1 + 1 + 1


def test_thumbnail_skipped_when_quota_exhausted(env, monkeypatch):
    from tests.test_upload_idempotente import FakeYT, Ch, _run

    monkeypatch.setattr(yt_mod, "credentials", lambda ch: None)
    monkeypatch.setattr(yt_mod, "check_gates", lambda *a, **k: None)
    import googleapiclient.http as http
    monkeypatch.setattr(http, "MediaFileUpload", lambda *a, **k: object())
    video = env / "v.mp4"
    video.write_bytes(b"video-bytes")
    thumb = env / "t.jpg"
    thumb.write_bytes(b"jpg")
    with db.connect() as con:
        db.add_usage(con, "youtube_data", 10_000)

    class FakeThumb(FakeYT):
        def __init__(self):
            super().__init__()
            self.thumb_calls = 0

        def thumbnails(self):
            outer = self

            class T:
                def set(self, **kw):
                    outer.thumb_calls += 1
                    return _Ex({})
            return T()

    fake = FakeThumb()
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: fake)
    res = yt_mod.upload({}, Ch(), "vid1", video, {"title": "T", "description": "d", "tags": [],
                                                  "thumbnail": str(thumb)})
    assert res["status"] == "uploaded"
    assert res.get("thumbnail") == "skipped: cuota diaria"
    assert fake.thumb_calls == 0


class _Ch:
    slug = "ciencia-es"
    language = "es"

    def get(self, *a):
        if a[:2] == ("research", "youtube"):
            return {"max_searches_per_run": 2, "cache_hours": 24, "region": "ES"}
        if a[:2] == ("research", "seed_topics"):
            return ["tema uno", "tema dos"]
        return {}


def test_youtube_api_collect_caches_for_the_day(env, monkeypatch):
    calls = []

    def fake_get(url, headers=None, timeout=30):
        calls.append(url)
        if "search?" in url:
            return json.dumps({"items": [{"id": {"videoId": "v1"}}]}).encode()
        # videos.list (popular or details)
        return json.dumps({"items": [{"id": "v1", "snippet": {"title": "Hola", "publishedAt": "2026-12-01",
                                                               "channelTitle": "c", "channelId": "UC"},
                                       "statistics": {"viewCount": "10"},
                                       "contentDetails": {"duration": "PT15S"}}]}).encode()

    monkeypatch.setattr("yan.research.collectors._get", fake_get)
    monkeypatch.delenv("YAN_YT_API_KEY", raising=False)
    monkeypatch.setenv("YAN_YT_API_KEY", "test-key-not-a-secret")
    api = YouTubeAPI(_Ch(), {})
    first = api.collect()
    n = len(calls)
    assert n >= 1 and first
    second = api.collect()
    assert len(calls) == n  # cache: no new HTTP
    assert [s.title for s in second] == [s.title for s in first]
    with db.connect() as con:
        used = db.usage_today(con, "youtube_data")
    assert used >= 1
    # third collect after expiry would call again; not asserted here


def test_youtube_api_skips_search_when_quota_exhausted(env, monkeypatch):
    calls = []

    def fake_get(url, headers=None, timeout=30):
        calls.append(url)
        return json.dumps({"items": []}).encode()

    monkeypatch.setattr("yan.research.collectors._get", fake_get)
    monkeypatch.setenv("YAN_YT_API_KEY", "test-key-not-a-secret")
    with db.connect() as con:
        db.add_usage(con, "youtube_data", 9950)  # 50 left: popular (1) ok, search (100) not
    api = YouTubeAPI(_Ch(), {})
    api.collect()
    assert any("videos?" in u and "chart=mostPopular" in u for u in calls)
    assert not any("search?" in u for u in calls)


def test_analytics_sync_skips_data_api_when_quota_exhausted(tmp_path, monkeypatch):
    from tests.test_analytics_sync_report import _seed_env, _FakeYouTubeData, _FakeAnalytics, _FakeReporting

    st, dbmod, an_sync, _, _, _ = _seed_env(tmp_path, monkeypatch)
    with dbmod.connect() as con:
        dbmod.add_usage(con, "youtube_data", 10_000)
    yt = _FakeYouTubeData([])
    res = an_sync.sync(st=st, yt_svc=yt, yta_svc=_FakeAnalytics(),
                       ytr_svc=_FakeReporting(csv_text="date,channel_id,video_id\n"))
    assert yt.calls == 0
    assert "cuota diaria" in (res.get("data_api") or {}).get("error", "")
