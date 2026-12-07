"""Chapter-by-chapter 8-min path, and mandatory fallback to 90-300 s."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from yan.config import load_channel
from yan.content import budget, longform, script as scr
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


def _rich_signals():
    facts = [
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
        "TrendForce prevé contratos de DRAM más caros durante todo el primer semestre.",
        "Las consolas nuevas también pagan más por la memoria GDDR que montan.",
        "Los integradores de PC ofrecen equipos con 16 GB donde antes ponían 32 GB.",
        "Algunas tiendas limitan las unidades de DDR5 que vende cada cliente.",
        "Los portátiles de gama baja vuelven a llegar con memoria soldada y escasa.",
        "Los fabricantes de móviles retrasan modelos por el coste de la LPDDR5X.",
        "La memoria de segunda mano se revaloriza en los mercados de reventa.",
        "Los centros de datos firman contratos de suministro a varios años vista.",
    ]
    # enough to unlock 8 min: 16 facts * 16s + 4 extra sources * 15 + entities
    sigs = []
    for i in range(5):
        chunk = facts[i::5]
        sigs.append({
            "title": f"Informe {i + 1} sobre DRAM 2026 y centros de datos",
            "url": f"https://medio{i}.com/dram-{i}",
            "extra": {"claims": chunk, "article": " ".join(["memoria DRAM inteligencia artificial"] * 900)},
        })
    return sigs


def test_n_chapters_for_target_stays_between_8_and_12():
    assert longform.n_chapters_for(540) == 11
    assert longform.n_chapters_for(420) == 8
    assert longform.MIN_CHAPTERS <= longform.n_chapters_for(300) <= longform.MAX_CHAPTERS


def test_validate_outline_rejects_reused_facts():
    facts = ["Alpha fact about DRAM prices in 2026 being high.",
             "Beta fact about Micron stopping Crucial sales.",
             "Gamma fact about a 4 percent bit shipment rise."]
    # pad to allow 8 chapters
    facts += [f"Extra documented DRAM fact number {i:02d} about allocation in data centers." for i in range(20)]
    chapters = []
    for i in range(8):
        chapters.append({"title": f"Capítulo {i + 1}", "facts": [facts[i], facts[i + 8]]})
    assert longform.validate_outline({"chapters": chapters}, facts, 540) is None
    chapters[3]["facts"].append(facts[0])  # reuse Alpha
    err = longform.validate_outline({"chapters": chapters}, facts, 540)
    assert err and "reused" in err.lower()


def test_fallback_outline_assigns_unique_facts():
    facts = [f"Hecho documentado {i:02d} sobre la DRAM y los centros de datos en 2026." for i in range(30)]
    out = longform.fallback_outline(facts, 540, "RAM cara")
    err = longform.validate_outline(out, facts, 540)
    assert err is None, err
    assert 8 <= len(out["chapters"]) <= 12
    seen = set()
    for ch in out["chapters"]:
        assert ch["title"]
        assert len(ch["facts"]) >= 2
        for f in ch["facts"]:
            k = f.lower()
            assert k not in seen
            seen.add(k)


def test_check_chapter_rejects_repeated_openers_from_previous_chapter():
    from yan import teaser
    lch = teaser.long_channel(CH)
    sigs = _signals()
    # two beats starting with the same first two words as the previous chapter's last line
    prev = ["Counterpoint detalla que los ingresos mundiales por DRAM subieron un 369% este trimestre."]
    beats = [
        {"voice": "Counterpoint detalla que Micron dejó de vender Crucial al público y eso recorta las opciones.",
         "chapter": "El recorte", "on_screen": "Micron"},
        {"voice": "En los centros de datos la inteligencia artificial se lleva la mayor parte de la DRAM disponible.",
         "on_screen": "IA y DRAM"},
    ]
    # these two lines may also be too short for 40s; we only care that openers fail first or length fails — 
    # prepend the same opener definitely triggers repeated_openers vs prev
    with pytest.raises(ValueError, match=r"same words|start with|vary the"):
        longform.check_chapter(beats, lch, sigs, prev_lines=prev, lang="es")


def test_assemble_puts_outline_titles_on_the_first_beat_of_each_chapter():
    outline = {"chapters": [
        {"title": "La subida", "facts": ["a", "b"]},
        {"title": "La causa", "facts": ["c", "d"]},
    ]}
    groups = [
        [{"voice": "uno", "chapter": ""}, {"voice": "dos"}],
        [{"voice": "tres", "chapter": "La causa"}, {"voice": "cuatro"}],
    ]
    wrap = {"hooks": ["h1", "h2", "h3"], "cta": "comenta", "titles": ["t1", "t2", "t3"],
            "thumbnail_text": "RAM", "description": "desc", "tags": ["ram"], "hashtags": ["#RAM"]}
    s = longform.assemble(outline, groups, wrap)
    assert s["beats"][0]["chapter"] == "La subida"
    assert not (s["beats"][1].get("chapter") or "")
    assert s["beats"][2]["chapter"] == "La causa"
    assert s["longform_outline"] == ["La subida", "La causa"]


def test_apply_default_resets_the_channel_to_90_300():
    from yan import teaser
    lch = teaser.long_channel(CH)
    sigs = _rich_signals()
    unlocked = budget.apply(lch, sigs)
    assert unlocked["extended"] is True
    assert lch.get("format").get("max_seconds") == budget.EXTENDED_MAX
    fb = budget.apply_default(lch, sigs, reason="chapter-wise failed on purpose")
    assert fb["fallback"] is True
    assert fb["extended"] is False
    assert fb["max_seconds"] == 300
    assert fb["min_seconds"] == 90
    assert 90 <= fb["target_seconds"] <= 300
    assert lch.get("format").get("max_seconds") == 300
    assert "Fallback" in fb["reason"]


def test_extended_path_falls_back_to_default_range(monkeypatch):
    """If the 8-min path raises, generate() must still return a 90-300 s script and mark the fallback."""
    from yan import teaser

    def boom(*_a, **_k):
        raise ValueError("chapter-wise failed on purpose")

    monkeypatch.setattr(longform, "generate_extended", boom)
    lch = teaser.long_channel(CH)
    sigs = _signals()
    # attach enough material so apply() unlocks the 8-min path
    extra = [f"Additional documented DRAM supply fact number {i:02d} about allocation in data centers."
             for i in range(30)]
    sigs[0].setdefault("extra", {})
    have = list((sigs[0].get("extra") or {}).get("claims") or [])
    sigs[0]["extra"]["claims"] = have + extra
    sigs[0]["extra"]["article"] = " ".join(["memoria DRAM inteligencia artificial Counterpoint"] * 800)
    assert budget.plan(sigs)["extended"] is True

    class FileLLM:
        cfg = {}
        def complete(self, prompt, system="", json_mode=True):
            return json.dumps(_pad_long(_script()))

    out = scr.generate(lch, {"topic": "Por qué la RAM está tan cara"}, sigs, FileLLM(), retries=0)
    assert out.get("budget_fallback") or (out.get("budget") or {}).get("fallback")
    assert out["budget"]["max_seconds"] == 300
    assert out["budget"]["extended"] is False
    assert out["estimated_seconds"] <= 300 * 1.15
    assert out["estimated_seconds"] >= 90 * 0.8
    # the long description/tags still cannot carry #shorts
    blob = " ".join([out.get("description") or ""] + list(out.get("hashtags") or []) + list(out.get("tags") or []))
    assert "#shorts" not in blob.lower()


def test_export_sidecar_mentions_fallback():
    from yan import export as exp
    # reuse the private-ish helper through export_video is heavy; check the phrase builder stays in export.py
    text = Path(exp.__file__).read_text(encoding="utf-8")
    assert "Fallback al rango 90" in text



def test_year_span_suffix_is_not_an_invented_figure():
    from yan.content import quality
    allowed = {"2027", "2026", "369"}
    assert quality.unsourced_figures("En 2027-28 los precios siguen altos.", allowed) == []
    assert quality.unsourced_figures("Suplido 2027-28", allowed) == []
    # a real invented 28 must still fail
    assert "28" in quality.unsourced_figures("el precio sube un 28 por ciento", allowed)
    # a month-like tail is not a year span, so 11 stays a figure
    assert "11" in quality.unsourced_figures("la fecha 2026-11 aparece en la nota", allowed)


def test_extended_floor_always_clears_eight_minutes():
    from yan.content import budget
    for target in (420, 480, 540, 900):
        assert longform.extended_floor_seconds(target) == budget.EXTENDED_MIN > budget.MIDROLL_SECONDS == 480


_BODIES = [
    "El 369 por ciento de ingresos que publicó Counterpoint contrasta con un crecimiento de envíos de bits de apenas un 4 por ciento.",
    "Al retirar Crucial del canal minorista, Micron dejó a muchos usuarios sin una vía asequible para ampliar memoria.",
    "La demanda de los centros de datos dedicados a inteligencia artificial se come buena parte de la DRAM y reduce lo que llega a tiendas.",
    "El margen récord que Samsung anunció en DRAM coincide con una tienda donde el precio no baja.",
    "Al destinar más líneas a HBM, SK hynix deja más justa la DRAM clásica que montan los PC.",
    "Hay previsiones de que el contrato de HBM se encarezca entre un 70 y un 140 por ciento ya en 2027.",
    "Las plantas que Micron tiene en marcha no estarán listas para corregir las cifras de 2026.",
    "Varios ensambladores de PC bajan la RAM de sus equipos de entrada porque la DDR5 se ha puesto por las nubes.",
    "La memoria NAND también sube de precio cuando esos mismos fabricantes empujan la producción de HBM.",
    "Hay mediciones de 3DCenter con módulos que se han multiplicado por más de cinco en precio.",
    "Faltan sustratos y eso alarga los plazos de entrega previstos para 2026.",
    "Nadie en el análisis espera un respiro de precios antes de que esas plantas fabriquen de forma estable.",
    "El esquema de una CPU por cada dos GPU redistribuye la DRAM del servidor y tira aún más de la demanda.",
    "Las nubes planean gastar más en DRAM y NAND en 2027, y eso deja poco margen al resto del mercado.",
    "Un módulo DDR5 cuesta hoy bastante más que hace un año, y la diferencia ya se nota al configurar un PC.",
    "En el horizonte cercano no se ve una corrección, porque la inteligencia artificial sigue pidiendo memoria.",
]


def _voice(opener: str, n: int, tag: str, *, _n=[0]) -> str:
    """Grounded padding with a distinct body per call so duplicate_pairs does not fire."""
    body = _BODIES[_n[0] % len(_BODIES)]
    _n[0] += 1
    text = f"{opener} {body} Nota {tag}."
    words = text.split()
    filler = f"Ese matiz {tag} importa cuando se mira el precio de la memoria en tienda."
    while len(words) < n:
        words += filler.split()
    return " ".join(words[:n])


class _SeqLLM:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def complete(self, prompt, system="", json_mode=True):
        self.prompts.append(prompt)
        if not self.replies:
            raise AssertionError(f"unexpected LLM call, prompt starts: {prompt[:180]}")
        return self.replies.pop(0)


def test_write_chapter_expands_when_the_draft_is_only_too_short():
    from yan import teaser
    lch = teaser.long_channel(CH)
    sigs = _signals()
    short = {
        "beats": [
            {"voice": "Counterpoint midió un 369% de subida en los ingresos mundiales por DRAM este trimestre.",
             "chapter": "La subida", "on_screen": "369%"},
            {"voice": "Micron dejó de vender Crucial al público y eso recorta las opciones de ampliar el equipo.",
             "on_screen": "Crucial"},
        ]
    }
    long_beats = {
        "beats": [
            {"voice": _voice("Counterpoint midió", 50, "uno"), "chapter": "La subida", "on_screen": "369%"},
            {"voice": _voice("Micron recortó", 50, "dos"), "on_screen": "Crucial"},
            {"voice": _voice("Los centros", 50, "tres"), "on_screen": "Centros"},
        ]
    }
    llm = _SeqLLM([json.dumps(short), json.dumps(long_beats)])
    chapter = {
        "title": "La subida",
        "facts": [
            "Counterpoint: los ingresos mundiales por DRAM subieron un 369% este trimestre.",
            "Micron dejó de vender Crucial al público y recorta las opciones de ampliar el equipo.",
        ],
    }
    beats = longform.write_chapter(
        lch, {"topic": "Por qué la RAM está tan cara"}, sigs, llm, chapter,
        index=0, total=8, prev_lines=[], used_openers=[], used_facts=[], lang="es",
    )
    assert len(beats) == 3
    words = sum(len((b["voice"] or "").split()) for b in beats)
    assert words >= 110
    assert any("EXPAND_CHAPTER" in p for p in llm.prompts)


def test_lengthen_groups_lifts_a_script_just_under_the_floor():
    from yan import teaser
    lch = teaser.long_channel(CH)
    sigs = _rich_signals()
    openers = [
        "Counterpoint detalla", "En centros", "Micron reaccionó", "Crucial desapareció",
        "La inteligencia", "Este trimestre", "A corto", "Por eso",
        "Samsung reportó", "SK priorizó", "Los analistas",
    ]
    groups = []
    chapters = []
    facts = [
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
        "TrendForce prevé contratos de DRAM más caros durante todo el primer semestre.",
        "Las consolas nuevas también pagan más por la memoria GDDR que montan.",
        "Los integradores de PC ofrecen equipos con 16 GB donde antes ponían 32 GB.",
        "Algunas tiendas limitan las unidades de DDR5 que vende cada cliente.",
        "Los portátiles de gama baja vuelven a llegar con memoria soldada y escasa.",
        "Los fabricantes de móviles retrasan modelos por el coste de la LPDDR5X.",
        "La memoria de segunda mano se revaloriza en los mercados de reventa.",
        "Los centros de datos firman contratos de suministro a varios años vista.",
    ]
    for i, op in enumerate(openers):
        title = f"Capítulo {i + 1}"
        chapters.append({"title": title, "facts": [facts[i], facts[i + 5]]})
        groups.append([
            {"voice": _voice(op, 35, f"c{i}a"), "chapter": title, "on_screen": "Dato"},
            {"voice": _voice(f"Además {i}", 35, f"c{i}b"), "on_screen": "Dato"},
            {"voice": _voice(f"Después {i}", 35, f"c{i}c"), "on_screen": "Dato"},
        ])
    est = longform._estimate([b["voice"] for g in groups for b in g], "es")
    assert est < longform.extended_floor_seconds(540)
    expanded = {
        "beats": [
            {"voice": _voice("Analistas advierten", 50, "exp1"), "chapter": "Capítulo 1", "on_screen": "DRAM"},
            {"voice": _voice("Nadie espera", 50, "exp2"), "on_screen": "2026"},
            {"voice": _voice("Esa escasez", 50, "exp3"), "on_screen": "Precio"},
            {"voice": _voice("Comprar módulos", 50, "exp4"), "on_screen": "DDR5"},
        ]
    }
    def expanded_n(k):
        return {"beats": [
            {"voice": _voice(f"Analistas {k}", 50, f"exp{k}a"), "chapter": "Capítulo 1", "on_screen": "DRAM"},
            {"voice": _voice(f"Nadie espera {k}", 50, f"exp{k}b"), "on_screen": "2026"},
            {"voice": _voice(f"Esa escasez {k}", 50, f"exp{k}c"), "on_screen": "Precio"},
            {"voice": _voice(f"Comprar módulos {k}", 50, f"exp{k}d"), "on_screen": "DDR5"},
        ]}

    llm = _SeqLLM([json.dumps(expanded_n(k)) for k in "abcdef"])      # one distinct expansion per chapter (06-12: repeats are repaired away)
    out = longform.lengthen_groups(
        lch, {"topic": "Por qué la RAM está tan cara"}, sigs, llm,
        {"chapters": chapters}, groups, lang="es", target_seconds=540,
        used_facts=[f for ch in chapters for f in ch["facts"]],
    )
    est2 = longform._estimate([b["voice"] for g in out for b in g], "es")
    assert est2 >= longform.extended_floor_seconds(540)
    assert any("EXPAND_CHAPTER" in p for p in llm.prompts)


def test_fallback_error_is_not_chained_to_the_eight_min_failure(monkeypatch):
    from yan import teaser

    def boom(*_a, **_k):
        raise ValueError("chapter-wise failed on purpose")

    def also_boom(*_a, **_k):
        raise ValueError("standard path failed on purpose")

    monkeypatch.setattr(longform, "generate_extended", boom)
    monkeypatch.setattr(scr, "_generate_standard", also_boom)
    lch = teaser.long_channel(CH)
    sigs = _rich_signals()
    with pytest.raises(ValueError, match="standard path failed") as ei:
        scr.generate(lch, {"topic": "Por qué la RAM está tan cara"}, sigs, object(), retries=0)
    assert ei.value.__cause__ is None
    assert ei.value.__suppress_context__ is True



def test_finalize_skips_a_hook_that_restates_the_first_beat():
    from yan import teaser
    lch = teaser.long_channel(CH)
    s = _pad_long(_script())
    first = s["beats"][0]["voice"]
    alt = "SK hynix destinó más capacidad a HBM y eso aprieta la DRAM convencional de los PC."
    other = "3DCenter documenta subidas de más de cinco veces en algunos módulos de DDR5."
    s["hooks"] = [first, alt, other]
    out = scr.finalize(s, lch, _signals())
    assert out["hook"] != first
    assert out["hook"] in (alt, other)



def test_generate_extended_resumes_saved_chapters(tmp_path, monkeypatch):
    """Already-saved chapters are reused; only the missing ones are written."""
    wrote = []

    def fake_write(channel, opp, signals, llm, chapter, *, index, total, **_k):
        wrote.append(index)
        return [{"voice": f"nuevo {index}", "chapter": chapter.get("title") or f"C{index + 1}"},
                {"voice": f"cierre {index}"}]

    outline = {"chapters": [{"title": f"Capítulo {i + 1}", "facts": ["a", "b"]} for i in range(8)]}
    adir = tmp_path / "attempt-1"
    adir.mkdir(parents=True)
    (adir / "outline.json").write_text(json.dumps(outline), encoding="utf-8")
    for i in range(3):
        beats = [{"voice": f"guardado {i}", "chapter": f"Capítulo {i + 1}"}, {"voice": f"fin {i}"}]
        (adir / f"chapter-{i + 1:02d}.json").write_text(json.dumps(beats), encoding="utf-8")

    monkeypatch.setattr(longform, "build_outline", lambda *_a, **_k: outline)
    monkeypatch.setattr(longform, "validate_outline", lambda *_a, **_k: None)
    monkeypatch.setattr(longform, "write_chapter", fake_write)
    monkeypatch.setattr(longform, "check_chapter", lambda *a, **k: None)
    monkeypatch.setattr(longform, "lengthen_groups", lambda *a, **k: k.get("groups") or a[5])
    monkeypatch.setattr(longform, "write_wrap", lambda *_a, **_k: {
        "hooks": ["h1", "h2", "h3"], "cta": "comenta", "titles": ["t1", "t2", "t3"],
        "thumbnail_text": "RAM", "description": "desc", "tags": ["ram"], "hashtags": ["#RAM"],
    })
    monkeypatch.setattr(longform, "extended_floor_seconds", lambda *_a, **_k: 0)

    def fake_finalize(s, channel, signals):
        s["estimated_seconds"] = 450
        s["budget"] = {"extended": True, "target_seconds": 540, "max_seconds": 540}
        return s

    monkeypatch.setattr("yan.content.script.finalize", fake_finalize)
    from yan.content import budget as bud
    monkeypatch.setattr(bud, "plan", lambda *_a, **_k: {
        "extended": True, "target_seconds": 540, "max_seconds": 540, "min_seconds": 90,
    })

    from yan import teaser
    lch = teaser.long_channel(CH)
    out = longform.generate_extended(
        lch, {"topic": "RAM cara"}, _rich_signals(), object(),
        retries=1, checkpoint_dir=tmp_path,
    )
    assert wrote == [3, 4, 5, 6, 7], wrote
    assert (tmp_path / "attempt-1" / "chapter-04.json").exists()
    assert (tmp_path / "attempt-1" / "script.json").exists()
    assert out["estimated_seconds"] == 450
    # first three voices came from disk
    assert out["beats"][0]["voice"] == "guardado 0"
