"""Evergreen topics (Wikipedia), small-channel outliers and the evergreen quota in topic selection.
No network: the Wikipedia API and yt-dlp are replaced by fakes."""
import json
import shutil
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from yan.config import load_channel  # noqa: E402
from yan.research.base import Signal, fingerprint  # noqa: E402

ARTICLE = ("La batalla de las Navas de Tolosa se libró el 16 de julio de 1212 cerca de Santa Elena, en Jaén. "
           "Enfrentó a una coalición cristiana contra el ejército almohade del califa Muhammad an-Nasir. "
           "Las crónicas hablan de unos 12 000 caballeros cristianos, aunque los historiadores rebajan esa cifra. "
           "El ejército almohade pudo superar los 30 000 hombres según las estimaciones modernas más prudentes. "
           "Tras la derrota, el poder almohade en la península entró en declive durante las décadas siguientes. "
           "La victoria abrió el valle del Guadalquivir a Castilla, que tomó Córdoba en 1236 y Sevilla en 1248.")


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    shutil.copytree(ROOT / "channels", tmp_path / "channels")
    shutil.copy(ROOT / "settings.example.toml", tmp_path / "settings.example.toml")
    import yan.config as cfg
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    return tmp_path


class _Judge:
    """Fake local model: says "yes" only for the titles it is given."""
    def __init__(self, yes):
        self.yes, self.asked, self.unloaded = set(yes), [], False

    def complete(self, prompt, system="", json_mode=True):
        title = prompt.split("Wikipedia article: ", 1)[1].split("\n", 1)[0]
        self.asked.append(title)
        return json.dumps({"about": "x", "answer": "yes" if title in self.yes else "no"})

    def unload(self):
        self.unloaded = True


def _wiki(monkeypatch, search_hits):
    from yan.research import evergreen
    calls = []

    def fake_api(lang, **p):
        calls.append(p)
        if p.get("list") == "search":
            return {"query": {"search": search_hits}}
        if p.get("exintro"):
            return {"query": {"pages": [{"title": t, "extract": "Entradilla de " + t} for t in p["titles"].split("|")]}}
        return {"query": {"pages": [{"title": p["titles"], "extract": ARTICLE}]}}
    monkeypatch.setattr(evergreen, "_api", fake_api)
    monkeypatch.setattr(evergreen, "PAUSE", 0)
    monkeypatch.setattr(evergreen.Evergreen, "_done", lambda self: set())
    return evergreen, calls


def test_evergreen_collects_long_wikipedia_articles_with_facts(monkeypatch):
    evergreen, calls = _wiki(monkeypatch, [{"title": "Batalla de las Navas de Tolosa", "wordcount": 6000},
                                           {"title": "Navas (desambiguación)", "wordcount": 9000},
                                           {"title": "Batalla corta", "wordcount": 300}])
    ch = load_channel("historia-es")
    col = evergreen.Evergreen(ch, {})
    col.llm = _Judge(["Batalla de las Navas de Tolosa"])
    sigs = col.collect()
    assert len({s.topic for s in sigs}) == 1 and sigs[0].topic == "Batalla de las Navas de Tolosa"
    s = sigs[0]
    assert s.url == "https://es.wikipedia.org/wiki/Batalla_de_las_Navas_de_Tolosa" and s.extra["evergreen"]
    assert s.extra["niche_ok"] and col.llm.unloaded
    assert len(s.extra["claims"]) >= 3 and any("1212" in c for c in s.extra["claims"])
    assert "srsort" not in calls[0] and calls[0]["srprop"] == "wordcount"   # relevance: articles ABOUT the word
    from yan.research.scoring import score
    r = score(s.topic, sigs, ch.cfg, [])
    assert r["niche_fit"]["ok"], r["niche_fit"]                       # searched with the niche's queries + judged
    assert r["factors"]["recency"]["why"] == "tema atemporal: no caduca"
    assert r["score"] >= 45


def test_evergreen_leaves_out_articles_of_another_field(monkeypatch):
    """30-11-2026: motor-es got «Marc Almond», naturaleza-es «Ocupación japonesa de Corea»."""
    evergreen, _ = _wiki(monkeypatch, [{"title": t, "wordcount": 5000} for t in (
        "Marc Almond", "Automóvil", "Automóvil (película)", "TVR (automóviles)")])
    ch = load_channel("motor-es")
    ch.cfg["research"]["evergreen"]["queries"] = ["automóvil"]
    col = evergreen.Evergreen(ch, {})
    col.llm = _Judge(["TVR (automóviles)"])
    sigs = col.collect()
    assert [s.topic for s in sigs] == ["TVR (automóviles)"]
    assert "Automóvil" not in col.llm.asked                            # the bare field: not even asked
    assert "Automóvil (película)" not in col.llm.asked                 # another field by its title
    assert "Marc Almond" in col.llm.asked
    # an evergreen signal the model did not approve does not pass the niche gate just because of its query
    from yan.research.scoring import niche_fit
    old = Signal("evergreen", "Marc Almond", "x", "https://es.wikipedia.org/wiki/Marc_Almond",
                 extra={"claims": ["a" * 50] * 3, "evergreen": True, "query": "automóvil"})
    assert not niche_fit("Marc Almond", [old], ch.cfg)["ok"]


def test_evergreen_without_an_answer_from_the_model_keeps_nothing(monkeypatch):
    evergreen, _ = _wiki(monkeypatch, [{"title": "Batalla de Lepanto", "wordcount": 6000}])

    class Down:
        def complete(self, *a, **k):
            raise ConnectionError("ollama apagado")
    col = evergreen.Evergreen(load_channel("historia-es"), {})
    col.llm = Down()
    assert col.collect() == []


def test_outliers_need_a_small_channel_and_attach_only_to_matching_topics(sandbox, monkeypatch):
    from yan.research import outliers
    ch = load_channel("historia-es")
    col = outliers.Outliers(ch, {})
    monkeypatch.setattr(col, "search", lambda q, n: [
        {"id": "a", "title": "El secreto de la batalla de las Navas de Tolosa", "views": 80000, "channel_id": "small",
         "channel": "Canal pequeño", "url": "https://youtu.be/a", "query": q},
        {"id": "b", "title": "La batalla de Navas de Tolosa explicada", "views": 900000, "channel_id": "big",
         "channel": "Canal grande", "url": "https://youtu.be/b", "query": q},
        {"id": "c", "title": "Recetas de cocina", "views": 1000, "channel_id": "small", "channel": "x", "url": "u", "query": q}])
    lookups = []
    monkeypatch.setattr(col, "subscribers", lambda cid: lookups.append(cid) or {"small": 4000, "big": 2_000_000}[cid])
    sigs = col.collect()
    assert [s.url for s in sigs] == ["https://youtu.be/a"]            # big channel and low views are not outliers
    assert sigs[0].metrics == {"views": 80000, "subs": 4000, "multiple": 20.0} and sigs[0].extra["boost_only"]
    assert sorted(lookups) == ["big", "small"]
    lookups.clear()
    assert len(col.collect()) == 1 and lookups == []                  # cached for a day: YouTube is asked once

    topic = Signal("evergreen", "Batalla de las Navas de Tolosa", "En 1212...", "https://es.wikipedia.org/wiki/x",
                   extra={"claims": ["a" * 50] * 3, "evergreen": True, "query": "batalla"})
    other = Signal("news", "Hallan una villa romana en Lugo", "Hallan una villa romana en Lugo", "https://n.example/1")
    by = outliers.attach({topic.topic: [topic], other.topic: [other], sigs[0].topic: sigs})
    assert set(by) == {topic.topic, other.topic}                       # the outlier is never a topic by itself
    assert [s.collector for s in by[topic.topic]] == ["evergreen", "outliers"] and len(by[other.topic]) == 1
    from yan.research.scoring import score
    with_boost = score(topic.topic, by[topic.topic], ch.cfg, [])
    without = score(topic.topic, [topic], ch.cfg, [])
    assert with_boost["score"] > without["score"]
    assert "canal pequeño (4000 subs)" in with_boost["factors"]["outlier"]["why"]


def _opp(slug, topic, score, evergreen=False, status="new", created=None):
    from yan import db
    src = [{"collector": "evergreen" if evergreen else "news", "topic": topic, "title": topic,
            "url": "https://x.example/" + fingerprint(topic), "published_at": "", "metrics": {},
            "source_domain": "x.example", "extra": {"claims": ["c" * 50] * 3, "evergreen": evergreen,
                                                     "query": "batalla" if evergreen else None}}]
    with db.connect() as con:
        con.execute("INSERT INTO opportunities(channel,topic,score,factors,sources,fingerprint,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (slug, topic, score, "{}", json.dumps(src), fingerprint(topic), status,
                                                created or time.time()))
        return con.execute("SELECT id FROM opportunities WHERE fingerprint=?", (fingerprint(topic),)).fetchone()[0]


def test_select_mixes_in_evergreen_topics_until_the_share_is_met(sandbox, monkeypatch):
    from yan import pipeline
    monkeypatch.setattr(pipeline, "_feedback_model", lambda: None)
    monkeypatch.setattr(pipeline, "check_freshness", lambda r: None)
    ch = load_channel("historia-es")
    assert ch.get("strategy", "evergreen_share") == 0.4
    news_ids = [_opp("historia-es", t, 70 - i) for i, t in enumerate([
        "Hallazgo arqueológico en Jaén", "Un museo de Roma recupera una estatua", "Excavación romana en Lugo",
        "Historiadores revisan un códice medieval", "Yacimiento íbero bajo un parking de Valencia"])]
    ev_ids = [_opp("historia-es", f"Batalla de {w}", 50, evergreen=True) for w in ("Covadonga", "Lepanto", "Bailén")]
    low = _opp("historia-es", "Batalla de Clavijo", 40, evergreen=True)          # under evergreen_min_score
    assert pipeline.evergreen_wanted(ch) is False                     # an evergreen topic is already waiting
    picked = [pipeline.select(ch, max_age_days=4)["id"] for _ in range(5)]
    # no history -> evergreen first; then each pick looks at the share so far: 1/1, 1/2 -> news; 1/3 < 0.4 -> evergreen
    assert picked == [ev_ids[0], news_ids[0], news_ids[1], ev_ids[1], news_ids[2]]
    assert low not in picked
    old_news = _opp("historia-es", "Noticia de hace dos semanas sobre un museo", 90, created=time.time() - 14 * 86400)
    old_ev = _opp("historia-es", "Imperio de Malí", 55, evergreen=True, created=time.time() - 30 * 86400)
    rest = [pipeline.select(ch, max_age_days=4)["id"] for _ in range(3)]
    assert old_ev in rest and old_news not in rest                     # evergreen topics do not expire with age
    from yan import db
    with db.connect() as con:
        assert con.execute("SELECT status FROM opportunities WHERE id=?", (old_news,)).fetchone()[0] == "expired"


def test_evergreen_wanted_triggers_research_when_no_evergreen_is_waiting(sandbox, monkeypatch):
    from yan import pipeline
    ch = load_channel("historia-es")
    _opp("historia-es", "Hallazgo arqueológico en Jaén", 70)
    assert pipeline.evergreen_wanted(ch) is True
    ch.cfg["strategy"]["evergreen_share"] = 0
    assert pipeline.evergreen_wanted(ch) is False


def test_research_skips_unknown_collectors(sandbox, monkeypatch, caplog):
    """An unknown name in collectors must not crash research (the running factory
    reloads channel.toml every video, but only loads Python at startup)."""
    import logging
    from yan import pipeline
    monkeypatch.setattr(pipeline, "_feedback_model", lambda: None)
    ch = load_channel("historia-es")
    ch.cfg["research"]["collectors"] = ["no_existe", "tampoco"]
    caplog.set_level(logging.WARNING, logger="yan")
    report = {}
    opps = pipeline.research(ch, report_out=report)
    assert opps == []
    assert [c["name"] for c in report["collectors"]] == ["no_existe", "tampoco"]
    assert all(c["ok"] is False and "not in REGISTRY" in c["reason"] for c in report["collectors"])
    assert "no_existe" in caplog.text and "tampoco" in caplog.text


def test_shopping_sections_are_off_niche_even_without_deal_words():
    """30-11-2026: «Un iPad por menos de 200 euros...» (applesfera.com/seleccion/) was made as a tech-es video."""
    from yan.research.scoring import niche_fit, shopping_url
    ch = load_channel("tech-es")
    t = "Un iPad por menos de 200 euros para tareas sencillas como leer o navegar por Internet"
    deal = [Signal("news", t, t, "https://www.applesfera.com/seleccion/ipad-200-euros-para-tareas-sencillas")]
    assert not niche_fit(t, deal, ch.cfg)["ok"]
    news = [Signal("news", t, t, "https://www.applesfera.com/ipad/apple-presenta-un-ipad-nuevo")]
    assert niche_fit(t, news, ch.cfg)["ok"]
    assert shopping_url("https://www.diariomotor.com/noticia/oferta-dacia-duster-eco-g-noviembre-2026/")
    assert not shopping_url("https://efeverde.com/el-control-de-la-venta-de-marfil-el-72-de-la-oferta-online/")
    assert not shopping_url("https://www.xataka.com/robotica-e-ia/openai-lanza-un-modelo")
