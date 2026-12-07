"""Captions upload after a new YouTube upload + category/playlist proposal code (mocked API, no network)."""
import pytest

from yan import db
from yan.publish import captions as cap
from yan.publish import organize as org
from yan.publish import youtube as yt_mod

KARAOKE = """1
00:00:00,250 --> 00:00:01,870
Tras recorrer casi 10.000

2
00:00:01,870 --> 00:00:03,530
millones de kilómetros,

3
00:00:03,530 --> 00:00:05,500
BepiColombo llegó a Mercurio.

4
00:00:05,520 --> 00:00:07,000
La misión sigue.
"""


class _Ex:
    def __init__(self, exc=None):
        self.exc = exc

    def execute(self):
        if self.exc:
            raise self.exc
        return {}


class FakeYT:
    def __init__(self, cap_error=None, pl_error=None):
        self.cap_error, self.pl_error = cap_error, pl_error
        self.captions_calls, self.playlist_calls, self.inserts = [], [], 0

    def channels(self):
        class C:
            def list(s, **kw):
                class R:
                    def execute(s2):
                        return {"items": [{"id": "UC1", "snippet": {"title": "t"},
                                           "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]}
                return R()
        return C()

    def playlistItems(self):
        outer = self

        class P:
            def list(s, **kw):
                class R:
                    def execute(s2):
                        return {"items": []}
                return R()

            def insert(s, part, body):
                outer.playlist_calls.append(body)
                return _Ex(outer.pl_error)
        return P()

    def videos(self):
        outer = self

        class V:
            def list(s, part, id):
                class R:
                    def execute(s2):
                        return {"items": []}
                return R()

            def insert(s, part, body, media_body):
                outer.inserts += 1
                outer.body = body

                class R:
                    def next_chunk(s2):
                        return None, {"id": "yt1", "status": {"privacyStatus": "private"}}
                return R()
        return V()

    def captions(self):
        outer = self

        class K:
            def insert(s, part, body, media_body):
                outer.captions_calls.append(body)
                return _Ex(outer.cap_error)
        return K()


class Ch:
    slug = "ch"
    language = "es"
    secrets_dir = None

    def get(self, *a):
        if a == ("publish",):
            return {"category_id": "28"}
        return {"channel_id": "UC1"}[a[1]] if len(a) > 1 else {}


class Creds:
    def __init__(self, scopes):
        self.scopes = scopes


@pytest.fixture
def env(tmp_path, monkeypatch):
    import yan.config as cfg
    monkeypatch.setattr(cfg, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(db, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(yt_mod, "credentials", lambda ch: Creds([cap.SCOPE]))
    monkeypatch.setattr(yt_mod, "check_gates", lambda *a, **k: None)
    import googleapiclient.http as http
    monkeypatch.setattr(http, "MediaFileUpload", lambda *a, **k: object())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"video-bytes")
    run = tmp_path / "run"
    run.mkdir()
    (run / "captions.srt").write_text(KARAOKE, encoding="utf-8")
    return tmp_path, video, run


def _up(monkeypatch, fake, video, run, settings, seo=None, kind="short"):
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: fake)
    seo = seo or {"title": "Mi título", "description": "d", "tags": ["a"], "kind": kind}
    return yt_mod.upload(settings, Ch(), "vid1", video, seo, out_dir=run)


ON = {"publish": {"captions": {"enabled": True}}}


def test_karaoke_cues_become_readable_blocks():
    srt = cap.build_upload_srt  # noqa: F841
    cues = cap.merge_cues(cap.parse_srt(KARAOKE))
    assert len(cues) == 2                                    # one sentence, then "La misión sigue."
    assert cues[0][2].startswith("Tras recorrer") and cues[0][2].endswith("Mercurio.")
    assert cap.wrap("a" * 30 + " " + "b" * 30).count("\n") == 1


def test_plain_text_for_the_website():
    paras = cap.plain_text(KARAOKE)
    assert paras == ["Tras recorrer casi 10.000 millones de kilómetros, BepiColombo llegó a Mercurio. La misión sigue."]


def test_captions_uploaded_after_new_video(env, monkeypatch):
    tmp, video, run = env
    fake = FakeYT()
    res = _up(monkeypatch, fake, video, run, ON)
    assert res["status"] == "uploaded" and res["captions"] == "uploaded"
    assert fake.captions_calls[0]["snippet"] == {"videoId": "yt1", "language": "es", "name": "Español", "isDraft": False}
    text = (run / "captions_upload.srt").read_text(encoding="utf-8")
    assert text.startswith("1\n00:00:00,250 --> 00:00:05,500\n")
    with db.connect() as con:
        assert db.usage_today(con, "youtube_data") == 400


def test_captions_failure_never_blocks_the_upload(env, monkeypatch):
    tmp, video, run = env
    fake = FakeYT(cap_error=RuntimeError("quotaExceeded 403"))
    res = _up(monkeypatch, fake, video, run, ON)
    assert res["status"] == "uploaded" and res["youtube_id"] == "yt1"
    assert res["captions"].startswith("failed")
    with db.connect() as con:
        row = con.execute("SELECT status, youtube_id FROM publications").fetchone()
        assert row["status"] == "uploaded" and row["youtube_id"] == "yt1"
        assert db.usage_today(con, "captions_blocked") == 1
    assert "subtitulos no subidos" in (tmp / "alerts" / "alertas.log").read_text(encoding="utf-8")


def test_after_a_quota_failure_the_rest_of_the_day_is_skipped(env, monkeypatch):
    tmp, video, run = env
    with db.connect() as con:
        db.add_usage(con, "captions_blocked", 1)
    fake = FakeYT()
    res = _up(monkeypatch, fake, video, run, ON)
    assert res["captions"].startswith("skipped") and fake.captions_calls == []


def test_missing_scope_is_reported_and_skipped(env, monkeypatch):
    tmp, video, run = env
    monkeypatch.setattr(yt_mod, "credentials", lambda ch: Creds(["https://www.googleapis.com/auth/youtube.upload"]))
    fake = FakeYT()
    res = _up(monkeypatch, fake, video, run, ON)
    assert res["status"] == "uploaded" and "force-ssl" in res["captions"] and fake.captions_calls == []


def test_daily_ceiling_longs_have_priority_over_shorts(env, monkeypatch):
    tmp, video, run = env
    with db.connect() as con:
        db.add_usage(con, "youtube_data", 5000)               # short ceiling 5000 reached, long ceiling 8000 not
    fake = FakeYT()
    assert _up(monkeypatch, fake, video, run, ON, kind="short")["captions"].startswith("skipped: cuota")
    video2 = tmp / "v2.mp4"
    video2.write_bytes(b"other-bytes")
    fake2 = FakeYT()
    import googleapiclient.discovery as disc
    monkeypatch.setattr(disc, "build", lambda *a, **k: fake2)
    res = yt_mod.upload(ON, Ch(), "vid2", video2, {"title": "Largo", "description": "d", "tags": [], "kind": "long"},
                        out_dir=run)
    assert res["captions"] == "uploaded"


def test_disabled_or_no_run_dir_does_nothing(env, monkeypatch):
    tmp, video, run = env
    fake = FakeYT()
    assert _up(monkeypatch, fake, video, run, {})["captions"] == "disabled"
    assert fake.captions_calls == []


# ------------------------------------------------------------------ category / playlists (disabled by default)
@pytest.mark.parametrize("default,title,desc,want", [
    ("28", "Informe UCO 180/2026: qué dice sobre Pedro Sánchez", "", "25"),
    ("28", "GTA VI: ¿Cumplirá las expectativas?", "", "20"),
    ("28", "9 Juegos Nuevos en Game Pass", "", "20"),
    ("20", "¿GTA VI te insensibiliza?", "", "20"),
    ("28", "IA en Minecraft: la burocracia surge", "", "28"),          # AI paper, not a gaming title
    ("2", "El Tank 300 llega a España con 408 CV", "", "2"),
    ("27", "El Gobierno de Carlos V y sus alianzas", "", "27"),          # history stays history
    ("15", "El 80% de los perros se sienten incómodos", "", "15"),
])
def test_category_rules(default, title, desc, want):
    assert org.category_for(default, title, desc) == want


def test_organize_is_off_by_default_and_uploads_are_unchanged(env, monkeypatch):
    tmp, video, run = env
    fake = FakeYT()
    res = _up(monkeypatch, fake, video, run, {}, seo={"title": "GTA VI: precio", "description": "d", "tags": ["a"]})
    assert fake.body["snippet"]["categoryId"] == "28"
    assert res["playlists"] == "disabled" and fake.playlist_calls == []


def test_organize_enabled_sets_category_and_adds_playlists(env, monkeypatch):
    tmp, video, run = env
    s = {"publish": {"organize": {"enabled": True, "playlists": {"ch": "PL_TEMA"},
                                  "series": [{"pattern": "GTA", "playlist_id": "PL_GTA"}]}}}
    fake = FakeYT()
    res = _up(monkeypatch, fake, video, run, s, seo={"title": "GTA VI: precio", "description": "d", "tags": ["a"]})
    assert fake.body["snippet"]["categoryId"] == "20"
    assert [c["snippet"]["playlistId"] for c in fake.playlist_calls] == ["PL_TEMA", "PL_GTA"]
    assert res["playlists"] == "added to 2 playlist(s)"
    with db.connect() as con:
        assert db.usage_today(con, "youtube_data") == 100


def test_playlist_failure_never_blocks(env, monkeypatch):
    tmp, video, run = env
    s = {"publish": {"organize": {"enabled": True, "playlists": {"ch": "PL_TEMA"}}}}
    fake = FakeYT(pl_error=RuntimeError("boom"))
    res = _up(monkeypatch, fake, video, run, s)
    assert res["status"] == "uploaded" and res["playlists"].startswith("failed")
def test_cfg_merges_series_from_backfill_file(tmp_path, monkeypatch):
    from yan.publish import organize
    monkeypatch.setattr(organize, "_series_file", lambda: [{"pattern": r"\bGTA\b", "playlist_id": "PLX"}])
    c = organize.cfg({"publish": {"organize": {"enabled": True, "playlists": {"games-es": "PLG"}}}})
    assert organize.playlists_for(c, "games-es", "GTA 6: trucos") == ["PLG", "PLX"]
    assert organize.playlists_for(c, "games-es", "Otro juego") == ["PLG"]
