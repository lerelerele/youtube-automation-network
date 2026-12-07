"""Música de fondo del dueño (04-12-2026): selección por nicho/energía, rotación, nivel relativo a la voz y montaje."""
import json
from pathlib import Path

import pytest

from yan.production import background_music as bgm
from yan.production import compose as cmp

TRACKS = [
    {"file": "a_suave.wav", "energy": "suave"},
    {"file": "b_suave.wav", "energy": "suave"},
    {"file": "c_media.wav", "energy": "media"},
    {"file": "d_energica.wav", "energy": "energica"},
    {"file": "e_energica.wav", "energy": "energica"},
]


@pytest.fixture
def lib(tmp_path, monkeypatch):
    folder = tmp_path / "owner"
    folder.mkdir()
    for t in TRACKS:
        (folder / t["file"]).write_bytes(b"RIFF")
    (folder / "manifest.json").write_text(json.dumps({"tracks": TRACKS}), encoding="utf-8")
    monkeypatch.setattr(bgm, "data_dir", lambda: tmp_path)
    return folder


def cfg(folder, enabled=True, **kw):
    return {"audio": {"background_music": {"enabled": enabled, "folder": str(folder), **kw}}}


STYLE = {"font_bold": "assets/fonts/Poppins-Bold.ttf", "music_volume": 0.2, "sfx_volume": 0.55}


def test_disabled_by_default(lib):
    assert bgm.enabled({}) is False
    assert bgm.select({}, "historia-es") is None
    assert bgm.select(cfg(lib, enabled=False), "historia-es") is None


@pytest.mark.parametrize("slug,niche", [
    ("historia-es", "historia"), ("naturaleza-es", "naturaleza"), ("motor-es", "motor"),
    ("tech-es-largo", "tech"), ("games-es", "games"), ("cocina-es", "default"),
])
def test_niche_from_slug(slug, niche):
    assert bgm.niche_of(slug, bgm.DEFAULTS["niches"]) == niche


def test_niche_energy_mapping_and_rotation(lib):
    c = cfg(lib)
    picks = [bgm.select(c, "historia-es") for _ in range(4)]
    assert {p["energy"] for p in picks} <= {"suave", "media"}
    assert [p["file"] for p in picks] == ["a_suave.wav", "b_suave.wav", "c_media.wav", "a_suave.wav"]
    motor = [bgm.select(c, "motor-es")["file"] for _ in range(3)]
    assert motor == ["d_energica.wav", "e_energica.wav", "d_energica.wav"]
    assert all(p["background_music"] for p in picks)


def test_custom_mapping_in_settings(lib):
    c = cfg(lib, niches={"historia": ["energica"]})
    assert bgm.select(c, "historia-es")["energy"] == "energica"


def test_empty_group_falls_back_to_all_tracks(lib):
    c = cfg(lib, niches={"motor": ["suave"]})
    # remove soft tracks: motor asks for suave but there are none -> whole library
    for f in ("a_suave.wav", "b_suave.wav"):
        (lib / f).unlink()
    p = bgm.select(c, "motor-es")
    assert p["fallback_all_tracks"] is True
    assert p["file"] in {"c_media.wav", "d_energica.wav", "e_energica.wav"}


def test_no_tracks_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(bgm, "data_dir", lambda: tmp_path)
    assert bgm.select(cfg(tmp_path / "missing"), "historia-es") is None


@pytest.mark.parametrize("level", [-27.0, -22.0, -16.0])
def test_gain_puts_music_level_db_below_voice(monkeypatch, tmp_path, level):
    lufs = {"voice.wav": -16.0, "song.wav": -11.0}
    monkeypatch.setattr(bgm, "integrated_lufs", lambda p: lufs[Path(p).name])
    g = bgm.gain_db(tmp_path / "voice.wav", tmp_path / "song.wav", level)
    # music after gain: -11 + g ; voice -16 ; difference must be `level`
    assert (-11.0 + g["gain_db"]) - (-16.0) == pytest.approx(level)
    g2 = bgm.gain_db(tmp_path / "voice.wav", tmp_path / "song.wav", level, track_lufs=-11.0)
    assert g2["gain_db"] == g["gain_db"]


def test_default_level_and_gentle_ducking():
    d = bgm.DEFAULTS
    assert d["level_db"] == -22.0
    assert d["ducking"] is True
    assert d["duck_ratio"] == 4


def _fc(args):
    return args[args.index("-filter_complex") + 1]


def test_mux_args_unchanged_without_bg():
    a = cmp.mux_args(Path("voice.wav"), Path("music.wav"), Path("sfx.wav"), Path("c.ass"), STYLE, 40.0)
    b = cmp.mux_args(Path("voice.wav"), Path("music.wav"), Path("sfx.wav"), Path("c.ass"), STYLE, 40.0, bg=None)
    assert a == b
    fc = _fc(a)
    assert "volume=0.2[m]" in fc
    assert "sidechaincompress=threshold=0.03:ratio=8:attack=20:release=350[md]" in fc
    assert "afade" not in fc


def test_mux_args_with_bg_level_fades_ducking():
    bg = {"gain_db": -31.5, "fade_in_s": 1.5, "fade_out_s": 3.0, "ducking": True,
          "duck_threshold": 0.03, "duck_ratio": 6, "duck_attack_ms": 20, "duck_release_ms": 400}
    fc = _fc(cmp.mux_args(Path("voice.wav"), Path("song.wav"), Path("sfx.wav"), Path("c.ass"), STYLE, 40.0, bg=bg))
    assert "volume=-31.50dB" in fc
    assert "afade=t=in:st=0:d=1.500" in fc
    assert "afade=t=out:st=37.000:d=3.000" in fc
    assert "sidechaincompress=threshold=0.03:ratio=6" in fc
    assert "[vo][md][fx]amix=inputs=3" in fc


def test_mux_args_with_bg_without_ducking():
    bg = {"gain_db": -28.0, "ducking": False}
    fc = _fc(cmp.mux_args(Path("voice.wav"), Path("song.wav"), Path("sfx.wav"), Path("c.ass"), STYLE, 40.0, bg=bg))
    assert "sidechaincompress" not in fc
    assert "[m]anull[md]" in fc
