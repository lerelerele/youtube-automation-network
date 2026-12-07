import json

from yan import teaser


def test_a_ten_minute_script_fits_in_the_prompt():
    s = {"title": "T", "hook": "El gancho con 200 unidades.", "beats": [{"voice": f"Frase número {i} " + "palabra " * 35, "visual": {"big": "x" * 200}} for i in range(45)],
         "claims": [{"text": f"dato {i} " + "y " * 60, "source_url": "https://a.es"} for i in range(40)]}
    c = teaser.compact_script(s)
    assert len(json.dumps(c, ensure_ascii=False)) < teaser.MAX_SCRIPT + 800
    assert c["narration"][0] == s["hook"] and len(c["narration"]) > 10 and len(c["claims"]) >= 3


def test_a_short_script_is_kept_whole():
    s = {"title": "T", "hook": "Gancho.", "beats": [{"voice": f"Frase {i}."} for i in range(8)], "claims": [{"text": "d", "source_url": "u"}]}
    c = teaser.compact_script(s)
    assert len(c["narration"]) == 9 and len(c["claims"]) == 1


def test_notes_are_not_sentences():
    out = {"hooks": ["Un planeta rocoso podría esconderse más allá de Neptuno."], "beats": [{"voice": "Distancia mínima 200 UA."},
           {"voice": "Tres astrónomos lo han buscado en simulaciones de 4.500 millones de años."}]}
    assert teaser.telegraphic(out) == ["Distancia mínima 200 UA."]


def test_a_hypothesis_is_not_told_as_a_discovery():
    long = {"beats": [{"voice": "Este hipotético planeta podría existir."}] * 4}
    bad = {"hooks": [], "titles": [], "beats": [{"voice": "Científicos descubren un mundo gigante oculto."}]}
    assert teaser.overstated(bad, long)
    good = {"hooks": [], "titles": [], "beats": [{"voice": "Un planeta hipotético podría esconderse más allá de Neptuno."}, {"voice": "Pesaría dos veces lo que la Tierra."}]}
    assert teaser.overstated(good, long) == []
    assert teaser.overstated(bad, {"beats": [{"voice": "La sonda llegó."}]}) == []
