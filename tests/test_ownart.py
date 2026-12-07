"""Fondos propios y carátulas (ownart): sin red y sin ComfyUI."""
import json
from pathlib import Path

import pytest
from PIL import Image

from yan.production import genclips as gc, motion, ownart as o

EV = [{"title": "Los nominados a The Game Awards 2026", "extra": {"claims": [
    "Geoff Keighley presenta The Game Awards.", "Control Resonant/Resident Evil Requiem 6 y Phantom Blade Zero hasta 5.",
    "Ace Combat 8: Wings of Theve (Bandai Namco)", "GTA 6 acumula 8 en total."]}}]


def test_candidates_only_whole_names_from_the_sources():
    ev = o.evidence_text(EV)
    assert "The Game" not in o.candidates("En The Game Awards 2026 hay sorpresas.", ev)
    assert "Phantom Blade Zero" in o.candidates("Destaca Phantom Blade Zero este año.", ev)
    assert "Blade Zero" not in o.candidates("Destaca Phantom Blade Zero este año.", ev)
    assert o.candidates("GTA 6 manda.", ev) == ["Grand Theft Auto VI"]
    assert o.candidates("Super Mario Galaxy vuelve.", ev) == []          # not in the sources


def test_same_title_accepts_subtitles_but_not_editions():
    assert o.same_title("Ace Combat 8", "ACE COMBAT 8: WINGS OF THEVE")
    assert not o.same_title("Phantom Blade", "Phantom Blade Zero")
    assert not o.same_title("Ace Combat 8", "ACE COMBAT 8: Deluxe Edition")


def test_wikipedia_people_are_not_games(monkeypatch):
    def page(extract):
        return {"query": {"pages": {"1": {"title": "X Y", "extract": extract, "original": {"source": "http://a/b.png"}}}}}
    monkeypatch.setattr(o, "_json", lambda *a, **k: page("X Y is a Canadian video game journalist and presenter."))
    assert o._wikipedia("X Y") is None
    monkeypatch.setattr(o, "_json", lambda *a, **k: page("X Y is a 2026 action-adventure game developed by Z."))
    assert o._wikipedia("X Y")["title"] == "X Y"


def test_network_failure_is_not_cached_as_a_miss(monkeypatch, tmp_path):
    def boom(t):
        raise OSError("sin red")
    monkeypatch.setattr(o, "_steam", boom)
    assert o.find_cover("Phantom Blade Zero", tmp_path) is None
    assert not list(tmp_path.glob("*.json"))


def test_prompts_lose_game_names():
    llm = lambda p: json.dumps({"prompts": ["A city like Grand Theft Auto VI at dusk, neon"]})  # noqa: E731
    assert o.make_prompts(["x"], [""], ["Grand Theft Auto VI"], llm) == ["A city like at dusk, neon"]
    assert o.make_prompts(["x"], [""], [], lambda p: "nada", ["night city"]) == ["night city"]


def _cover(tmp_path):
    f = tmp_path / "c.img"
    Image.new("RGB", (600, 900), (200, 30, 30)).save(f, "PNG")
    return {"title": "Phantom Blade Zero", "path": str(f), "about": "wuxia", "credit": "carátula de PBZ © S-GAME (Steam)"}


def test_build_without_comfyui_still_gives_the_cover(monkeypatch, tmp_path):
    c = _cover(tmp_path)
    monkeypatch.setattr(o, "find_cover", lambda t, cache: c if t == "Phantom Blade Zero" else None)

    class Off:
        def system_stats(self):
            raise gc.GenClipsError("apagado")
    cfg = gc.GenClipsConfig(models={"flux1-schnell-fp8.safetensors": "apache-2.0"},
                            still_workflow=str(Path(__file__).parents[1] / "workflows/still_flux_schnell.json"))
    media, rep = o.build(["Destaca Phantom Blade Zero.", "Otra frase."], [{}, {}], set(), EV, {}, cfg, None,
                         tmp_path, tmp_path, True, Off())
    assert media[0]["cover"] == c["path"] and Path(media[0]["path"]).exists() and media[1] is None
    assert "S-GAME" in media[0]["credit"] and rep["images"] == 0 and rep["problem"] == "apagado"


@pytest.mark.parametrize("frame", [(1920, 1080), (1080, 1920)])
def test_cover_card_stays_on_screen_and_off_the_text(tmp_path, frame):
    style = {"font_bold": str(Path(__file__).parents[1] / "assets/fonts/Poppins-Bold.ttf")}
    ctx = motion.Ctx(frame, style)
    import random
    sc = motion.Statement(ctx, {"big": "Phantom Blade Zero", "small": "nominado", "cover": _cover(tmp_path)["path"]},
                          3.0, random.Random(1), 1)
    el = sc.els[-1]
    assert sc.cover is not None and 0 < el.cx - sc.cover.width / 2 and el.cx + sc.cover.width / 2 <= frame[0]
    if frame[0] > frame[1]:
        assert sc.x1 < el.cx - sc.cover.width / 2


def test_prompts_avoid_writing_and_spanish():
    assert "screen" not in o.scrub("a hall with giant screens and posters", [])
    calls = []

    def llm(p):
        calls.append(p)
        return json.dumps({"prompts": ["un salón con luces"] if len(calls) == 1 else ["a hall with warm lights"]})
    assert o.make_prompts(["x"], [""], [], llm) == ["a hall with warm lights"] and len(calls) == 2


def test_cover_matches_the_headline_or_stays_out():
    g, e = {"title": "Grand Theft Auto VI"}, {"title": "Resident Evil Requiem"}
    both = {g["title"]: g, e["title"]: e}
    assert o.pick_cover(both, {"big": "8", "small": "Nominaciones GTA 6"}) is g
    assert o.pick_cover(both, {"big": "12", "small": "Nominaciones Nintendo"}) is None
    assert o.pick_cover({e["title"]: e}, {"big": "12"}) is e
    assert o.pick_cover({}, {"big": "x"}) is None
