"""8-min long script: reach the floor with real material only (06-12-2026, el dueño: «mantén 8 minutos pero alarga mejor»)."""
from __future__ import annotations

import json

import pytest

from test_longform import _BODIES, CH, _rich_signals

_N = [5]          # own counter: test_longform._voice shares one and other test files depend on its sequence


def _letters(x) -> str:
    return "".join(chr(97 + int(c)) if c.isdigit() else c for c in str(x))


def _voice(opener: str, n: int, tag: str) -> str:
    """Grounded text with a distinct body per call; no digits in the tag (a stray figure is an unsourced figure)."""
    body = _BODIES[_N[0] % len(_BODIES)]
    _N[0] += 1
    words = f"{_letters(opener)} {body} Nota {_letters(tag)}.".split()
    filler = f"Ese matiz {_letters(tag)} importa cuando se mira el precio de la memoria en tienda.".split()
    while len(words) < n:
        words += filler
    return " ".join(words[:n])
from yan.content import budget as bud
from yan.content import longform, script as scr
from yan import teaser


def _lch():
    return teaser.long_channel(CH)


class _PromptLLM:
    """Answers by the marker at the start of the prompt."""

    def __init__(self, handlers):
        self.handlers = handlers
        self.prompts = []

    def complete(self, prompt, system="", json_mode=True):
        self.prompts.append(prompt)
        for mark, fn in self.handlers.items():
            if mark in prompt[:200] or mark in prompt:
                out = fn(prompt)
                if isinstance(out, Exception):
                    raise out
                return out
        raise AssertionError(f"unexpected LLM call: {prompt[:120]}")


_FACTS = [
    "Counterpoint: los ingresos mundiales por DRAM subieron un 369% este trimestre.",
    "Los centros de datos de inteligencia artificial se llevan la mayor parte de la DRAM.",
    "Micron dejó de vender Crucial al público y recorta las opciones de ampliar el equipo.",
    "Counterpoint midió solo un 4% más de envíos de bits este trimestre.",
    "Una CPU por cada dos GPU cambia el reparto de memoria DRAM en el servidor.",
    "Las fábricas nuevas de Micron no llegan a tiempo para cambiar las cuentas de 2026.",
    "Samsung reportó un margen récord en memoria DRAM en el mismo trimestre.",
    "SK hynix destinó más capacidad a HBM y eso aprieta la DRAM convencional.",
    "El contrato de HBM podría subir entre un 70% y un 140% en 2027.",
    "Los fabricantes de PC recortan configuraciones de RAM de entrada por el precio.",
    "NAND también se encarece porque los mismos proveedores priorizan HBM.",
    "Los principales proveedores de nube aumentan el gasto en DRAM y NAND en 2027.",
    "El precio de la DDR5 al por menor supera con claridad el de hace un año.",
    "3DCenter documenta subidas de más de cinco veces en algunos módulos.",
    "La escasez de sustratos añade presión a los plazos de entrega de 2026.",
    "Los analistas no esperan alivio de precios hasta que las plantas produzcan de verdad.",
]


def _draft(n_chapters=11, words=35):
    groups, chapters = [], []
    openers = ["Counterpoint detalla", "En centros", "Micron reaccionó", "Crucial desapareció", "La inteligencia",
               "Este trimestre", "A corto", "Por eso", "Samsung reportó", "SK priorizó", "Los analistas", "Además",
               "Después", "Por último"]
    for i in range(n_chapters):
        title = f"Capítulo {i + 1}"
        chapters.append({"title": title, "facts": [_FACTS[i % len(_FACTS)], _FACTS[(i + 5) % len(_FACTS)]]})
        groups.append([
            {"voice": _voice(openers[i], words, f"c{i}a"), "chapter": title, "on_screen": "Dato"},
            {"voice": _voice(f"Además {i}", words, f"c{i}b"), "on_screen": "Dato"},
            {"voice": _voice(f"Después {i}", words, f"c{i}c"), "on_screen": "Dato"},
        ])
    return {"chapters": chapters}, groups


def _est(groups):
    return longform._estimate([b["voice"] for g in groups for b in g], "es")


def test_chapter_budget_adds_up_and_stays_in_the_chapter_range():
    b = longform.chapter_budget(10, 530)
    assert len(b) == 10 and abs(sum(b) - 530) < 1e-6 and all(40 <= x <= 60 for x in b)
    b = longform.chapter_budget(14, 530)                 # 38 s each does not fit the 40 s minimum: clipped
    assert all(x == 40 for x in b)
    b = longform.chapter_budget(4, 530, [1, 1, 1, 9])
    assert b[3] == 60 and b[0] < b[3]


def test_chapter_prompt_states_the_word_budget_of_the_chapter():
    p = longform.chapter_prompt(_lch(), {"topic": "RAM"}, {"title": "A", "facts": ["x"]}, index=0, total=10,
                                prev_lines=[], used_openers=[], used_facts=[], lang="es", aim_seconds=53)
    assert "about 143 spoken words" in p and "at least 128 spoken words" in p
    old = longform.chapter_prompt(_lch(), {"topic": "RAM"}, {"title": "A", "facts": ["x"]}, index=0, total=10,
                                  prev_lines=[], used_openers=[], used_facts=[], lang="es")
    assert "at least 110 spoken words" in old


def test_complete_retries_a_hung_call_once_then_raises_a_value_error(monkeypatch):
    monkeypatch.setattr(longform.time, "sleep", lambda *_: None)
    calls = []

    class Hung:
        def complete(self, prompt, system=""):
            calls.append(1)
            raise TimeoutError("timed out")

    with pytest.raises(longform.LLMTimeout) as e:
        longform._complete(Hung(), "x")
    assert isinstance(e.value, ValueError) and len(calls) == longform.LLM_CALL_RETRIES + 1

    class Once:
        n = 0

        def complete(self, prompt, system=""):
            Once.n += 1
            if Once.n == 1:
                raise TimeoutError("timed out")
            return "ok"

    assert longform._complete(Once(), "x") == "ok"


def test_cap_call_timeout_limits_the_writer_not_other_settings():
    class W:
        cfg = {"timeout": 1800, "model": "m"}

    w = W()
    longform._cap_call_timeout(w)
    assert w.cfg == {"timeout": longform.LLM_CALL_SECONDS, "model": "m"}
    longform._cap_call_timeout(object())      # no cfg: untouched


def test_lengthen_reaches_the_aim_with_unused_facts_and_keeps_only_real_gains():
    outline, groups = _draft()
    assert _est(groups) < longform.extended_floor_seconds(720)
    first = ["Analistas advierten", "Nadie espera", "Esa escasez"]
    expanded = lambda tag: json.dumps({"beats": [   # noqa: E731
        {"voice": _voice(f"{first[k]} {tag}", 52, f"e{tag}x{k}"), "chapter": "x" if k == 0 else "", "on_screen": "DRAM"}
        for k in range(3)]})
    n = {"i": 0}

    def expand(prompt):
        n["i"] += 1
        return expanded(n["i"])

    llm = _PromptLLM({"EXPAND_CHAPTER": expand, "CHAPTER_TITLE": lambda p: json.dumps({"title": "Otro detalle"})})
    info = {}
    out = longform.lengthen_groups(
        _lch(), {"topic": "RAM"}, _rich_signals(), llm, outline, groups, lang="es", target_seconds=720,
        used_facts=[f for c in outline["chapters"] for f in c["facts"]], info=info)
    assert _est(out) >= longform.extended_floor_seconds(720) + 30
    assert info["accepted"] >= 2 and info["start"] < info["end"]
    assert any("NEW facts this chapter does not cover yet" in p for p in llm.prompts) or info["unused"] == 0


def test_lengthen_repairs_and_rotates_instead_of_repeating_the_same_failure():
    outline, groups = _draft()
    seen = []

    def expand(prompt):
        seen.append(prompt)
        return json.dumps({"beats": []})          # always rejected by the gates

    llm = _PromptLLM({"EXPAND_CHAPTER": expand, "CHAPTER_TITLE": lambda p: json.dumps({"title": "Detalle nuevo"}),
                      "CHAPTER_SCRIPT": lambda p: json.dumps({"beats": []})})
    info = {}
    longform.lengthen_groups(
        _lch(), {"topic": "RAM"}, _rich_signals(), llm, outline, groups, lang="es", target_seconds=720,
        used_facts=[f for c in outline["chapters"] for f in c["facts"]], info=info, stall_limit=6)
    assert info["stop"] in ("sin avance", "sin hueco")
    # a chapter that was rejected 3 times is not asked a 4th time; the rejection reason is fed back
    assert any("previous expansion was rejected" in p for p in seen[1:])
    chapters_asked = [p.split("EXPAND_CHAPTER ")[1].split("/")[0] for p in seen]
    assert max(chapters_asked.count(c) for c in set(chapters_asked)) <= 3


def test_lengthen_writes_a_new_chapter_from_unused_facts_when_chapters_cannot_grow():
    outline, groups = _draft()
    used = [f for c in outline["chapters"] for f in c["facts"]][:12]          # most facts of the harvest are still unused
    k = {"n": 0}

    def chapter(prompt):
        k["n"] += 1
        return json.dumps({"beats": [
            {"voice": _voice(f"{['Detalle', 'Ademas', 'Despues', 'Ahora'][j]} {k['n']}", 56, f"n{k['n']}x{j}"), "chapter": "Nuevo detalle" if j == 0 else "",
             "on_screen": "Dato"} for j in range(4)]})

    llm = _PromptLLM({"EXPAND_CHAPTER": lambda p: json.dumps({"beats": []}),
                      "CHAPTER_TITLE": lambda p: json.dumps({"title": "Nuevo detalle"}),
                      "CHAPTER_SCRIPT": chapter})
    before = _est(groups)
    info = {}
    out = longform.lengthen_groups(
        _lch(), {"topic": "RAM"}, _rich_signals(), llm, outline, groups, lang="es", target_seconds=720,
        used_facts=used, info=info)
    assert info["grown"] >= 1 and len(out) > 11 and len(outline["chapters"]) == len(out)
    assert _est(out) > before + 40
    assert outline["chapters"][len(out) - 2]["title"] == "Nuevo detalle" or any(
        c["title"].startswith("Nuevo detalle") for c in outline["chapters"])


def _patch_path(monkeypatch, outline, groups, *, finalize, lengthen=None, floor=0, writes=None):
    def fake_write(channel, opp, signals, llm, chapter, *, index, total, **_k):
        if writes is not None:
            writes.append(index)
        return [dict(b) for b in groups[index]]

    monkeypatch.setattr(longform, "build_outline", lambda *_a, **_k: outline)
    monkeypatch.setattr(longform, "validate_outline", lambda *_a, **_k: None)
    monkeypatch.setattr(longform, "write_chapter", fake_write)
    monkeypatch.setattr(longform, "check_chapter", lambda *a, **k: None)
    monkeypatch.setattr(longform, "verify_groups", lambda groups, *a, **k: groups)
    if lengthen:
        monkeypatch.setattr(longform, "lengthen_groups", lengthen)
    monkeypatch.setattr(longform, "write_wrap", lambda *_a, **_k: {
        "hooks": ["h1", "h2", "h3"], "cta": "comenta", "titles": ["t1", "t2", "t3"],
        "thumbnail_text": "RAM", "description": "desc", "tags": ["ram"], "hashtags": ["#RAM"]})
    monkeypatch.setattr(longform, "verify_wrap", lambda wrap, *a, **k: wrap)
    monkeypatch.setattr(longform, "extended_floor_seconds", lambda *_a, **_k: floor)
    monkeypatch.setattr(scr, "finalize", finalize)
    monkeypatch.setattr(bud, "plan", lambda *_a, **_k: {
        "extended": True, "target_seconds": 720, "max_seconds": 720, "min_seconds": 90})
    monkeypatch.setattr(longform.time, "sleep", lambda *_: None)


def test_a_short_finalize_expands_the_same_chapters_again_instead_of_restarting(monkeypatch):
    outline, groups = _draft(8)
    writes, calls, lengthened = [], {"fin": 0}, []

    def finalize(s, channel, signals):
        calls["fin"] += 1
        if calls["fin"] == 1:
            raise ValueError("too short for the 8-min path: ~462.2 s spoken, the sources support 720 s (need at least 500 s).")
        s["estimated_seconds"] = 520
        s["budget"] = {"extended": True, "target_seconds": 720, "max_seconds": 720}
        return s

    def lengthen(channel, opp, signals, llm, outline_, groups_, **k):
        lengthened.append(k.get("margin"))
        return groups_

    _patch_path(monkeypatch, outline, groups, finalize=finalize, lengthen=lengthen, floor=400, writes=writes)
    out = longform.generate_extended(_lch(), {"topic": "RAM"}, _rich_signals(), object(), retries=2)
    assert out["estimated_seconds"] == 520
    assert writes == list(range(8))                      # chapters written once
    assert calls["fin"] == 2 and len(lengthened) == 2    # second round: expanded again, with a bigger margin
    assert lengthened[1] > lengthened[0]


def test_a_failed_attempt_hands_its_chapters_to_the_next_one(monkeypatch):
    outline, groups = _draft(8)
    writes, builds = [], {"n": 0}

    def finalize(s, channel, signals):
        raise ValueError("too short for the 8-min path: ~462.2 s spoken, the sources support 720 s (need at least 500 s).")

    _patch_path(monkeypatch, outline, groups, finalize=finalize, floor=400, writes=writes,
                lengthen=lambda channel, opp, signals, llm, outline_, groups_, **k: groups_)

    def build(*_a, **_k):
        builds["n"] += 1
        return outline

    monkeypatch.setattr(longform, "build_outline", build)
    with pytest.raises(ValueError, match="failed after 3 attempts"):
        longform.generate_extended(_lch(), {"topic": "RAM"}, _rich_signals(), object())
    assert builds["n"] == 1 and writes == list(range(8))     # no regeneration from scratch


def test_exhausted_material_stops_at_once_as_material_insuficiente(monkeypatch):
    outline, groups = _draft(8, words=25)
    outline["chapters"] = [{"title": c["title"], "facts": _FACTS[2 * i:2 * i + 2]} for i, c in enumerate(outline["chapters"])]
    builds, writes = {"n": 0}, []
    _patch_path(monkeypatch, outline, groups, finalize=lambda s, c, sg: s, floor=500, writes=writes)
    monkeypatch.setattr(longform, "extended_floor_seconds", lambda *_a, **_k: 500)
    monkeypatch.setattr(longform, "_facts", lambda signals: list(_FACTS))          # every fact is already assigned
    monkeypatch.setattr(longform, "repair_chapter", lambda beats, *a, **k: beats)

    def build(*_a, **_k):
        builds["n"] += 1
        return outline

    monkeypatch.setattr(longform, "build_outline", build)
    llm = _PromptLLM({"EXPAND_CHAPTER": lambda p: json.dumps({"beats": []})})
    with pytest.raises(longform.MaterialInsuficiente, match="material insuficiente"):
        longform.generate_extended(_lch(), {"topic": "RAM"}, _rich_signals(), llm)
    assert builds["n"] == 1                                  # no second and third attempt from scratch
    assert len(llm.prompts) <= longform.LENGTHEN_STALL_PASSES + 2


def test_generate_uses_the_configured_long_writer_and_unloads_it(monkeypatch):
    seen = {}

    class Writer:
        def unload(self):
            seen["unloaded"] = True

    writer = Writer()
    monkeypatch.setattr("yan.content.llm.long_writer", lambda llm: writer)
    monkeypatch.setattr(scr, "_generate_core", lambda channel, opp, signals, llm, *a, **k: seen.setdefault("llm", llm) or {"ok": 1})
    scr._generate(_lch(), {"topic": "RAM"}, [], object())
    assert seen["llm"] is writer and seen["unloaded"]
    seen.clear()
    short = teaser.teaser_channel(CH)          # a Short never swaps the model
    marker = object()
    scr._generate(short, {"topic": "RAM"}, [], marker)
    assert seen["llm"] is marker and "unloaded" not in seen
