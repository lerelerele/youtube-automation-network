"""Gates added after the sample Short: invented figures, repeated lines, Spanish titles,
concrete hooks, inverted punctuation and long-video chapters."""
import json
from pathlib import Path

import pytest

from yan.config import load_channel
from yan.content import adapt, quality, script as scr

ROOT = Path(__file__).resolve().parent.parent
CH = load_channel("tech-es")
RESEARCH = ROOT / "channels/tech-es/research/2026-11-15_ram.json"
SCRIPT = ROOT / "channels/tech-es/research/2026-11-15_ram.script.json"


def _signals():
    d = json.loads(RESEARCH.read_text(encoding="utf-8"))
    return [{"title": s["title"], "url": s["url"], "published_at": s.get("published_at", ""),
             "metrics": {}, "extra": {"claims": s.get("claims", [])}} for s in d["signals"]]


def _script():
    return json.loads(SCRIPT.read_text(encoding="utf-8"))


def test_existing_ram_script_still_passes():
    out = scr.finalize(_script(), CH, _signals())
    assert out["hook"] and "369" in " ".join(out["narration"])


def test_invented_percentage_is_rejected_even_when_the_url_is_real():
    """The sample teaser said «un 50%» and cited the real article; the old gate let it through."""
    s, sigs = _script(), _signals()
    url = sigs[0]["url"]
    s["claims"] = [{"text": "Esta función reduce hasta un 50% el riesgo", "source_url": url}]
    s["beats"][0]["voice"] = "Esta función reduce hasta un 50% el riesgo de ataques maliciosos."
    with pytest.raises(ValueError, match=r"in no source of the EVIDENCE.*50"):
        scr.finalize(s, CH, sigs)


def test_unsourced_figure_is_reported_with_the_offending_line():
    s = _script()
    s["beats"][0]["voice"] = "Los precios subieron un 812% en un mes."
    with pytest.raises(ValueError, match=r"812.*line:"):
        scr.finalize(s, CH, _signals())


def test_near_duplicate_lines_are_rejected():
    s = _script()
    s["beats"][1]["voice"] = "Según Counterpoint, los ingresos mundiales por memoria DRAM subieron un 369% este trimestre."
    with pytest.raises(ValueError, match="repeat the same idea"):
        scr.finalize(s, CH, _signals())
    assert quality.duplicate_pairs(
        ["Reduce el riesgo de ataques hasta un 50%.",
         "Reduce hasta un 50% el riesgo de ataques maliciosos."]
    )
    assert not quality.duplicate_pairs(
        ["Microsoft añade Emerging Risks a Windows 11.",
         "La función llega primero a las versiones Insider."]
    )


def test_brand_plus_spanish_title_counts_as_spanish():
    assert quality.looks_spanish("Windows 11 detecta vulnerabilidades")
    assert quality.looks_spanish("Windows 11: Mantén tu sistema seguro")
    assert quality.looks_spanish("15 Finalistas")
    assert quality.looks_spanish("Los finalistas del premio")
    assert not quality.looks_spanish("Emerging Risks in Windows 11")
    assert not quality.looks_spanish("Memory Crisis Update")


def test_english_title_prefix_is_stripped_and_english_only_titles_fail():
    assert quality.strip_english_prefix("Emerging Risks: Lo nuevo de Windows 11") == "Lo nuevo de Windows 11"
    assert quality.strip_english_prefix("Windows 11: Mantén tu sistema seguro") == "Windows 11: Mantén tu sistema seguro"
    assert quality.strip_english_prefix("RAM +369% en un año: quién la está comprando").startswith("RAM")
    s = _script()
    s["titles"] = ["Emerging Risks: Lo nuevo de la RAM en 2026",
                   "Por qué la RAM está tan cara en 2026",
                   "La IA se está comiendo la RAM de tu PC"]
    out = scr.finalize(s, CH, _signals())
    assert not out["title"].startswith("Emerging") and "RAM" in out["title"]
    s2 = _script()
    s2["titles"] = ["Emerging Risks in Windows 11", "Memory Crisis Update", "Breaking RAM Review"]
    with pytest.raises(ValueError, match="not in Spanish"):
        scr.finalize(s2, CH, _signals())


def test_generic_hook_is_rejected_and_a_concrete_one_is_kept():
    assert quality.hook_problems("¿Sabías que Windows te avisará de vulnerabilidades?", _signals(), "es")
    assert quality.hook_problems("Lo nuevo de Windows 11 te va a sorprender", _signals(), "es")
    assert not quality.hook_problems(
        "Los fabricantes de memoria ingresan un 369% más que hace un año, y esa factura la pagas tú.",
        _signals(), "es")
    s = _script()
    # a vague hook first (the scorer may like it); a concrete one later must win
    s["hooks"] = ["¿Sabías que la RAM está cada vez más cara en tu PC?",
                  "Los fabricantes de memoria ingresan un 369% más que hace un año, y esa factura la pagas tú.",
                  "Si vas a ampliar la RAM de tu PC, antes de pagar tienes que saber esto."]
    out = scr.finalize(s, CH, _signals())
    assert "369" in out["hook"]
    s2 = _script()
    s2["hooks"] = ["¿Sabías que tu PC está más caro?", "Hoy te cuento lo de tu ordenador.", "Lo nuevo de tu PC te va a sorprender."]
    with pytest.raises(ValueError, match="generic opener|specific figure"):
        scr.finalize(s2, CH, _signals())


def test_spanish_questions_need_inverted_marks():
    assert quality.punctuation_problems(["Microsoft lo confirmó en Ignite.", "Y tú qué opinas?"], "es")
    assert quality.punctuation_problems(["Microsoft lo confirmó en Ignite.", "Esto sigue igual."], "es")
    assert not quality.punctuation_problems(["Microsoft lo confirmó en Ignite.", "¿Y tú qué opinas?"], "es")
    s = _script()
    s["cta"] = "Y tú qué opinas?"
    with pytest.raises(ValueError, match="¿"):
        scr.finalize(s, CH, _signals())


def test_long_script_needs_three_chapter_titles():
    from yan import teaser
    lch = teaser.long_channel(CH)
    s = _script()
    openers = [
        "Counterpoint detalla que",
        "En los centros de datos",
        "Micron reaccionó cuando",
        "Crucial recortó cuando",
        "La inteligencia artificial destina",
        "Este trimestre se vio que",
        "A corto plazo nadie espera que",
        "Por eso ampliar la RAM",
    ]
    extras = [
        "los ingresos mundiales por DRAM subieron un 369% este trimestre, y esa cifra aparece en su último informe.",
        "los centros de datos de inteligencia artificial se llevan la mayor parte de la DRAM disponible.",
        "Micron dejó de vender Crucial al público y eso recorta las opciones de ampliar el equipo.",
        "el 4% más de envíos que midió Counterpoint no basta para bajar el precio de la RAM.",
        "una CPU por cada dos GPU cambia el reparto de memoria DRAM en el servidor.",
        "las fábricas nuevas de Micron no llegan a tiempo para cambiar las cuentas de 2026.",
        "Counterpoint no ve alivio hasta que esas plantas produzcan de verdad en 2026.",
        "ampliar la RAM hoy sale mucho más caro que hace un año, con ese 369% de subida.",
    ]
    while len(s["beats"]) < 8:
        s["beats"].append({**s["beats"][0], "voice": "x", "chapter": "", "on_screen": "Dato"})
    for i, b in enumerate(s["beats"]):
        b["voice"] = openers[i % len(openers)] + " " + extras[i % len(extras)]
        b.pop("chapter", None)
    with pytest.raises(ValueError, match="at least 3 different chapter"):
        scr.finalize(s, lch, _signals())
    for i, title in enumerate(["El dato", "La causa", "Qué viene"]):
        s["beats"][i]["chapter"] = title
    out = scr.finalize(s, lch, _signals())
    assert {b.get("chapter") for b in out["beats"] if b.get("chapter")} >= {"El dato", "La causa", "Qué viene"}


def test_chapters_are_filled_in_when_marks_are_too_few_but_the_video_is_long_enough():
    s = {"intro_chapter": "Intro", "beats": [{"voice": "a", "on_screen": "A"},
                                              {"voice": "b", "chapter": "El giro", "on_screen": "B"},
                                              {"voice": "c", "on_screen": "C"},
                                              {"voice": "d", "chapter": "El final", "on_screen": "D"}],
         "title": "T"}
    # only 2 named chapters, spaced so the original helper would be invalid
    lines = [{"start": i * 8.0, "end": i * 8.0 + 7} for i in range(6)]
    ch = adapt.chapters(s, lines, 90.0)
    assert ch["valid"] and len(ch["chapters"]) >= 3 and ch["chapters"][0]["label"] == "0:00"
    assert all(c["seconds"] >= 10 for c in ch["chapters"])
    assert "0:00" in ch["block"]
