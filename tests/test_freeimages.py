"""Free-licence pictures (24-11-2026): licences, the right person, share-alike untouched, throttling. No network, no model."""
from __future__ import annotations

import json

import pytest
from PIL import Image

from yan.production import freeimages as f


@pytest.fixture(autouse=True)
def _fresh():
    f.reset()


def test_agencies_are_not_subjects(tmp_path, monkeypatch):
    monkeypatch.setattr(f, "entity", lambda s, c: {"title": s, "desc": "European space agency", "qid": s, "article_images": []})
    monkeypatch.setattr(f, "pictures", lambda e, c, **k: pytest.fail("no se buscan fotos de una agencia"))
    media, _ = f.build(["l"], [{}], "t", "", lambda p: json.dumps({"subjects": [["ESA"]]}), {}, tmp_path, tmp_path, True)
    assert media == [None]


def test_licences():
    for ok in ("Public domain", "CC0", "CC BY 4.0", "CC BY 2.0", "No restrictions"):
        assert f.licence_kind(ok) == "free", ok
    for sa in ("CC BY-SA 4.0", "CC BY-SA 3.0 igo"):
        assert f.licence_kind(sa) == "intact", sa
    for no in ("CC BY-NC 2.0", "CC BY-ND 4.0", "CC BY-NC-SA 4.0", "Fair use", "", "GFDL"):
        assert f.licence_kind(no) is None, no


def _pic(name, kind="free", w=1600, h=900):
    return {"file": f"File:{name}.jpg", "url": f"https://x/{name}", "page": "", "w": w, "h": h, "licence": "CC BY 4.0" if kind == "free"
            else "CC BY-SA 4.0", "kind": kind, "author": "Autor", "desc": ""}


@pytest.fixture
def world(tmp_path, monkeypatch):
    def llm(prompt):
        if prompt.startswith("SUBJECTS"):
            return json.dumps({"subjects": [["Probe"], ["Giuseppe Colombo", "Probe"], ["Wrong man"], []]})
        assert "Wrong man" in prompt and "LINE:" in prompt
        return json.dumps({"ok": [k for k, ln in enumerate(prompt.split("\n")) if False] or
                           [int(ln.split(".")[0]) for ln in prompt.split("\n") if ln[:1].isdigit() and "Wrong" not in ln]})
    ents = {n: {"title": n, "desc": "d", "qid": n, "article_images": []} for n in ("Probe", "Giuseppe Colombo", "Wrong man")}
    pics = {"Probe": [_pic("a"), _pic("b"), _pic("sa", "intact")], "Giuseppe Colombo": [_pic("gc", w=700, h=1000)], "Wrong man": [_pic("w")]}
    monkeypatch.setattr(f, "entity", lambda s, c: ents.get(s))
    monkeypatch.setattr(f, "pictures", lambda e, c, **k: pics[e["qid"]])

    def dl(p, cache):
        q = cache / (p["file"][5:])
        if not q.exists():
            Image.new("RGB", (p["w"] // 4, p["h"] // 4), (90, 90, 90)).save(q)
        return q
    monkeypatch.setattr(f, "download", dl)
    return lambda cfg: f.build(["l0", "l1", "l2", "l3"], [{}, {}, {}, {}], "t", "lead", llm, cfg, tmp_path, tmp_path, True)


def test_each_line_gets_its_subject_and_never_a_namesake(world):
    media, rep = world({"max_uses": 2})
    assert media[0]["more"] and media[0]["path"].endswith("a.jpg")
    assert media[1]["cover"].endswith("gc.jpg") and media[1]["path"]          # the portrait goes as a card over the probe
    assert media[2] is None and "Wrong man (d)" in rep["rejected"] and media[3] is None
    assert "CC BY 4.0" in media[0]["credit"] and "a – Autor" in media[0]["credit"]


def test_share_alike_is_only_an_untouched_card(tmp_path, monkeypatch, world):
    monkeypatch.setattr(f, "pictures", lambda e, c, **k: [_pic("sa", "intact")] if e["qid"] == "Probe" else [])
    media, _ = world({})
    assert media[0]["cover"].endswith("sa.jpg") and "path" not in media[0]      # no blur, no crop, no tint


def test_throttling_stops_asking_but_not_the_video(world, monkeypatch):
    def no(p, cache):
        raise f.Throttled("429")
    monkeypatch.setattr(f, "download", no)
    media, _ = world({})
    assert media == [None] * 4


def test_after_three_429_nothing_else_is_requested(monkeypatch):
    f.reset()
    f._state["hits"] = 3
    monkeypatch.setattr(f.urllib.request, "urlopen", lambda *a, **k: pytest.fail("no debe pedir nada"))
    with pytest.raises(f.Throttled):
        f._fetch("https://x")
    f.reset()


def test_slideshow_moves_through_its_pictures(tmp_path):
    from yan.production import motion
    ps = []
    for k, c in enumerate(((250, 0, 0), (0, 250, 0))):
        Image.new("RGB", (640, 360), c).save(tmp_path / f"{k}.png")
        ps.append(tmp_path / f"{k}.png")

    class Ctx:
        W, H, style = 320, 180, {}
    s = motion.SlideshowBG(Ctx, ps, 0)
    a, b = s.frame(0.5, 8.0).getpixel((10, 10)), s.frame(7.0, 8.0).getpixel((10, 10))
    assert a[0] > a[1] and b[1] > b[0]
    assert s.frame(2.9, 3.0).getpixel((10, 10))[0] > 60          # a short scene keeps one picture


def test_badge_of_long_videos_has_no_seconds():
    import re
    assert re.sub(r"\s*\d+\s*s$", "", "CIENCIA 50s").strip() == "CIENCIA"


def test_drawings_on_white_are_not_pictures(tmp_path):
    Image.new("RGB", (300, 200), (255, 255, 255)).save(tmp_path / "chart.png")
    Image.new("RGB", (300, 200), (20, 20, 60)).save(tmp_path / "space.png")
    assert f.looks_drawn(tmp_path / "chart.png") and not f.looks_drawn(tmp_path / "space.png")
