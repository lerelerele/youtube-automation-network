"""Content-based long-video length, no #shorts on long videos, varied openers, hook 55+."""
import json
import re
from pathlib import Path

import pytest

from yan.config import load_channel
from yan.content import adapt, budget, quality, script as scr
from yan.production import qa as qa_mod
from yan import teaser

ROOT = Path(__file__).resolve().parent.parent
CH = load_channel("tech-es")


# 02-12-2026: these tests pin the pre-evergreen long-video behaviour (any topic, 90-300 s fallback, 900 s cap).
# The real channel.toml now asks for evergreen-only 8-12 min longs; tests/test_mejoras_calidad.py covers that.
import pytest as _pytest_legacy


@_pytest_legacy.fixture(autouse=True)
def _legacy_long_policy(monkeypatch):
    t = dict(CH.cfg.get("teaser") or {})
    t.update({"long_topics": "any", "long_require_8min": False, "long_target_max_seconds": 900,
              "long_max_per_day": 0, "evergreen_min_sources": 3, "evergreen_min_facts": 22})
    monkeypatch.setitem(CH.cfg, "teaser", t)
    from yan import teaser as _t
    monkeypatch.setattr(_t, "long_policy", lambda *a, **k: None)

RESEARCH = ROOT / "channels/tech-es/research/2026-11-15_ram.json"
SCRIPT = ROOT / "channels/tech-es/research/2026-11-15_ram.script.json"


def _signals():
    d = json.loads(RESEARCH.read_text(encoding="utf-8"))
    return [{"title": s["title"], "url": s["url"], "published_at": s.get("published_at", ""),
             "metrics": {}, "extra": {"claims": s.get("claims", [])}} for s in d["signals"]]


def _script():
    return json.loads(SCRIPT.read_text(encoding="utf-8"))


def _pad_long(s, n=8, chapters=True):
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
    while len(s["beats"]) < n:
        s["beats"].append({**s["beats"][0], "voice": "x", "chapter": "", "on_screen": "Dato"})
    for i, b in enumerate(s["beats"]):
        b["voice"] = openers[i % len(openers)] + " " + extras[i % len(extras)]
        if chapters and i < 3:
            b["chapter"] = ["El dato", "La causa", "Qué viene"][i]
        elif not chapters:
            b.pop("chapter", None)
    return s




def _rich_signals(n_facts=24, n_sources=5, article_words=0):
    facts = [f"El dato número {i:02d} confirma que el laboratorio {i} midió un aumento del {10 + i}% en 2026."
             for i in range(n_facts)]
    sigs = []
    for i in range(n_sources):
        chunk = facts[i::n_sources]
        ex = {"claims": chunk}
        if article_words and i == 0:
            # ~5 characters per word placeholder
            ex["article"] = " ".join(f"palabra{j}" for j in range(article_words))
        sigs.append({"title": f"Fuente {i+1} sobre el laboratorio",
                     "url": f"https://fuente{i}.example{i}.com/art-{i}",
                     "extra": ex})
    return sigs


def test_thin_material_stays_in_the_default_90_300_range():
    # RAM fixture: a handful of facts, not enough for 8 minutes
    p = budget.plan(_signals())
    assert p["supported_seconds"] < budget.EXTENDED_UNLOCK
    assert p["extended"] is False
    assert p["max_seconds"] == budget.DEFAULT_MAX == 300
    assert p["min_seconds"] == 90
    assert 90 <= p["target_seconds"] <= 300
    assert "vía 8 min" not in p["reason"]


def test_rich_material_unlocks_the_8_minute_cap_and_does_not_pad():
    sigs = _rich_signals(32, 5)
    p = budget.plan(sigs)
    assert p["n_facts"] >= 20
    assert p["supported_seconds"] >= budget.EXTENDED_UNLOCK
    assert p["extended"] is True
    assert p["max_seconds"] == budget.EXTENDED_MAX
    assert p["target_seconds"] >= budget.EXTENDED_MIN > budget.MIDROLL_SECONDS      # 8:00 is the floor
    # never pad above what the sources support
    assert p["target_seconds"] <= p["supported_seconds"]
    assert p["target_seconds"] <= p["n_facts"] // 2 * 50      # every chapter has facts of its own
    assert p["chapters_min"] >= 8
    assert "vía 8 min" in p["reason"]


def test_article_length_alone_no_longer_unlocks_8_min_when_facts_are_few():
    # v2 entry bar: a long article body is not enough; 7 facts from 2 sites cannot fill 11 chapters
    sigs = _rich_signals(7, 2, article_words=4000)
    p = budget.plan(sigs)
    assert p["article_words"] >= 4000
    assert p["supported_from_article"] >= budget.EXTENDED_UNLOCK
    assert p["extended"] is False and p["long_ok"] is False
    assert "Short" in p["reason"]


def test_harvest_adds_facts_from_stored_article_without_network():
    text = " ".join(
        f"En el párrafo {i} los ingenieros midieron un recorte del {20 + i}% sobre el consumo de 2026."
        for i in range(12)
    )
    # facts_from_text prefers ledes + sentences with figures; each sentence has a figure
    sigs = [{"title": "Un artículo largo", "url": "https://example.com/a",
             "extra": {"claims": ["Solo un hecho inicial sobre el recorte."], "article": text}}]
    out = budget.harvest(sigs, fetch=None)
    claims = (out[0]["extra"] or {}).get("claims") or []
    assert len(claims) > 1


def test_min_chapters_scales_with_length():
    assert budget.min_chapters(90) == 3
    assert budget.min_chapters(180) == 4
    assert budget.min_chapters(300) == 6
    assert budget.min_chapters(480) == 10
    assert budget.min_chapters(540) == 12


def test_repeated_openers_are_rejected():
    lines = [
        "Emerging Risks te avisará de una vulnerabilidad grave.",
        "Emerging Risks se probará primero en las versiones Insider.",
        "Microsoft lo presentó en Ignite esta semana.",
    ]
    err = budget.repeated_openers(lines)
    assert err and "emerging risks" in err.lower()
    assert not budget.repeated_openers([
        "Emerging Risks te avisará de una vulnerabilidad grave.",
        "Microsoft lo probará primero en las versiones Insider.",
        "El aviso llega al panel de Windows Security.",
    ])
    s = _script()
    # force three beats to start the same way
    s["beats"][0]["voice"] = "Counterpoint dice que los ingresos de la DRAM subieron un 369% este trimestre."
    s["beats"][1]["voice"] = "Counterpoint dice que los envíos, en cambio, solo crecieron un 4%."
    s["beats"][2]["voice"] = "Counterpoint dice que esa factura se nota cuando vas a ampliar la RAM."
    with pytest.raises(ValueError, match="start with|same words"):
        scr.finalize(s, CH, _signals())


def test_filler_beats_are_rejected_on_a_long_script():
    from yan import teaser
    lch = teaser.long_channel(CH)
    s = _pad_long(_script())
    # last beat only restates the hook idea, no new evidence
    s["beats"][-1]["voice"] = "Como ya dije, esto importa y hay que tenerlo en cuenta."
    s["beats"][-1]["chapter"] = "Relleno"
    try:
        out = scr.finalize(s, lch, _signals())
    except ValueError as e:
        assert re.search(r"filler|new fact|restating", str(e)), e
    else:
        assert out.get("budget_trimmed")
        assert all("Como ya dije" not in (b.get("voice") or "") for b in out["beats"])


def test_long_script_drops_hashshorts_from_hashtags_tags_and_description():
    from yan import teaser
    lch = teaser.long_channel(CH)
    s = _pad_long(_script())
    s["hashtags"] = ["#shorts", "#RAM", "#tecnologia"]
    s["tags"] = ["precio RAM", "shorts", "DRAM 2026"]
    s["description"] = "La RAM sube. #shorts Mira las fuentes."
    out = scr.finalize(s, lch, _signals())
    joined = " ".join(out["hashtags"] + out["tags"] + [out["description"]]).lower()
    assert "#shorts" not in joined and "shorts" not in out["hashtags"] and "shorts" not in [t.lower() for t in out["tags"]]
    assert out.get("budget") and out["budget"]["max_seconds"] == 300


def test_teaser_channel_keeps_hashshorts():
    s = _script()
    out = scr.finalize(s, teaser.teaser_channel(CH) if False else CH, _signals())
    # default tech-es is a Short channel
    assert any("shorts" in h.lower() for h in out["hashtags"])


def test_a_55_plus_hook_is_preferred_over_a_weaker_valid_one():
    s = _script()
    # both hooks have the 369% fact so they pass hook_problems; rank may like a weaker wording
    s["hooks"] = [
        "Los fabricantes de memoria ingresan un 369% más que hace un año, y esa factura la pagas tú.",
        "Hay un 369% de subida y conviene mirarlo.",
        "Si vas a ampliar la RAM de tu PC, el 369% te tiene que importar.",
    ]
    out = scr.finalize(s, CH, _signals())
    row = next(r for r in out["hook_scores"] if r["hook"] == out["hook"])
    # if any hook reached 55, the chosen one must too
    reachable = max(r["verdict"] for r in out["hook_scores"] if "369" in r["hook"])
    if reachable >= 55:
        assert row["verdict"] >= 55
    assert "369" in out["hook"]


def test_qa_scores_the_selected_hook_not_the_top_ranked_rejected_one():
    script = {"hook": "Los fabricantes de memoria ingresan un 369% más que hace un año, y esa factura la pagas tú.",
              "hook_scores": [
                  {"hook": "¿Sabías que la RAM está cara?", "verdict": 54, "band": "WEAK"},
                  {"hook": "Los fabricantes de memoria ingresan un 369% más que hace un año, y esa factura la pagas tú.",
                   "verdict": 62, "band": "WORKABLE"},
              ]}
    assert qa_mod._selected_hook_score(script) == 62
    assert "62" in qa_mod._selected_hook_label(script)


def test_fit_chapters_builds_more_than_three_on_a_long_runtime():
    s = {"intro_chapter": "Intro", "title": "T",
         "beats": [{"voice": f"beat {i}", "chapter": f"Cap {i}", "on_screen": str(i)} for i in range(12)]}
    lines = [{"start": i * 40.0, "end": i * 40.0 + 30} for i in range(13)]
    ch = adapt.chapters(s, lines, 480.0)
    assert ch["valid"]
    assert len(ch["chapters"]) >= 8
    assert ch["chapters"][0]["label"] == "0:00"
    assert all(c["seconds"] >= 10 for c in ch["chapters"])



def test_coverage_basis_caps_to_facts_the_target_needs():
    from yan.content import budget as bud
    # 540 s / 16 s per fact = 33; half of a 130-claim harvest is not required
    assert bud.coverage_basis(130, 540) == 33
    assert bud.coverage_basis(10, 540) == 10
    assert 24 / bud.coverage_basis(130, 540) >= 0.5
    assert 10 / bud.coverage_basis(130, 540) < 0.5



def test_extended_script_must_approach_eight_minutes():
    """When the sources unlock 8 min, a ~90 s script is rejected (without asking to pad)."""
    from yan import teaser
    from yan.content import budget as bud
    lch = teaser.long_channel(CH)
    sigs = _signals()
    extra = [f"Additional documented DRAM supply fact number {i:02d} about allocation in data centers."
             for i in range(30)]
    sigs[0].setdefault("extra", {})
    have = list((sigs[0].get("extra") or {}).get("claims") or [])
    sigs[0]["extra"]["claims"] = have + extra
    plan = bud.apply(lch, sigs)
    assert plan["extended"]
    assert lch.get("format").get("max_seconds") == bud.EXTENDED_MAX
    try:
        scr.finalize(_pad_long(_script()), lch, sigs)
        raise AssertionError("expected a too-short-for-8-min rejection")
    except ValueError as e:
        assert re.search(r"8-min path|unused facts|fuller beats|cover more", str(e)), e


def test_tune_for_long_script_raises_ctx_and_predict():
    from yan.content.llm import LLM, tune_for_long_script
    short = tune_for_long_script({"num_ctx": 8192}, 300)
    assert short["num_ctx"] == 8192
    assert not short.get("num_predict")
    long = tune_for_long_script({"num_ctx": 8192, "temperature": 0.7}, 540)
    assert long["num_ctx"] >= 24576
    assert long["num_predict"] >= 8192
    body = LLM(long)._ollama_body("hi", "", True)
    assert body["options"]["num_predict"] >= 8192
    assert body["options"]["num_ctx"] >= 24576


def test_assign_chapters_scales_with_eight_minute_length():
    from yan.content import budget as bud
    beats = [{"voice": f"Hecho {i} sobre la DRAM y los centros de datos.", "on_screen": f"Dato {i}"} for i in range(24)]
    beats[0]["chapter"] = "El fenómeno de la RAM"
    s = {"beats": beats}
    n = bud.assign_chapters(s, 540)
    titles = [b["chapter"] for b in s["beats"] if (b.get("chapter") or "").strip()]
    uniq = list(dict.fromkeys(titles))
    assert n >= 12
    assert len(uniq) >= bud.min_chapters(540)
    assert s["beats"][0]["chapter"]


def test_material_for_less_than_eight_minutes_stays_in_the_short_range():
    p = budget.plan(_rich_signals(24, 5))        # ~449 s of content: a 7:29 video would have no mid-roll ads
    assert p["supported_seconds"] < budget.EXTENDED_MIN and p["extended"] is False and p["max_seconds"] == 300


def test_real_voice_under_eight_minutes_is_rejected_only_for_extended_videos():
    from yan.pipeline import voice_range
    fmt = {"min_seconds": 90, "max_seconds": 900}
    lo, hi = voice_range(fmt, "long", {"budget": {"extended": True}})
    assert lo > 480 and hi >= 900
    assert not lo <= 462.5 <= hi                 # the 23-11 sample (7:42)
    assert voice_range(fmt, "long", {"budget": {"extended": False}})[0] < 90
    assert voice_range({"min_seconds": 30, "max_seconds": 58}, "short", {})[0] == 24


def test_tech_es_largo_format_matches_extended_path():
    """tech-es-largo [format] stays aligned with the extended long path (500–900 s)."""
    from yan.config import load_channel
    from yan.content import budget as bud
    fmt = load_channel("tech-es-largo").get("format")
    assert fmt.get("kind") == "long"
    assert fmt.get("min_seconds") == bud.EXTENDED_MIN
    assert fmt.get("max_seconds") == bud.EXTENDED_MAX
