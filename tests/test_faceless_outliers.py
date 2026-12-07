"""Pure logic of the faceless small-channel outlier analysis (no network)."""
from datetime import datetime, timezone

from yan.research import faceless_outliers as fo


def test_outlier_small_channel_big_ratio():
    assert fo.is_outlier(50_000, 1_000)          # 50x
    assert not fo.is_outlier(5_000, 1_000)       # 5x and < 1M


def test_outlier_one_million_views_even_with_low_ratio():
    assert fo.is_outlier(1_200_000, 95_000)      # 12.6x
    assert fo.is_outlier(2_000_000, 99_000)


def test_big_channel_never_candidate():
    assert not fo.is_outlier(50_000_000, 100_000)
    assert not fo.is_outlier(50_000_000, 2_000_000)


def test_hidden_subscribers_not_candidate():
    assert not fo.is_outlier(5_000_000, None)


def test_metrics():
    now = datetime(2026, 12, 4, tzinfo=timezone.utc)
    m = fo.outlier_metrics(100_000, 2_000, "2026-11-24T00:00:00Z", now)
    assert m["ratio"] == 50.0
    assert m["views_per_day"] == 10_000
    m = fo.outlier_metrics(10, 0, None, now)     # zero subs -> divide by 1
    assert m["ratio"] == 10.0 and m["views_per_day"] is None


def test_duration_and_format():
    assert fo.parse_iso_duration("PT1H2M3S") == 3723
    assert fo.parse_iso_duration("PT45S") == 45
    assert fo.parse_iso_duration(None) is None
    assert fo.video_format(59) == "Short"
    assert fo.video_format(180) == "Short"
    assert fo.video_format(181) == "largo"
    assert fo.video_format(None) == "?"


def test_faceless_presenter_repeated_face():
    v, _ = fo.faceless_verdict(face_thumbs=10, analysed_thumbs=10, repeated_identity_thumbs=10,
                               avatar_face=False, avatar_matches_repeated=False, text_hints=[])
    assert v == "presentador"


def test_faceless_illustrated_history_without_repetition():
    v, _ = fo.faceless_verdict(face_thumbs=10, analysed_thumbs=10, repeated_identity_thumbs=1,
                               avatar_face=False, avatar_matches_repeated=False, text_hints=[])
    assert v == "faceless"


def test_faceless_doubtful_cases():
    assert fo.faceless_verdict(5, 10, 3, False, False, [])[0] == "dudoso"
    assert fo.faceless_verdict(0, 10, 0, False, False, ["reacción"])[0] == "dudoso"
    assert fo.faceless_verdict(0, 2, 0, False, False, [])[0] == "dudoso"


def test_text_hints_and_off_niche():
    assert "podcast" in fo.text_presenter_hints(["Mi podcast de historia"])
    assert fo.text_presenter_hints(["La historia del Imperio Romano"]) == []
    assert fo.off_niche("Don Omar - La Química (Remix)")
    assert not fo.off_niche("Cómo se construyó la Gran Pirámide")


def test_title_language():
    assert fo.title_language("Cómo Egipto construyó la Gran Pirámide") == "es"
    assert fo.title_language("The First Crusade") == "en"
    v_es = {"language": "es-MX", "title_lang": "en"}
    v_en = {"language": "en", "title_lang": "en"}
    v_loc = {"language": "pt-BR", "title_lang": "es"}   # Portuguese audio, title localised to Spanish by YouTube
    v_none = {"language": None, "title_lang": "es"}
    assert fo.spanish(v_es) and not fo.spanish(v_en) and not fo.spanish(v_loc) and fo.spanish(v_none)
    assert fo.title_language("Como um Leão Salvou o Homem que Roma Mandou Matar?") == "pt"


def test_select_top_filters_and_channel_dedupe():
    def v(i, ch, ratio, views, faceless="faceless", lang="es"):
        return {"video_id": str(i), "channel_id": ch, "ratio": ratio, "views": views, "faceless": faceless,
                "title_lang": lang, "language": lang, "off_niche": False}
    vids = [v(1, "a", 500, 2_000_000), v(2, "a", 400, 1_000_000), v(3, "a", 300, 900_000),
            v(4, "b", 100, 500_000, faceless="presentador"), v(5, "c", 50, 300_000, lang="en"),
            v(6, "d", 80, 800_000)]
    top = fo.select_top(vids, ("faceless",), "es", 10)
    ids = [t["video_id"] for t in top]
    assert ids == ["1", "2", "6"]          # max 2 per channel, presenter and English excluded


def test_apply_review_overrides_channel_and_video():
    result = {"niches": {"motor": {"videos": [
        {"video_id": "v1", "channel_id": "c1", "faceless": "faceless", "off_niche": False},
        {"video_id": "v2", "channel_id": "c2", "faceless": "presentador", "off_niche": False},
    ]}}, "channels_face": {"c1": {"faceless": "faceless"}}}
    review = {"channels": {"c1": {"faceless": "presentador", "note": "misma presentadora"},
                           "c2": {"faceless": "faceless", "note": "políticos, no presentador"}},
              "videos": {"v1": {"off_niche": True, "note": "fuera de nicho"}}}
    fo.apply_review(result, review)
    v1, v2 = result["niches"]["motor"]["videos"]
    assert v1["faceless"] == "presentador" and v1["faceless_auto"] == "faceless" and v1["off_niche"]
    assert v2["faceless"] == "faceless" and v2["faceless_auto"] == "presentador"
    assert result["channels_face"]["c1"]["faceless"] == "presentador"


def test_dedupe_channels():
    vids = [{"channel_id": "a"}, {"channel_id": "a"}, {"channel_id": "a"}, {"channel_id": "b"}]
    assert len(fo.dedupe_channels(vids, 2)) == 3
