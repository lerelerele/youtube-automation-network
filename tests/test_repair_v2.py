"""v2 writer repairs, the long-video entry bar and the long -> Short fallback chain.

Includes a regression fixture: a real 8-minute attempt that failed (tech-es / opp 1, attempt 1,
23/11/2026 00:xx) with «add at least one natural ¿…? or ¡…!». The repairs must make it pass.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from yan.config import load_channel
from yan.content import budget, longform, repair, script as scr
from yan import teaser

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

FIX = Path(__file__).parent / "fixtures" / "longform_fail_tech1"


class FakeLLM:
    """Answers the repair prompts deterministically; fails loudly on anything else."""

    def __init__(self, paraphrase=None, reopen=None):
        self.paraphrase, self.reopen, self.calls = paraphrase, reopen, []

    def complete(self, prompt, system=None):
        self.calls.append(prompt.split("\n", 1)[0])
        if prompt.startswith("PARAPHRASE_SENTENCES"):
            return json.dumps({"rewrites": self.paraphrase})
        if prompt.startswith("REOPEN_LINES"):
            return json.dumps({"lines": self.reopen})
        raise AssertionError("unexpected LLM call: " + prompt[:80])


def _sig(url, claims, article=""):
    ex = {"claims": claims}
    if article:
        ex["article"] = article
    return {"title": "t", "url": url, "extra": ex}


# ------------------------------------------------------------------ entry bar
def _facts(n):
    return [f"El fabricante {i} subió el precio un {10 + i}% en el trimestre {i}." for i in range(n)]


def test_gate_needs_three_independent_sites():
    f = _facts(30)
    same_site = [_sig(f"https://www.medio.com/a{i}", f[i::5]) for i in range(5)]
    g = budget.long_gate(same_site)
    assert g["n_domains"] == 1 and not g["ok"] and "Short" in g["reason"]
    three = [_sig(f"https://{d}/x", f[i::3]) for i, d in enumerate(["a.com", "news.b.es", "c.co.uk"])]
    assert budget.long_gate(three)["ok"]


def test_gate_needs_enough_distinct_facts_for_11_chapters():
    few = [_sig(f"https://m{i}.com/x", _facts(21)[i::3]) for i in range(3)]
    g = budget.long_gate(few)
    assert g["n_facts"] == 21 < budget.LONG_MIN_FACTS == 22 and not g["ok"]


def test_plan_never_goes_8_min_below_the_bar():
    f = _facts(40)
    sigs = [_sig(f"https://solo.com/a{i}", f[i::6]) for i in range(6)]       # plenty, one site
    p = budget.plan(sigs)
    assert p["supported_seconds"] >= budget.EXTENDED_UNLOCK
    assert p["extended"] is False and p["long_ok"] is False


# ------------------------------------------------------------------ (a) thumbnail
def test_empty_thumbnail_is_made_from_the_title():
    s = {"title": "La memoria RAM sube un 50% por la IA", "thumbnail_text": ""}
    repair.fill_thumbnail(s)
    assert s["thumbnail_text"] and "50%" in s["thumbnail_text"] and len(s["thumbnail_text"].split()) <= 3
    assert any(r["kind"] == "thumbnail" for r in s["repairs"])


# ------------------------------------------------------------------ (b) ¿¡
def test_missing_spanish_marks_are_added():
    assert repair.mark_text("Quién paga esto? Nadie lo sabe!") == "¿Quién paga esto? ¡Nadie lo sabe!"
    s = {"beats": [{"voice": "La RAM sube. Nadie lo esperaba."}], "cta": "Suscríbete."}
    repair.fix_spanish_marks(s, "es")
    assert "¿" in s["cta"] and s["cta"].endswith("?")


# ------------------------------------------------------------------ (e) figures
def test_unsourced_figures_and_years_are_removed():
    sigs = [_sig("https://a.com/x", ["Samsung subió los precios un 30% en 2025."])]
    s = {"beats": [{"voice": "Samsung subió los precios un 30% en 2025. En 2022 ya subieron un 54%. Y sigue."},
                   {"voice": "Hubo 812 despidos."}],
         "hooks": ["La RAM sube un 99%", "La RAM sube un 30%"], "titles": ["RAM +30%"], "thumbnail_text": "54%"}
    repair.strip_unsourced_figures(s, sigs, min_beats=1)
    voice = " ".join(b["voice"] for b in s["beats"])
    assert "2022" not in voice and "54" not in voice and "812" not in voice and "30%" in voice
    assert s["hooks"] == ["La RAM sube un 30%"] and s["thumbnail_text"] == ""


# ------------------------------------------------------------------ (d) copies
ART = ("Los fabricantes de memoria han decidido priorizar la producción de chips HBM para centros de datos "
       "de inteligencia artificial en lugar de la memoria para ordenadores personales.")
BODY = ART + " " + " ".join(f"Párrafo de relleno número {i} del artículo sin datos nuevos." for i in range(6))


def test_copied_sentence_is_paraphrased():
    sigs = [_sig("https://a.com/x", ["Los precios suben."], article=BODY)]
    copied = ART
    s = {"beats": [{"voice": "Empecemos. " + copied}]}
    llm = FakeLLM(paraphrase=["Las fábricas ahora reservan sus chips HBM para la IA y dejan atrás al PC de casa."])
    repair.repair_copies(s, sigs, llm, "es")
    v = s["beats"][0]["voice"]
    assert "HBM" in v and not repair.too_similar(v.split(". ", 1)[1], repair.source_sentences(sigs))
    assert any(r["kind"] == "copy" and "parafraseada" in r["detail"] for r in s["repairs"])


def test_copy_that_stays_too_similar_is_dropped():
    sigs = [_sig("https://a.com/x", ["Los precios suben."], article=BODY)]
    s = {"beats": [{"voice": "Empecemos ya. " + ART}]}
    repair.repair_copies(s, sigs, FakeLLM(paraphrase=[ART]), "es")
    assert s["beats"][0]["voice"] == "Empecemos ya."


# ------------------------------------------------------------------ (c) openers / repeated ideas
def test_repeated_openers_are_reopened_not_rewritten_whole():
    beats = [{"voice": "Este año la RAM ha subido mucho de precio en todas las tiendas."},
             {"voice": "Este año los fabricantes priorizan la memoria HBM para la IA."},
             {"voice": "Este año los PC de gama media cuestan bastante más que antes."}]
    llm = FakeLLM(reopen=["Los fabricantes priorizan ahora la memoria HBM para la IA.",
                          "Hoy los PC de gama media cuestan bastante más que antes."])
    out = repair.repair_openers(beats, llm, "es")
    assert out[0]["voice"].startswith("Este año")
    assert not out[1]["voice"].startswith("Este año") and not out[2]["voice"].startswith("Este año")
    assert llm.calls == ["REOPEN_LINES"]


def test_script_level_repeat_maps_to_one_chapter():
    groups = [[{"voice": "uno a"}, {"voice": "uno b"}], [{"voice": "dos a"}], [{"voice": "tres a"}]]
    narration = ["hook", "uno a", "uno b", "dos a", "tres a", "cta"]
    gi, avoid = longform.chapter_for_error("lines 2 and 4 repeat the same idea", narration, groups)
    assert gi == 2 and avoid == ["uno b"]
    gi, _ = longform.chapter_for_error("lines [1, 3] start the same way", narration, groups)
    assert gi == 1
    assert longform.chapter_for_error("too short", narration, groups) == (None, [])


def test_chapter_only_rewrite_on_script_level_repeat(monkeypatch):
    groups = [[{"voice": "a"}], [{"voice": "b"}], [{"voice": "c"}]]
    calls = {"finalize": 0, "rewritten": []}

    def fake_finalize(s, ch, sig):
        calls["finalize"] += 1
        if calls["finalize"] == 1:
            raise ValueError("lines 1 and 3 repeat the same idea")

    def fake_write(ch, opp, sig, llm, chapter, *, index, **kw):
        calls["rewritten"].append(index)
        return [{"voice": "nuevo"}]

    monkeypatch.setattr(scr, "finalize", fake_finalize)
    monkeypatch.setattr(longform, "write_chapter", fake_write)
    monkeypatch.setattr(longform, "assemble", lambda o, g, w: {
        "beats": [b for x in g for b in x], "narration": ["h"] + [b["voice"] for x in g for b in x] + ["cta"],
        "cta": "¿Y tú?", "title": "T", "thumbnail_text": "T"})
    s = longform.finalize_with_chapter_fixes(CH, {}, [], None, {"chapters": [{}, {}, {}]}, groups, {},
                                             lang="es", adir=None, used_facts=[])
    assert calls["rewritten"] == [2] and groups[2] == [{"voice": "nuevo"}] and groups[0] == [{"voice": "a"}]
    assert s["beats"][2]["voice"] == "nuevo"


# ------------------------------------------------------------------ fallback chain
class _FakeRun:
    def __init__(self, ch, vid, root):
        self.ch, self.id, self.dir = ch, vid, root / vid
        self.dir.mkdir(parents=True, exist_ok=True)


def _wire(monkeypatch, tmp_path, pair_raises=None):
    from yan import pipeline
    made = []
    monkeypatch.setattr(budget, "harvest", lambda s, fetch=None, **k: s)
    monkeypatch.setattr(pipeline, "Run", lambda ch, vid: _FakeRun(ch, vid, tmp_path))

    def fake_make(ch, opp, llm_cfg=None, video_id=None, force_from=None, **k):
        made.append((video_id, dict(ch.get("format") or {})))
        return _FakeRun(ch, video_id, tmp_path)

    def fake_pair(ch, opp, llm_cfg=None, video_base=None, **k):
        if pair_raises:
            raise pair_raises
        return _FakeRun(ch, video_base + "-L", tmp_path), _FakeRun(ch, video_base + "-T", tmp_path)

    monkeypatch.setattr(pipeline, "make", fake_make)
    monkeypatch.setattr(teaser, "make_pair", fake_pair)
    return made


def _opp(sigs):
    return {"topic": "RAM", "fingerprint": "abcdef0123", "sources": sigs}


def test_topic_below_the_bar_goes_straight_to_the_short(monkeypatch, tmp_path):
    made = _wire(monkeypatch, tmp_path)
    kind, run = teaser.make_best(CH, _opp([_sig("https://a.com/x", _facts(5))]), video_base="B")
    assert kind == "short" and run.id == "B-S"
    assert made[0][1]["kind"] == "short" and made[0][1]["min_seconds"] == 30 and made[0][1]["max_seconds"] == 58
    assert "Short" in json.loads((run.dir / "fallback.json").read_text(encoding="utf-8"))["chain"][-1]


def test_failed_long_script_falls_back_to_the_short(monkeypatch, tmp_path):
    f = _facts(30)
    sigs = [_sig(f"https://m{i}.com/x", f[i::3]) for i in range(3)]
    made = _wire(monkeypatch, tmp_path, pair_raises=ValueError("lines 6 and 43 repeat the same idea"))
    kind, run = teaser.make_best(CH, _opp(sigs), video_base="B")
    assert kind == "short" and made == [("B-S", made[0][1])]


def test_long_that_qualifies_makes_the_pair(monkeypatch, tmp_path):
    f = _facts(30)
    sigs = [_sig(f"https://m{i}.com/x", f[i::3]) for i in range(3)]
    _wire(monkeypatch, tmp_path)
    kind, (l, t) = teaser.make_best(CH, _opp(sigs), video_base="B")
    assert kind == "pair" and l.id == "B-L" and t.id == "B-T"


def test_short_channel_is_the_30_58_vertical():
    fmt = teaser.short_channel(teaser.long_channel(CH)).get("format")
    assert fmt["kind"] == "short" and (fmt["min_seconds"], fmt["max_seconds"]) == (30, 58)


# ------------------------------------------------------------------ regression fixture
def _load_fixture():
    if not FIX.exists():
        pytest.skip("fixture missing")
    rd = lambda n: json.loads((FIX / n).read_text(encoding="utf-8"))
    groups = [rd(f"chapter-{i:02d}.json") for i in range(1, 12)]
    data = rd("signals.json")
    return rd("outline.json"), groups, rd("wrap.json"), data["signals"], rd("failed.json")


def _fixture_channel(signals, monkeypatch):
    """The harvested article text was re-fetched after the run (it was not saved then), so the
    fact-based filler trim and the 8-min target differ slightly from the night of the run.
    Pin the target to what the saved chapters actually cover (~415 s) so this fixture tests
    what failed that night: the missing ¿…?/¡…! and the repeat/figure repairs, not the length."""
    lch = teaser.long_channel(CH)
    budget.apply(lch, signals)
    real_plan = budget.plan
    monkeypatch.setattr(budget, "EXTENDED_MIN", 400)     # the length is not what this fixture tests
    monkeypatch.setattr(budget, "plan", lambda sig, *a, **k: {**real_plan(sig, *a, **k), "target_seconds": 450})
    return lch


def test_fixture_reproduces_the_original_failure(monkeypatch):
    outline, groups, wrap, signals, failed = _load_fixture()
    assert "¿" in failed["error"]
    lch = _fixture_channel(signals, monkeypatch)
    s = longform.assemble(outline, groups, wrap)
    with pytest.raises(ValueError, match="¿"):
        scr.finalize(s, lch, signals)


def test_fixture_passes_after_the_v2_repairs(monkeypatch):
    outline, groups, wrap, signals, _ = _load_fixture()
    lch = _fixture_channel(signals, monkeypatch)
    rewritten = []

    def fake_write(ch, opp, sig, llm, chapter, *, index, **kw):   # a chapter-only rewrite would land here
        rewritten.append(index)
        raise AssertionError("no chapter rewrite expected for this fixture")

    monkeypatch.setattr(longform, "write_chapter", fake_write)
    s = longform.finalize_with_chapter_fixes(lch, {}, signals, None, outline, groups, wrap,
                                             lang="es", adir=None, used_facts=[])
    spoken = " ".join(s["narration"])
    assert "¿" in spoken or "¡" in spoken
    assert s["thumbnail_text"]
    assert any(r["kind"] == "punctuation" for r in s["repairs"])
    assert rewritten == []


# ---- 23-11 (tarde): fallos reales de la muestra games-es 405
def test_longform_script_may_exceed_50_beats(monkeypatch):
    from yan.content import script as scr
    assert scr.LONGFORM_MAX_BEATS > 50          # 11 capítulos x 5 frases = 55 se rechazaban


def test_polish_titles_drops_non_spanish_alternative_only():
    from yan.content import quality
    out = quality.polish_titles(["Nominados GOTY", "Lista completa de nominados en los premios"], "es")
    assert out == ["Lista completa de nominados en los premios"]
    import pytest
    with pytest.raises(ValueError):
        quality.polish_titles(["Breaking News Today"], "es")


def test_gate_copies_fixes_a_copied_hook():
    from yan.content import repair
    from yan.content.script import copied_lines
    src = "La gala se llevará a cabo en la madrugada del 10 al 11 de diciembre a las 1:30 horas en Los Ángeles."
    signals = [{"title": "TGA", "url": "https://a.example/x", "extra": {"claims": [src]}}]
    copied = "La gala se llevará a cabo en la madrugada del 10 al 11 de diciembre a las 1:30 horas."
    s = {"hooks": ["Uno distinto y propio para abrir el vídeo hoy.", "Otro gancho escrito con palabras nuevas aquí.",
                   "Un tercer gancho que no copia nada de nada.", copied],
         "beats": [{"voice": "Una frase propia sobre los premios."}], "cta": "Comenta."}
    assert copied_lines([copied], signals, "es")
    repair.repair_gate_copies(s, signals, None, "es")
    assert copied not in s["hooks"] and len(s["hooks"]) == 3
    assert not copied_lines(s["hooks"], signals, "es")
