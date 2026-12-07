"""03-12-2026 (dueño, muestra de 95 Shorts atípicos): tres patrones de título de los Shorts."""
import json
from pathlib import Path

from yan.config import load_channel, settings
from yan.content import script as scr
from yan.content.hooks import lint_title
from yan.content import titles as T

ROOT = Path(__file__).resolve().parent.parent
RESEARCH = ROOT / "channels/tech-es/research/2026-11-15_ram.json"
SCRIPT = ROOT / "channels/tech-es/research/2026-11-15_ram.script.json"

Q = "¿Por qué la memoria RAM está tan cara en 2026?"
FACT = "El ser vivo más antiguo del mundo está en España"
VIS = "Así es como se vuelve flexible este circuito"
FILM = "Filmó el Sol durante 3 años"


def _signals():
    d = json.loads(RESEARCH.read_text(encoding="utf-8"))
    return [{"title": s["title"], "url": s["url"], "published_at": s.get("published_at", ""),
             "metrics": {}, "extra": {"claims": s.get("claims", [])}} for s in d["signals"]]


# ------------------------------------------------------------------ detection
def test_three_patterns_are_recognised():
    assert T.title_pattern(Q) == "curiosidad"
    assert T.title_pattern("¿Qué pasaría si se acaba la memoria RAM?") == "curiosidad"
    assert T.title_pattern("¿Sabían los romanos lo que hacían?") == "curiosidad"
    assert T.title_pattern(FACT) == "hecho_insolito"
    assert T.title_pattern("Hallazgo de una tumba medieval en Rusia") == "hecho_insolito"
    assert T.title_pattern(VIS) == "promesa_visual"
    assert T.title_pattern("Observa cómo se vuelve flexible este circuito") == "promesa_visual"
    assert T.title_pattern(FILM) == "promesa_visual"
    assert T.title_pattern("¿Vale la pena este televisor?") is None          # review question, not curiosity
    assert T.title_pattern("Ahorro de 63 € en PS Store") is None
    assert T.title_pattern("Why is Google called Google?", "en") == "curiosidad"


def test_linter_without_kwargs_is_unchanged():
    r = lint_title("Por qué la RAM está tan cara en 2026", "¿QUIÉN PAGA?", "es")
    assert r["score"] >= 90 and not r["issues"] and "pattern" not in r


def test_bonus_is_order_only_and_can_be_switched_off():
    r = lint_title(Q, None, "es", st={"titles": {}})
    assert r["pattern"] == "curiosidad" and r["score"] == r["base_score"] + r["pattern_bonus"]
    off = lint_title(Q, None, "es", st={"titles": {"pattern_bonus": 0}})
    assert "pattern" not in off and off["score"] == r["base_score"]
    assert settings()["titles"]["pattern_bonus"] == 30


def test_shouting_gets_no_bonus():
    t = "MEDIEVAL TOMB DISCOVERED IN RUSSIA: hallazgo insólito"
    # three+ ALL-CAPS words: no bonus even if it looks like an unusual fact
    r = lint_title(t, None, "es", st={"titles": {}})
    assert r.get("pattern_rejected") == "mayúsculas abusivas" or T.shouting(t)
    assert r.get("pattern_bonus") in (None, 0)


def test_unusual_fact_must_be_supported_by_the_script():
    ev = {"narration": ["El ser vivo más antiguo del mundo está en un bosque de España."],
          "signals": [{"title": "Un olivo milenario", "extra": {"claims": ["el ser vivo más antiguo está en España"]}}]}
    ok = lint_title(FACT, None, "es", evidence=ev, st={"titles": {}})
    assert ok["pattern"] == "hecho_insolito" and ok.get("pattern_bonus", 0) > 0
    bad = lint_title(FACT, None, "es", evidence={"narration": ["La memoria RAM subió un 369%."], "signals": []},
                     st={"titles": {}})
    assert bad.get("pattern_rejected") and "pattern_bonus" not in bad


# ------------------------------------------------------------------ visual promise / real footage
def test_has_real_footage_ignores_stills_and_ai():
    assert not T.has_real_footage({"media": [{"kind": "image", "provider": "pexels"}]})
    assert not T.has_real_footage({"media": [{"kind": "video", "source": "genclips", "credit": "planos generados con IA"}]})
    assert not T.has_real_footage({"media": [{"kind": "image", "provider": "ownart"}]})
    assert not T.has_real_footage({"media": [{"kind": "video", "provider": "comfyui"}]})
    assert T.has_real_footage({"media": [{"kind": "video", "provider": "pexels_video", "credit": "Pexels"}]})
    assert T.has_real_footage({"media": [{"kind": "video", "provider": "local", "path": "assets/broll/sun.mp4"}]})


def test_visual_promise_is_discarded_without_a_real_clip_and_rewarded_with_one():
    no = lint_title(VIS, None, "es", has_real_footage=False, st={"titles": {}})
    assert no["discarded"] and no["score"] < no["base_score"]
    unknown = lint_title(VIS, None, "es", has_real_footage=None, st={"titles": {}})
    assert not unknown.get("discarded") and "pattern_bonus" not in unknown
    yes = lint_title(VIS, None, "es", has_real_footage=True, st={"titles": {}})
    assert yes["pattern"] == "promesa_visual" and yes["score"] == yes["base_score"] + yes["pattern_bonus"]


def test_rank_picks_a_supported_pattern_over_a_plain_title_and_drops_visual_without_clip():
    plain = "La memoria RAM está cara en 2026"
    ev = {"narration": ["El ser vivo más antiguo del mundo está en España y la RAM subió."],
          "signals": [{"title": "Un olivo milenario en España", "extra": {"claims": []}}]}
    ranked = T.rank_titles([plain, FACT], None, "es", evidence=ev, has_real_footage=False, st={"titles": {}})
    assert ranked[0]["title"] == FACT and ranked[0]["pattern"] == "hecho_insolito"
    vis_first = T.rank_titles([VIS, Q], None, "es", has_real_footage=False, st={"titles": {}})
    assert vis_first[0]["title"] == Q and vis_first[0]["pattern"] == "curiosidad"
    assert vis_first[-1]["title"] == VIS and vis_first[-1].get("discarded")


# ------------------------------------------------------------------ prompt + finalize + long videos
def test_short_prompt_lists_the_three_patterns_long_does_not():
    ch = load_channel("tech-es")
    p = scr.build_prompt(ch, {"topic": "RAM", "angle": ""}, _signals())
    assert "¿Por qué…?" in p and "El ser vivo más antiguo" in p and "Así es como" in p
    from yan import teaser
    lp = scr.build_prompt(teaser.long_channel(ch), {"topic": "RAM", "angle": ""}, _signals())
    assert "Así es como" not in lp


def test_finalize_of_a_short_prefers_a_curiosity_title():
    ch = load_channel("tech-es")
    s = json.loads(SCRIPT.read_text(encoding="utf-8"))
    # keep the fixture titles plus a curiosity question that the fact gate accepts (2026 is in the evidence)
    s["titles"] = [s["titles"][0], Q, "La RAM está cara este año"]
    out = scr.finalize(s, ch, _signals())
    assert out["title"] == Q
    assert any(r.get("pattern") == "curiosidad" for r in out["title_scores"])


def test_long_videos_do_not_get_the_pattern_bonus():
    from yan import teaser
    ch = teaser.long_channel(load_channel("tech-es"))
    # lint_title is used without kwargs for longs
    r = lint_title(Q, None, "es")
    assert "pattern" not in r
