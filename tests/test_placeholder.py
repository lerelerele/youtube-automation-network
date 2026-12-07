from yan.production.motion import build_specs


def _spec(big, **v):
    s = {"thumbnail_text": "T", "cta": "c", "narration": ["h", "b"], "beats": [{"voice": "b", "on_screen": v.pop("kicker", "Pinturas romanas"),
         "visual": {"type": "compare", "big": big, "small": "Pinturas descubiertas", **v}}]}
    return build_specs(s, {})[1]


def test_the_example_of_the_prompt_is_never_shown():
    assert _spec("A → B", items=["Mosaico", "Pinturas"])["big"] == "Mosaico → Pinturas"
    sp = _spec("A vs B")
    assert sp["big"] == "Pinturas romanas" and sp["type"] == "statement"
    assert _spec("A -> B", kicker="")["big"] == "Pinturas descubiertas"
    assert _spec("PS5 → PS6")["big"] == "PS5 → PS6" and _spec("Modelo → Realidad")["type"] == "compare"
