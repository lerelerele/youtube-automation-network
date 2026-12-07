"""News research, evidence, originality/grounding gates, export folder and the continuous factory."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from yan.config import load_channel  # noqa: E402
from yan.research import news  # noqa: E402

NOW = format_datetime(datetime.now(timezone.utc))

RSS = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Outlet A</title>
<item><title><![CDATA[Nvidia presenta la RTX 6090: precio y fecha de lanzamiento]]></title>
<link>https://a.example/rtx-6090</link><pubDate>{NOW}</pubDate><dc:creator>X</dc:creator>
<description><![CDATA[<p>Nvidia ha presentado hoy su nueva tarjeta gráfica para el mercado doméstico de gama alta.</p>
<script>var x = "no debe salir 999";</script><figure><figcaption>Imagen: Nvidia 12345</figcaption></figure>
<p>La RTX 6090 costará 2.199 euros y llegará a las tiendas el 30 de enero de 2027. Es un precio elevado.</p>
<p>Suscríbete a nuestra newsletter y recibe 10 noticias cada día en tu correo.</p>
<p>Según la compañía, rinde un 40% más que la generación anterior con el mismo consumo eléctrico.</p>]]></description></item>
<item><title>Una receta de lentejas que triunfa en redes</title><link>https://a.example/lentejas</link>
<pubDate>{NOW}</pubDate><description>Corta.</description></item>
<item><title>Noticia vieja sobre móviles</title><link>https://a.example/vieja</link>
<pubDate>Mon, 02 Jan 2023 10:00:00 +0100</pubDate><description>x</description></item>
</channel></rss>""".encode()

ATOM = f"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>Outlet B</title>
<entry><title>La RTX 6090 de Nvidia ya tiene precio y fecha de lanzamiento</title>
<link rel="alternate" href="https://b.example/nvidia-rtx-6090"/><link rel="replies" href="https://b.example/c"/>
<updated>{datetime.now(timezone.utc).isoformat()}</updated>
<content type="html">&lt;p&gt;La nueva gráfica de Nvidia se pondrá a la venta por 2.199 euros a finales de enero.&lt;/p&gt;</content></entry>
</feed>""".encode()


def test_parse_rss_and_atom_and_extract_facts():
    a, b = news.parse_feed(RSS), news.parse_feed(ATOM)
    assert [i["url"] for i in a] == ["https://a.example/rtx-6090", "https://a.example/lentejas", "https://a.example/vieja"]
    assert a[0]["published"] == datetime.now(timezone.utc).date().isoformat() and a[2]["published"] == "2023-01-02"
    assert "999" not in a[0]["text"] and "12345" not in a[0]["text"]            # script and figure are not article text
    assert b[0]["url"] == "https://b.example/nvidia-rtx-6090" and "2.199 euros" in b[0]["text"]
    facts = news.facts_from_text(a[0]["text"])
    assert any("2.199 euros" in f for f in facts) and any("40%" in f for f in facts)
    assert not any("newsletter" in f.lower() for f in facts)                       # boilerplate is not a fact
    assert facts[0].startswith("Nvidia ha presentado")                             # the lede comes first


def test_same_story_in_two_outlets_is_one_topic(tmp_path):
    fa, fb = tmp_path / "a.xml", tmp_path / "b.xml"
    fa.write_bytes(RSS)
    fb.write_bytes(ATOM)
    ch = load_channel("tech-es")
    ch.cfg["research"]["news"] = {"feeds": [fa.as_uri(), fb.as_uri(), (tmp_path / "missing.xml").as_uri()], "max_age_days": 3}
    col = news.News(ch, {})
    sigs = col.collect()
    assert [s["ok"] for s in col.status] == [True, True, False]                   # a dead feed is reported, not fatal
    topics = {s.topic for s in sigs}
    assert len(sigs) == 3 and len(topics) == 2                                     # old article dropped; RTX story merged
    rtx = [s for s in sigs if "6090" in s.topic]
    assert len(rtx) == 2 and rtx[0].metrics["outlets"] == 2 and {s.source_domain for s in rtx} == {"a.example", "b.example"}
    from yan.research.scoring import score
    r = score(rtx[0].topic, rtx, ch.cfg, [])
    assert r["niche_fit"]["ok"] and r["score"] >= 55 and r["factors"]["outlier"]["evidence"] == "estimate"
    lentejas = [s for s in sigs if "lentejas" in s.topic]
    assert score(lentejas[0].topic, lentejas, ch.cfg, [])["score"] == 0           # off-niche for a tech channel


def test_hackernews_parse_filters_by_points():
    raw = json.dumps({"hits": [
        {"title": "Show HN: A new GPU scheduler", "url": "https://x.example/gpu", "points": 400, "num_comments": 90,
         "created_at": "2026-11-16T05:00:00Z", "objectID": "1"},
        {"title": "Small thing", "url": "https://x.example/s", "points": 20, "created_at": "2026-11-16T05:00:00Z", "objectID": "2"},
        {"title": "Ask HN: no url", "url": None, "points": 900, "objectID": "3"}]}).encode()
    sigs = news.HackerNews(load_channel("tech-en"), {}).parse(raw)
    assert len(sigs) == 1 and sigs[0].topic == "A new GPU scheduler" and sigs[0].metrics["points"] == 400


def test_enrich_reads_only_what_is_needed(monkeypatch):
    monkeypatch.setattr(news, "allowed", lambda url: "blocked" not in url)
    pages = {"https://ok.example/a": "El fabricante ha subido el precio de sus chips este trimestre por la demanda. "
                                     "La subida media es del 15% respecto al año anterior según sus cuentas. "
                                     "La empresa espera ingresar 3.000 millones más durante el próximo ejercicio fiscal."}
    calls = []

    def fetch(url):
        calls.append(url)
        return pages[url]
    sigs = [{"title": "full", "url": "https://full.example/x", "extra": {"claims": ["a" * 50, "b" * 50, "c" * 50]}},
            {"title": "video", "url": "https://youtu.be/abc", "extra": {}},
            {"title": "robots", "url": "https://blocked.example/x", "extra": {}},
            {"title": "trend", "url": "", "extra": {"news": [{"title": "n", "url": "https://ok.example/a"}]}}]
    out, log = news.enrich(sigs, max_pages=4, fetch=fetch)
    assert calls == ["https://ok.example/a"]                                       # full one skipped, video skipped, robots obeyed
    assert out[3]["url"] == "https://ok.example/a" and len(out[3]["extra"]["claims"]) == 3
    assert [l["ok"] for l in log] == [False, True] and "robots" in log[0]["reason"]
    assert news.count_facts(out) == 6


# ------------------------------------------------------------------ script gates
def _fixture():
    ch = load_channel("tech-es")
    res = json.loads((ROOT / "channels/tech-es/research/2026-11-15_ram.json").read_text(encoding="utf-8"))
    sigs = [{"title": s["title"], "url": s.get("url", ""), "extra": {"claims": s.get("claims", [])}, "metrics": {},
             "published_at": s.get("published_at", "")} for s in res["signals"]]
    s = json.loads((ROOT / "channels/tech-es/research/2026-11-15_ram.script.json").read_text(encoding="utf-8"))
    return ch, sigs, s


def test_script_gates_reject_copied_lines_and_invented_names():
    from yan.content import script as scr
    ch, sigs, s = _fixture()
    assert scr.finalize(json.loads(json.dumps(s)), ch, sigs)["grounding"]["names_not_in_evidence"] == []

    copied = json.loads(json.dumps(s))
    sigs2 = sigs + [{"title": "x", "url": "https://x.example", "extra": {"claims": [
        "La memoria se ha encarecido porque los centros de datos de inteligencia artificial compran casi toda la producción disponible"]}}]
    copied["beats"][0]["voice"] = ("La memoria se ha encarecido porque los centros de datos de inteligencia artificial "
                                   "compran casi toda la producción.")
    with pytest.raises(ValueError, match="copy a source"):
        scr.finalize(copied, ch, sigs2)

    invented = json.loads(json.dumps(s))
    invented["beats"][1]["voice"] += " Lo confirma Zorblax Industries junto a Pepito Grillo y la consultora Fakemetrics."
    with pytest.raises(ValueError, match="not in the EVIDENCE"):
        scr.finalize(invented, ch, sigs)
    assert scr.ungrounded_names(["Todo Sustantivo Wird Gross geschrieben."], sigs, set(), "de") == []


def test_evidence_block_fits_a_local_model():
    from yan.content.script import evidence_block
    sigs = [{"title": f"t{i}", "url": f"https://e.example/{i}", "extra": {"claims": ["x" * 250] * 7}, "metrics": {}}
            for i in range(30)]
    block = evidence_block(sigs)
    assert len(block) <= 9300 and "URL: https://e.example/0" in block
    thin = [{"title": "only a headline", "url": "https://h.example", "extra": {}}] + sigs[:1]
    assert evidence_block(thin).splitlines()[0].startswith("- [] t0")              # signals with facts go first


# ------------------------------------------------------------------ export
def test_safe_name_is_a_valid_windows_file_name():
    from yan.export import safe_name
    assert safe_name("¿Por qué sube la RAM? Nvidia: 4/1 <ya>") == "Por qué sube la RAM Nvidia - 4-1 ya"
    assert safe_name('  a\\b|c*"d"...  ') == "a-b-cd"
    assert safe_name("CON") == "_CON" and safe_name("") == "video" and safe_name("???") == "video"
    long = safe_name("palabra " * 40)
    assert len(long) <= 90 and not long.endswith(" ") and long.endswith("palabra")
    for bad in '\\/:*?"<>|':
        assert bad not in safe_name(f"x{bad}y{bad}")


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """An isolated project root with real channels and an empty data dir."""
    for d in ("channels", "assets/lexicon"):
        shutil.copytree(ROOT / d, tmp_path / d)
    shutil.copy(ROOT / "settings.example.toml", tmp_path / "settings.example.toml")
    import yan.config as cfg
    import yan.export as ex
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setattr(ex, "ROOT", tmp_path)
    return tmp_path


def _ready_video(root: Path, vid: str, opp_id: int, topic: str, created: float, slug="tech-es", kind="short"):
    from yan import db
    run = root / "data" / "runs" / slug / vid
    run.mkdir(parents=True)
    (run / "final.mp4").write_bytes(b"MP4" + vid.encode())
    (run / "thumbnail.jpg").write_bytes(b"JPG")
    (run / "seo.json").write_text(json.dumps({"title": "Título SEO", "description": "Desc\n\nFuentes:\nhttps://a.example",
                                             "tags": ["ram", "ia"], "thumbnail": str(run / "thumbnail.jpg") if kind == "long" else None}),
                                  encoding="utf-8")
    (run / "qa.json").write_text(json.dumps({"pass": True, "duration": 49.9, "checks": [
        {"check": "visual variety", "pass": False, "blocking": False}]}), encoding="utf-8")
    (run / "tts.json").write_text(json.dumps({"engine": "chatterbox", "owner_voice": True}), encoding="utf-8")
    (run / "script.json").write_text(json.dumps({"grounding": {"names_not_in_evidence": []}}), encoding="utf-8")
    with db.connect() as con:
        con.execute("INSERT OR IGNORE INTO opportunities(id,channel,topic,score,sources,fingerprint,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (opp_id, slug, topic, 66.2, "[]", f"fp{opp_id}", "produced", created))
        con.execute("INSERT INTO videos(id,channel,opportunity_id,status,title,run_dir,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (vid, slug, opp_id, "ready", "Título SEO", str(run), created, created))
    return run


def test_export_folder_has_only_finished_files_named_after_the_topic(sandbox):
    from yan import export
    t = time.time()
    _ready_video(sandbox, "20261115-tech-es-aaaa", 1, "Por qué la RAM está tan cara: la IA", t - 86400)
    _ready_video(sandbox, "20261116-tech-es-aaaa", 1, "Por qué la RAM está tan cara: la IA", t)      # re-render of the same topic
    _ready_video(sandbox, "20261116-tech-es-bbbb", 2, "Por qué la RAM está tan cara  :  la IA", t)      # different topic, same file name
    done = export.export_pending()
    folder = sandbox / "listos" / "tech-es"
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["Por qué la RAM está tan cara - la IA (2).mp4", "Por qué la RAM está tan cara - la IA (2).txt",
                     "Por qué la RAM está tan cara - la IA.mp4", "Por qué la RAM está tan cara - la IA.txt"]
    assert len([d for d in done if d.get("file")]) == 2                            # the older render was superseded
    contents = {(folder / n).read_bytes() for n in names if n.endswith(".mp4")}
    assert contents == {b"MP420261116-tech-es-aaaa", b"MP420261116-tech-es-bbbb"}
    txt = (folder / "Por qué la RAM está tan cara - la IA.txt").read_text(encoding="utf-8-sig")
    assert txt.startswith("TÍTULO\nTítulo SEO\n\nDESCRIPCIÓN\nDesc") and "ETIQUETAS\nram, ia" in txt
    assert "clonada del autor" in txt and "AVISOS" in txt and "visual variety" in txt
    assert not list(folder.glob("*.part"))
    # exported once: deleting the files after publishing does not bring them back
    for p in folder.iterdir():
        p.unlink()
    assert export.export_pending() == [] and not list(folder.iterdir())


def test_export_refuses_a_video_that_failed_qa(sandbox):
    from yan import export
    run = _ready_video(sandbox, "v1", 1, "tema", time.time())
    (run / "qa.json").write_text(json.dumps({"pass": False, "checks": []}), encoding="utf-8")
    out = export.export_pending()
    assert "failed QA" in out[0]["error"] and not (sandbox / "listos" / "tech-es").exists()


# ------------------------------------------------------------------ factory (pipeline.make replaced by fakes)
FACTS = ["El fabricante ha subido el precio de sus chips un 15% este trimestre por la demanda.",
         "La empresa espera ingresar 3.000 millones más durante el próximo ejercicio fiscal.",
         "Los analistas calculan que la escasez durará al menos hasta finales de 2027."]


def _opp(slug, topic, score=70.0, facts=FACTS, status="new", created=None):
    from yan import db
    from yan.research.base import fingerprint
    sig = [{"collector": "news", "topic": topic, "title": topic, "url": "https://a.example/" + fingerprint(topic),
            "published_at": "", "metrics": {}, "source_domain": "a.example", "extra": {"claims": list(facts)}}]
    with db.connect() as con:
        con.execute("INSERT INTO opportunities(channel,topic,score,factors,sources,fingerprint,status,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?)", (slug, topic, score, "{}", json.dumps(sig), fingerprint(topic), status,
                                                created or time.time()))
        return con.execute("SELECT id FROM opportunities WHERE channel=? AND fingerprint=?", (slug, fingerprint(topic))).fetchone()[0]


def _status(oid):
    from yan import db
    with db.connect() as con:
        return dict(con.execute("SELECT status, attempts, last_error FROM opportunities WHERE id=?", (oid,)).fetchone())


@pytest.fixture
def fab(sandbox, monkeypatch):
    from yan import factory, pipeline
    st = (sandbox / "settings.example.toml").read_text(encoding="utf-8").replace('provider = "ollama"', 'provider = "file"')
    (sandbox / "settings.toml").write_text(st, encoding="utf-8")
    monkeypatch.setattr(factory, "sleep", lambda s: (_ for _ in ()).throw(factory.Stop()))   # never really sleep in tests
    monkeypatch.setattr(pipeline, "research", lambda ch, **k: [])
    calls = []

    def fake_make(ch, opp, llm_cfg=None, video_id=None, force_from=None, script_obj=None):
        from yan import db
        calls.append({"topic": opp["topic"], "video_id": video_id, "force_from": force_from})
        behaviour = fake_make.plan.get(opp["topic"], ["ok"])
        what = behaviour.pop(0) if len(behaviour) > 1 else behaviour[0]
        with db.connect() as con:
            con.execute("INSERT OR IGNORE INTO videos(id,channel,opportunity_id,status,run_dir,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?)", (video_id, ch.slug, opp["id"], "producing", "", db.now(), db.now()))
            if what != "ok":
                stage = {"script": "script", "qa": "qa", "tts": "tts"}[what]
                con.execute("INSERT OR REPLACE INTO stages(video_id,stage,status) VALUES(?,?,'failed')", (video_id, stage))
        if what == "script":
            raise ValueError("script rejected after retries: figures spoken without a sourced claim: ['42']")
        if what == "qa":
            raise RuntimeError("QA failed: duration")
        if what == "tts":
            raise RuntimeError("voice worker crashed")
        run = _ready_video(sandbox, video_id + "-x", 900 + len(calls), opp["topic"], time.time(), ch.slug)
        with db.connect() as con:
            con.execute("DELETE FROM videos WHERE id=?", (video_id + "-x",))
            con.execute("DELETE FROM opportunities WHERE id=?", (900 + len(calls),))
            con.execute("UPDATE videos SET status='ready', title='T', run_dir=? WHERE id=?", (str(run), video_id))
            con.execute("UPDATE opportunities SET status='produced' WHERE id=?", (opp["id"],))
        return type("R", (), {"id": video_id, "dir": run})()
    fake_make.plan = {}
    monkeypatch.setattr(pipeline, "make", fake_make)
    return factory, fake_make, calls


def test_factory_makes_every_topic_once_best_first_and_exports(fab, sandbox):
    factory, make, calls = fab
    a, b = _opp("tech-es", "Nvidia sube el precio de sus gráficas", 61), _opp("tech-es", "Apple cambia el chip del iPhone", 80)
    low = _opp("tech-es", "Samsung y una batería", 40)                              # under the channel's minimum score
    assert factory.run(["tech-es"]) == 2                                            # then nothing left -> idle -> (test) stop
    assert [c["topic"] for c in calls] == ["Apple cambia el chip del iPhone", "Nvidia sube el precio de sus gráficas"]
    assert _status(a)["status"] == _status(b)["status"] == "produced" and _status(low)["status"] == "new"
    files = sorted(p.name for p in (sandbox / "listos" / "tech-es").iterdir())
    assert files == ["Apple cambia el chip del iPhone.mp4", "Apple cambia el chip del iPhone.txt",
                     "Nvidia sube el precio de sus gráficas.mp4", "Nvidia sube el precio de sus gráficas.txt"]
    calls.clear()
    assert factory.run(["tech-es"]) == 0 and calls == []                            # a second start repeats nothing
    assert not (sandbox / "data" / "STOP").exists()


def test_factory_retries_a_rejected_script_once_then_drops_the_topic(fab):
    factory, make, calls = fab
    bad, good = _opp("tech-es", "Intel y los chips que nadie quiere", 90), _opp("tech-es", "Xiaomi lanza un móvil barato", 60)
    make.plan = {"Intel y los chips que nadie quiere": ["script"]}
    assert factory.run(["tech-es"]) == 1
    s = _status(bad)
    assert s["status"] == "dropped" and s["attempts"] == 2 and "figures spoken" in s["last_error"]
    assert [c["force_from"] for c in calls if c["topic"].startswith("Intel")] == [None, "script"]   # the retry writes a new script
    assert _status(good)["status"] == "produced"


def test_factory_keeps_the_topic_when_a_tool_breaks(fab):
    factory, make, calls = fab
    o = _opp("tech-es", "Microsoft retira una función de Windows", 90)
    make.plan = {"Microsoft retira una función de Windows": ["tts"]}
    assert factory.run(["tech-es"]) == 0                                            # tool failure -> wait (stop in tests)
    s = _status(o)
    assert s["status"] == "selected" and (s["attempts"] or 0) == 0 and "voice worker crashed" in s["last_error"]
    make.plan = {}
    assert factory.run(["tech-es"]) == 1 and _status(o)["status"] == "produced"     # next start: same topic, now fine


def test_factory_drops_topics_without_facts_stale_or_already_covered(fab, monkeypatch):
    factory, make, calls = fab
    monkeypatch.setattr(news, "enrich", lambda sigs, max_pages=4, **k: (sigs, [{"url": "https://a.example", "ok": False, "reason": "404"}]))
    thin = _opp("tech-es", "Google anuncia algo sobre Android", 90, facts=FACTS[:1])
    old = _opp("tech-es", "Sony sube el precio de la PlayStation", 85, created=time.time() - 10 * 86400)
    _opp("tech-es", "Apple cambia el chip del iPhone", 0, status="produced")
    dup = _opp("tech-es", "Apple cambia el chip del iPhone 18", 80)
    ok = _opp("tech-es", "Qualcomm presenta un procesador nuevo", 60)
    assert factory.run(["tech-es"]) == 1 and [c["topic"] for c in calls] == ["Qualcomm presenta un procesador nuevo"]
    assert _status(thin)["status"] == "dropped" and "too thin" in _status(thin)["last_error"]
    assert _status(old)["status"] == "expired" and _status(dup)["status"] == "duplicate" and _status(ok)["status"] == "produced"


def test_factory_respects_daily_cap_once_and_stop_file(fab, sandbox):
    factory, make, calls = fab
    for i, t in enumerate(["Nvidia y la IA", "Apple y el iPhone", "Samsung y el Galaxy"]):
        _opp("tech-es", t, 90 - i)
    assert factory.run(["tech-es"], once=True) == 1 and len(calls) == 1
    st = sandbox / "settings.toml"
    st.write_text(st.read_text(encoding="utf-8").replace("max_per_day = 0", "max_per_day = 2"), encoding="utf-8")
    assert factory.run(["tech-es"]) == 1 and len(calls) == 2                        # 1 earlier today + 1 = cap
    st.write_text(st.read_text(encoding="utf-8").replace("max_per_day = 2", "max_per_day = 0"), encoding="utf-8")
    factory.request_stop()
    assert factory.run(["tech-es"]) == 1                                            # stale STOP from before the start is ignored
    assert len(calls) == 3


def test_only_one_factory_at_a_time(sandbox):
    from yan import factory
    with factory.single_instance():
        with pytest.raises(RuntimeError, match="ya hay una fábrica"):
            with factory.single_instance():
                pass
    with factory.single_instance():                                                  # released on exit
        pass


def test_select_rechecks_repeats_and_age(sandbox):
    from yan import pipeline
    ch = load_channel("tech-es")
    _opp("tech-es", "Nvidia presenta la RTX 6090", 0, status="produced")
    _opp("tech-es", "Nvidia presenta la nueva RTX 6090", 90)
    fresh = _opp("tech-es", "OpenAI lanza un modelo de voz", 70)
    assert pipeline.select(ch, max_age_days=4)["id"] == fresh
    assert pipeline.select(ch, max_age_days=4) is None


# ------------------------------------------------------------------ the real thing, offline (slow)
@pytest.mark.slow
def test_factory_end_to_end_from_a_feed_to_the_export_folder(tmp_path):
    """Real research (a local feed file), real gates, real render; only the LLM answer and the voice are stand-ins."""
    for d in ("yan", "vendor", "assets", "channels"):
        shutil.copytree(ROOT / d, tmp_path / d, symlinks=True)
    res = json.loads((ROOT / "channels/tech-es/research/2026-11-15_ram.json").read_text(encoding="utf-8"))
    items = ""
    for i, s in enumerate(res["signals"]):
        body = f"<p>Fuente original: {s['title']}. Los fabricantes de memoria viven un ciclo excepcional por la demanda de la IA.</p>"
        body += "".join(f"<p>Según los datos publicados por el sector, la cifra clave es esta: {c}, algo que no se veía desde hace años.</p>"
                        for c in s.get("claims", []))
        items += (f"<item><title>La memoria RAM DRAM se dispara por la IA y los centros de datos, parte {i}</title>"
                  f"<link>{s['url'].replace('&', '&amp;')}</link><pubDate>{NOW}</pubDate>"
                  f"<description><![CDATA[{body}]]></description></item>")
    feed = tmp_path / "feed.xml"
    feed.write_text(f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>t</title>{items}</channel></rss>',
                    encoding="utf-8")
    c = tmp_path / "channels/tech-es/channel.toml"
    t = c.read_text(encoding="utf-8").replace("require_owner_voice = true", "require_owner_voice = false")
    import re
    t = re.sub(r"^collectors = .*$", 'collectors = ["news"]', t, flags=re.M)
    t = re.sub(r"feeds = \[.*?\]", f'feeds = ["{feed.as_uri()}"]', t, flags=re.S)
    c.write_text(t, encoding="utf-8")
    scr = (tmp_path / "channels/tech-es/research/2026-11-15_ram.script.json").as_posix()
    st = (ROOT / "settings.example.toml").read_text(encoding="utf-8").replace('provider = "ollama"', f'provider = "file"\npath = "{scr}"')
    (tmp_path / "settings.toml").write_text(st, encoding="utf-8")
    env = {**os.environ, "YAN_ROOT": str(tmp_path), "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, "-m", "yan", "factory", "-c", "tech-es", "--once"], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, (r.stdout + r.stderr)[-3000:]
    folder = tmp_path / "listos" / "tech-es"
    names = sorted(p.name for p in folder.iterdir())
    assert len(names) == 2 and names[0].endswith(".mp4") and names[1].endswith(".txt"), names
    assert names[0].startswith("La memoria RAM DRAM se dispara por la IA")
    assert (folder / names[0]).stat().st_size > 500_000
    txt = (folder / names[1]).read_text(encoding="utf-8-sig")
    assert "TÍTULO" in txt and "https://www.theregister.com/a/5307846" in txt       # sources travel with the video
    con = sqlite3.connect(tmp_path / "data" / "yan.sqlite3")
    assert con.execute("SELECT status FROM opportunities").fetchall() == [("produced",)]
    r = subprocess.run([sys.executable, "-m", "yan", "factory", "-c", "tech-es", "--once"], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0 and "videos made in this session: 0" in r.stdout       # nothing is produced twice
    assert sorted(p.name for p in folder.iterdir()) == names
    assert "LISTO" in (tmp_path / "data" / "logs").glob("factory-*.log").__next__().read_text(encoding="utf-8")


# ------------------------------------------------------------------ whatever a local model answers must not crash a render
def _variants(base):
    import copy
    out = []
    v = copy.deepcopy(base); [b.pop("visual", None) for b in v["beats"]]; v.pop("hook_emoji", None); out.append(("no visual", v))
    v = copy.deepcopy(base); [b.pop("on_screen", None) for b in v["beats"]]; out.append(("no on_screen", v))
    v = copy.deepcopy(base)
    for b in v["beats"]:
        b["visual"] = {"type": "banana", "big": None, "small": 123, "emoji": "rocket", "items": "a, b", "query": None}
    out.append(("garbage visual", v))
    v = copy.deepcopy(base)
    for b in v["beats"]:
        b["visual"] = "stat"
    out.append(("visual is a string", v))
    v = copy.deepcopy(base)
    for b in v["beats"]:
        b["visual"] = {"type": "list", "big": "", "small": "", "items": []}
    out.append(("empty list", v))
    v = copy.deepcopy(base)
    for b in v["beats"]:
        b["visual"] = {"type": "stat", "big": "mucho", "small": "x" * 200, "emoji": "🚀🚀🚀"}
    out.append(("stat without number", v))
    v = copy.deepcopy(base); v["hashtags"] = "#shorts RAM, tecnologia"; v["tags"] = "ram, ia"; v["hook_emoji"] = "fire"
    out.append(("strings instead of lists", v))
    v = copy.deepcopy(base); v["beats"] = [b["voice"] for b in v["beats"]]; out.append(("beats are strings", v))
    return out


def test_malformed_model_answers_are_coerced_and_still_render(tmp_path):
    import random
    import wave
    from PIL import Image
    from yan.config import ROOT as R
    from yan.content import script as scr
    from yan.production import motion, visuals
    ch, sigs, base = _fixture()
    style = dict(ch.get("style"))
    style["font_bold"] = str(R / style["font_bold"])
    wav = tmp_path / "v.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000); w.writeframes(b"\0\0" * 24000 * 50)
    for name, v in _variants(base):
        s = scr.finalize(v, ch, sigs)
        assert s["hashtags"][0].startswith("#") and isinstance(s["tags"], list), name
        t, lines = 0.0, []
        for n in s["narration"]:
            lines.append({"text": n, "start": t, "end": t + 4, "words": []})
            t += 4.2
        plan = motion.render(s, lines, t, visuals.frame_for("short"), style, wav, None, character_cfg={"enabled": True},
                             channel_dir=ch.dir, seed=1, only_plan=True)
        assert len(plan["scenes"]) == len(s["narration"]), name
        ctx = motion.Ctx(visuals.frame_for("short"), style)                       # and every scene really draws
        for sp in motion.plan(s, lines, t, ctx, 1):
            dur = sp["end"] - sp["start"]
            sc = sp["cls"](ctx, sp["spec"], dur, random.Random(1), sp["i"])
            img = Image.new("RGB", (ctx.W, ctx.H))
            for lt in (0.05, 1.0, dur - 0.05):
                sc.draw(img, lt)
    assert scr._emoji("👨‍💻 dev") == "👨‍💻" and scr._emoji("fire") == "" and scr._emoji("🚀🚀") == "🚀"
    bad = json.loads(json.dumps(base)); bad["thumbnail_text"] = None
    with pytest.raises(ValueError, match="thumbnail_text"):
        scr.finalize(bad, ch, sigs)
    with pytest.raises(ValueError, match="not a JSON object"):
        scr.finalize(["x"], ch, sigs)


def test_feed_with_html_entities_outside_cdata_still_parses():
    raw = (b'<?xml version="1.0"?><rss version="2.0"><channel><item><title>Precio&nbsp;de la RAM: an&aacute;lisis &amp; datos</title>'
           b'<link>https://a.example/x</link><pubDate>Mon, 16 Nov 2026 09:01:21 +0100</pubDate>'
           b'<description>Sube un 20&nbsp;% &mdash; seg&uacute;n el informe.</description></item></channel></rss>')
    it = news.parse_feed(raw)[0]
    assert it["title"] == "Precio de la RAM: análisis & datos" and "según el informe" in it["text"]


def test_factory_survives_an_unexpected_error(fab, monkeypatch):
    factory, make, calls = fab
    from yan import pipeline
    o = _opp("tech-es", "Nvidia y la IA", 90)
    boom = {"n": 0}
    real = pipeline.select

    def flaky(ch, **k):
        boom["n"] += 1
        if boom["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(ch, **k)
    monkeypatch.setattr(pipeline, "select", flaky)
    waits = []
    monkeypatch.setattr(factory, "sleep", lambda s: waits.append(s) if len(waits) < 1 else (_ for _ in ()).throw(factory.Stop()))
    assert factory.run(["tech-es"]) == 1 and _status(o)["status"] == "produced"     # logged, waited, carried on
    assert waits == [120]


# ------------------------------------------------------------------ ElevenLabs (HTTP replaced by a fake; nothing is spent)
def test_elevenlabs_finds_the_voice_by_name_and_returns_exact_word_timings(sandbox, monkeypatch):
    import base64 as b64
    import numpy as np
    from yan.production.tts import elevenlabs as el
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test")
    el.ElevenLabsTTS._voice_cache.clear()
    sent = []
    pcm = (np.concatenate([np.zeros(2400), 0.3 * np.ones(24000), np.zeros(2400)]) * 32767).astype(np.int16).tobytes()

    def fake_call(self, method, path, body=None, timeout=120, tries=4):
        sent.append((method, path, body))
        if path == "/v1/voices":
            return {"voices": [{"voice_id": "premade1", "name": "Alvaro", "category": "premade"},
                               {"voice_id": "OWN", "name": "Álvaro Sereno - Voz cálida y grave", "category": "professional"}]}
        if path == "/v1/user/subscription":
            return {"character_limit": 100000, "character_count": 1000}
        text = body["text"]
        n = len(text)
        return {"audio_base64": b64.b64encode(pcm).decode(),
                "alignment": {"characters": list(text), "character_start_times_seconds": [0.1 + i * 0.03 for i in range(n)],
                              "character_end_times_seconds": [0.13 + i * 0.03 for i in range(n)]}}
    monkeypatch.setattr(el.ElevenLabsTTS, "_call", fake_call)
    eng = el.ElevenLabsTTS({"language": "es", "elevenlabs_voice": "álvaro sereno", "elevenlabs_model": "eleven_v4"})
    assert eng.available()[0] and eng.voice_id() == "OWN"                        # accents/case ignored, own voice preferred
    chunks = eng.synth_batch(["ge-pe-u", "dos"], sandbox / "tts", display=["La GPU manda.", "Hace cinco meses."])
    posts = [b for m, p, b in sent if m == "POST"]
    assert [b["text"] for b in posts] == ["La GPU manda.", "Hace cinco meses."]     # the written text, not our respelling
    assert posts[0]["model_id"] == "eleven_v4" and posts[0]["language_code"] == "es"
    assert posts[1]["previous_text"] == "La GPU manda." and posts[0]["next_text"] == "Hace cinco meses."
    w = chunks[0].meta["words"]
    assert [x["w"] for x in w] == ["La", "GPU", "manda."] and abs(w[0]["start"] - 0.04) < 1e-6   # shifted by the trimmed lead-in
    assert chunks[0].text == "La GPU manda." and abs(chunks[0].duration - 1.08) < 0.01
    from yan import db
    with db.connect() as con:
        assert db.usage_today(con, "elevenlabs_chars") == len("La GPU manda.") + len("Hace cinco meses.")


def test_elevenlabs_refuses_to_start_a_video_beyond_the_budget(sandbox, monkeypatch):
    from yan import db
    from yan.production.tts import elevenlabs as el
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test")
    monkeypatch.setattr(el.ElevenLabsTTS, "_call", lambda self, m, p, b=None, timeout=0, tries=0:
                        {"character_limit": 1000, "character_count": 990} if p == "/v1/user/subscription" else {})
    eng = el.ElevenLabsTTS({"language": "es", "elevenlabs_voice_id": "X", "elevenlabs_max_chars_per_day": 100})
    with db.connect() as con:
        db.add_usage(con, "elevenlabs_chars", 95)
    with pytest.raises(el.ElevenLabsError, match="daily ElevenLabs cap"):
        eng.synth_batch(["123456789"], sandbox / "t")
    eng.cfg["elevenlabs_max_chars_per_day"] = 0
    with pytest.raises(el.ElevenLabsError, match="not enough ElevenLabs credits"):
        eng.synth_batch(["x" * 50], sandbox / "t")
    assert el.ElevenLabsTTS({"elevenlabs_voice": "x"}).available()[0] is False or os.environ.get("ELEVENLABS_API_KEY")


def test_factory_waits_without_dropping_the_topic_when_elevenlabs_budget_runs_out(fab, monkeypatch):
    factory, make, calls = fab
    from yan import pipeline
    o = _opp("tech-es", "Nvidia y la IA", 90)

    def broke(ch, opp, *a, **k):
        from yan import db
        with db.connect() as con:
            con.execute("INSERT OR IGNORE INTO videos(id,channel,opportunity_id,status,run_dir,created_at,updated_at) "
                        "VALUES(?,?,?,?,?,?,?)", (k["video_id"], ch.slug, opp["id"], "producing", "", db.now(), db.now()))
            con.execute("INSERT OR REPLACE INTO stages(video_id,stage,status) VALUES(?,'tts','failed')", (k["video_id"],))
        raise RuntimeError("daily ElevenLabs cap reached: 15000 + 700 > 15000 characters")
    monkeypatch.setattr(pipeline, "make", broke)
    waits = []
    monkeypatch.setattr(factory, "sleep", lambda s: waits.append(s) if len(waits) < 4 else (_ for _ in ()).throw(factory.Stop()))
    factory.run(["tech-es"])
    assert waits[0] == 3600 and _status(o)["status"] == "selected"               # kept, not dropped after 3 tries


def test_finished_video_is_emailed_with_description_and_video(sandbox, monkeypatch):
    from yan import export, notify
    monkeypatch.setenv("YAN_SMTP_USER", "me@example.com")
    monkeypatch.setenv("YAN_SMTP_PASSWORD", "abcd efgh ijkl mnop")
    monkeypatch.delenv("YAN_NOTIFY_TO", raising=False)
    _ready_video(sandbox, "v1", 1, "Nvidia sube precios", time.time())
    out = export.export_pending()[0]
    sent = {}

    class FakeSMTP:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): sent["login"] = (u, p)
        def send_message(self, m): sent["msg"] = m
    to = notify.video_ready("tech-es", out, smtp_factory=FakeSMTP)
    m = sent["msg"]
    assert sent["login"] == ("me@example.com", "abcdefghijklmnop") and m["To"] == "me@example.com"
    assert m["Subject"] == "[YAN · tech-es] Título SEO"
    body = m.get_body(("plain",)).get_content()
    assert "DESCRIPCIÓN" in body and "ETIQUETAS" in body and "Nvidia sube precios.mp4" in body
    assert [a.get_filename() for a in m.iter_attachments()] == ["Nvidia sube precios.mp4"] and "adjuntos" in to
    monkeypatch.delenv("YAN_SMTP_PASSWORD")
    assert notify.video_ready("tech-es", out) is None                           # not configured: silently skipped


def test_factory_keeps_going_when_email_fails(fab, monkeypatch):
    factory, make, calls = fab
    from yan import notify
    monkeypatch.setattr(notify, "video_ready", lambda *a, **k: (_ for _ in ()).throw(OSError("smtp down")))
    _opp("tech-es", "Nvidia y la IA", 90)
    assert factory.run(["tech-es"]) == 1
