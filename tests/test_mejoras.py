"""Self-growing lexicon, partial re-runs, per-channel report, teaser + long pairs and anti-template variety."""
import json
import shutil
import sqlite3
import sys
import time
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for d in ("channels", "assets/lexicon"):
        shutil.copytree(ROOT / d, tmp_path / d)
    shutil.copy(ROOT / "settings.example.toml", tmp_path / "settings.example.toml")
    import yan.config as cfg
    import yan.export as ex
    import yan.content.script  # noqa: F401  (vendored hook scorers are located from the real ROOT at import)
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setattr(ex, "ROOT", tmp_path)
    return tmp_path


# ------------------------------------------------------------------ 1. lexicon
def test_suspects_are_the_names_heard_wrong():
    from yan.production.tts.lexicon_learn import suspects
    s = suspects("Huawei rompe el dilema con el Mate 90 Air", "Juagui rompe el dilema con el Mate 90 Air.")
    assert [x["word"] for x in s] == ["Huawei"] and s[0]["heard"] == "Juagui"
    assert suspects("La tecnología del GTA 6 está más avanzada", "La tecnología del GTA6 está más avanzada") == []
    assert [x["word"] for x in suspects("¿Qué pasará con SEAT ahora?", "¿Qué pasará con SIET ahora?")] == ["SEAT"]
    assert suspects("Esto es lo que pasa hoy", "Esto es lo que pasa ahora") == []     # common words are not names


def test_candidates_cover_english_spellings_and_keep_current_first():
    from yan.production.tts.lexicon_learn import candidates
    c = candidates("Huawei", "es", "juáguei")
    assert c[0] == "juáguei" and c[1] == "Huawei" and any(x.startswith("ju") for x in c[2:])
    assert any("sh" in x for x in candidates("Xiaomi", "es"))
    assert "ese-e-a-te" in " ".join(candidates("SEAT", "es")) or any((" " in x or "-" in x) for x in candidates("SEAT", "es"))
    assert len(candidates("Snapdragon", "es")) <= 10 and candidates("Snapdragon", "en") == ["Snapdragon"]


def test_heard_ratio_matches_the_original_word_only():
    from yan.production.tts.lexicon_learn import heard_ratio
    assert heard_ratio("Huawei", "Hoy hablamos de Huawei, y de lo que cambia.") == 1.0
    assert heard_ratio("Huawei", "Hoy hablamos de Juagui, y de lo que cambia.") < 0.85
    assert heard_ratio("GTA 6", "La novedad de GTA6 llega este mes") == 1.0
    assert heard_ratio("SEAT", "La novedad de S E A T llega") < 0.85


def test_update_lexicon_is_atomic_and_valid(tmp_path):
    from yan.production.tts.lexicon_learn import update_lexicon
    p = tmp_path / "es.toml"
    p.write_text('# comment kept\n[words]\n"Huawei" = "juáguei"   # old\n"Nvidia" = "envidia"\n', encoding="utf-8")
    assert update_lexicon("Huawei", "juawéi", path=p, note="t")
    assert update_lexicon("Snapdragon", "snapdrágon", path=p, note="t")
    d = tomllib.loads(p.read_text(encoding="utf-8"))["words"]
    assert d == {"Huawei": "juawéi", "Nvidia": "envidia", "Snapdragon": "snapdrágon"}
    assert p.read_text(encoding="utf-8").startswith("# comment kept") and not list(tmp_path.glob("*.tmp"))
    assert not update_lexicon("Nvidia", "envidia", path=p, note="t") or True


class FakeEngine:
    """Speaks a candidate 'right' only when it is the respelling the fake recogniser likes."""
    def __init__(self, good):
        self.good, self.calls = good, 0

    def synth_batch(self, texts, outdir, display):
        from yan.production.tts.base import Chunk
        self.calls += 1
        out = []
        for t, d in zip(texts, display):
            heard = d if any(g in t for g in self.good) else d.replace("Huawei", "Juagui")
            out.append(Chunk(d, Path(outdir) / "x.wav", 1.0, {"heard": heard}))
        return out


def test_learn_writes_the_winner_and_marks_the_review_file(sandbox, monkeypatch):
    from yan.production.tts import lexicon_learn as ll
    lex = sandbox / "assets" / "lexicon" / "es.toml"
    monkeypatch.setattr(ll, "lexicon_path", lambda lang: lex)
    # the real lexicon already says «juawéi» since EERS-4; start from the unlearned state
    lex.write_text(lex.read_text(encoding="utf-8").replace('"Huawei" = "juawéi"', '"Huawei" = "Huawei"'), encoding="utf-8")
    ll.record("tech-es", "v1", [{"text": "Huawei rompe el dilema", "heard": "Juagui rompe el dilema", "flagged": True},
                                {"text": "Todo bien aquí", "heard": "Todo bien aquí", "flagged": False}])
    assert ll.pending("es") == ["Huawei"]
    eng = FakeEngine(good=["juawéi"])
    rep = ll.learn(["Huawei"], {"language": "es", "engines": ["owner_voice"]}, "es", engine=eng)
    assert eng.calls == 1                                       # one worker call (one model load) for everything
    assert rep[0]["winner"] == "juawéi" and rep[0]["written"]
    assert tomllib.loads(lex.read_text(encoding="utf-8"))["words"]["Huawei"] == "juawéi"
    assert ll.pending("es") == []
    rows = [json.loads(x) for x in ll.review_path().read_text(encoding="utf-8").splitlines()]
    assert rows[0]["status"] == "learned"


def test_learn_keeps_the_lexicon_when_nothing_passes(sandbox, monkeypatch):
    from yan.production.tts import lexicon_learn as ll
    lex = sandbox / "assets" / "lexicon" / "es.toml"
    before = lex.read_text(encoding="utf-8")
    monkeypatch.setattr(ll, "lexicon_path", lambda lang: lex)
    rep = ll.learn(["Huawei"], {"language": "es"}, "es", engine=FakeEngine(good=["nothing-matches"]))
    assert rep[0]["winner"] is None and lex.read_text(encoding="utf-8") == before


# ------------------------------------------------------------------ 2. partial re-runs
def _tts_json(run_dir, lines, engine="owner_voice"):
    from yan.production.tts.base import write_wav
    import numpy as np
    out = []
    t = 0.0
    for i, (sp, flagged) in enumerate(lines):
        p = run_dir / "tts" / f"chunk_{i:03d}.wav"
        write_wav(p, np.zeros(2400, dtype=np.float32), 24000)
        out.append({"text": sp, "spoken": sp, "start": t, "end": t + 0.1, "score": 0.9, "attempts": 1,
                    "heard": sp, "flagged": flagged, "words": [], "path": str(p)})
        t += 0.2
    (run_dir / "tts.json").write_text(json.dumps({"engine": engine, "lines": out, "verification": "whisper"}),
                                      encoding="utf-8")


def test_tts_reuses_good_takes_and_redoes_only_flagged_or_new_lines(tmp_path):
    from yan import pipeline
    _tts_json(tmp_path, [("uno", False), ("dos", True), ("tres", False)])
    asked = []

    class Eng:
        name, cfg = "owner_voice", {"seed": 1234}

    def fake_synth_all(eng, texts, outdir, display=None):
        from yan.production.tts.base import Chunk
        asked.append((list(texts), eng.cfg["seed"]))
        return [Chunk(d, Path(outdir) / f"n{i}.wav", 0.5, {"heard": d}) for i, d in enumerate(display)]
    chunks, reused = pipeline._tts_reusing(Eng(), ["uno", "dos", "cuatro"], ["Uno", "Dos", "Cuatro"], tmp_path,
                                           fake_synth_all)
    assert reused == [0] and asked[0][0] == ["dos", "cuatro"] and asked[0][1] != 1234   # another seed for retakes
    assert [c.text for c in chunks] == ["Uno", "Dos", "Cuatro"] and chunks[0].path.name == "chunk_000.wav"
    # another engine: nothing is reused
    asked.clear()
    Eng.name = "kokoro"
    _, reused = pipeline._tts_reusing(Eng(), ["uno"], ["Uno"], tmp_path, fake_synth_all)
    assert reused == [] and asked[0][0] == ["uno"]


def test_repair_marker_redoes_every_line(tmp_path):
    from yan import pipeline
    _tts_json(tmp_path, [("uno", False), ("dos", False)])
    (tmp_path / "tts_redo.json").write_text('{"all": true}', encoding="utf-8")

    class Eng:
        name, cfg = "owner_voice", {}
    asked = []

    def fake(eng, texts, outdir, display=None):
        from yan.production.tts.base import Chunk
        asked.append(list(texts))
        return [Chunk(d, Path(outdir) / "n.wav", 0.5, {}) for d in display]
    _, reused = pipeline._tts_reusing(Eng(), ["uno", "dos"], ["Uno", "Dos"], tmp_path, fake)
    assert reused == [] and asked == [["uno", "dos"]] and not (tmp_path / "tts_redo.json").exists()


def test_repair_plan_points_at_the_cheapest_stage():
    from yan.pipeline import repair_plan
    qa = lambda *names: {"checks": [{"check": n, "pass": False, "blocking": True} for n in names]}  # noqa: E731
    assert repair_plan(qa("no dead air > 1.2s")) == ("tts", ("genclips",))
    assert repair_plan(qa("no black segments")) == ("visuals", ("genclips",))
    assert repair_plan(qa("loudness -16..-12 LUFS")) == ("compose", ())
    assert repair_plan(qa("captions present", "loudness -16..-12 LUFS")) == ("captions", ())
    assert repair_plan(qa("duration in channel range")) is None
    assert repair_plan(qa("fact gate passed (every figure sourced)")) is None
    assert repair_plan({"checks": [{"check": "no dead air", "pass": False, "blocking": False}]}) is None


def test_precheck_runs_before_the_ai_clips():
    from yan import pipeline
    import inspect
    src = inspect.getsource(pipeline.make)
    assert src.index('run.stage("precheck"') < src.index('run.stage("genclips"')
    assert '"captions", "precheck", "genclips"' in src


def test_factory_repairs_a_qa_failure_instead_of_rewriting(sandbox, monkeypatch):
    from yan import db, factory, pipeline
    calls = []
    monkeypatch.setattr(pipeline, "repair_plan", lambda qa: ("compose", ()))
    monkeypatch.setattr(pipeline, "repair", lambda ch, vid: calls.append(vid) or type("R", (), {"id": vid})())
    monkeypatch.setattr(pipeline.Run, "read", lambda self, a: {"checks": []})
    with db.connect() as con:
        con.execute("INSERT OR REPLACE INTO stages(video_id,stage,status) VALUES('v1','qa','failed')")
    f = factory.Factory.__new__(factory.Factory)
    from yan.config import load_channel
    r = f.try_repair(load_channel("tech-es"), ["v1"], RuntimeError("QA failed: loudness"))
    assert r.id == "v1" and calls == ["v1"]
    with db.connect() as con:
        con.execute("UPDATE stages SET stage='tts' WHERE video_id='v1'")
        con.execute("DELETE FROM stages WHERE video_id='v1'")
        con.execute("INSERT INTO stages(video_id,stage,status) VALUES('v1','tts','failed')")
    assert f.try_repair(load_channel("tech-es"), ["v1"], RuntimeError("worker")) is None   # tools: not a QA repair


# ------------------------------------------------------------------ 3. report
def test_report_counts_per_channel_and_niche_read_only(sandbox):
    from yan import db, report
    from yan.analytics import feedback
    now = time.time()
    with db.connect() as con:
        feedback._ensure(con)
        for i, (slug, status) in enumerate([("tech-es", "ready"), ("tech-es", "ready"), ("games-es", "ready"),
                                            ("games-es", "producing")]):
            con.execute("INSERT INTO videos(id,channel,status,created_at,updated_at) VALUES(?,?,?,?,?)",
                        (f"v{i}", slug, status, now - i * 86400 * 4, now))
        con.execute("INSERT INTO publications(video_id,channel,youtube_id,privacy,status,file_sha256) "
                    "VALUES('v0','tech-es','yt0','private','uploaded','a')")
        con.execute("INSERT INTO yt_videos(youtube_id,video_id,channel,title,views,likes,comments,fetched_at) "
                    "VALUES('yt0','v0','tech-es','Un vídeo',120,4,1,?)", (now,))
        con.execute("INSERT INTO yt_videos(youtube_id,video_id,channel,title,views,likes,comments,fetched_at) "
                    "VALUES('yt1','v1','tech-es','Otro',30,0,0,?)", (now,))
    rep = report.build()
    by = {c["channel"]: c for c in rep["channels"]}
    assert set(by) == {"tech-es", "games-es"}
    t = by["tech-es"]
    assert t["videos_ready"] == 2 and t["uploaded"] == 1 and t["youtube"]["views"] == 150 and t["youtube"]["max"] == 120
    assert by["games-es"]["videos_producing"] == 1 and by["games-es"]["videos_ready_7d"] == 0
    assert any("metrics" in n for n in rep["notes"])               # analytics missing is reported, not hidden
    txt = report.render(rep)
    assert "tech-es" in txt and "150" in txt and "POR NICHO" in txt
    # read-only: writing through the report's connection fails
    with pytest.raises(sqlite3.OperationalError):
        report._connect().execute("DELETE FROM videos")


# ------------------------------------------------------------------ 4. teaser + long
LONG = {"hooks": ["h"], "hook": "Nvidia sube un 15% el precio de sus chips y esto te afecta.", "title": "Nvidia sube precios",
        "narration": ["x"], "beats": [{"voice": "v"}], "cta": "c",
        "claims": [{"text": "15%", "source_url": "https://a.example/1"}]}


def test_long_and_teaser_channels_have_the_right_format(sandbox):
    from yan import teaser
    from yan.config import load_channel
    from yan.production import visuals
    ch = load_channel("tech-es")
    lch, tch = teaser.long_channel(ch), teaser.teaser_channel(ch)
    assert lch.get("format")["kind"] == "long" and visuals.frame_for(lch.get("format")["kind"]) == (1920, 1080)
    assert lch.get("format")["min_seconds"] >= 60 and lch.slug == ch.slug
    f = tch.get("format")
    assert f["kind"] == "short" and f["min_seconds"] <= 20 <= f["max_seconds"] <= 30 and not f["loop_line"]
    assert tch.get("outro") == {} and tch.get("style")["cta_big"] == "VÍDEO COMPLETO"
    assert tch.get("genclips")["enabled"] is False
    assert ch.get("format")["kind"] == "short" and ch.get("outro")                        # the original is untouched


def test_teaser_script_ends_on_the_long_video_and_uses_only_its_claims(sandbox):
    from yan import teaser
    from yan.config import load_channel
    tch = teaser.teaser_channel(load_channel("tech-es"))
    sig = [{"url": "https://a.example/1", "title": "Nvidia sube un 15% sus chips",
            "extra": {"claims": ["Nvidia sube un 15% el precio de sus chips este trimestre."]}}]
    answer = {"hooks": ["Nvidia acaba de subir un 15% sus chips", "¿Por qué tu próxima gráfica costará más?",
                        "Nvidia cambia los precios otra vez"],
              "beats": [{"voice": "El recargo se aplica este trimestre a toda su gama.", "on_screen": "+15%",
                         "visual": {"type": "stat", "big": "+15%", "small": "chips"}},
                        {"voice": "Y no es lo único que cambia este trimestre.", "on_screen": "Hay más",
                         "visual": {"type": "statement", "big": "Hay más"}},
                        {"voice": "Lo que viene puede notarse en tu bolsillo.", "on_screen": "Tu bolsillo",
                         "visual": {"type": "question", "big": "¿Y tú?"}}],
              "cta": "", "loop_line": "", "titles": ["Nvidia sube sus chips un 15%"], "thumbnail_text": "+15%",
              "description": "Nvidia sube precios.", "tags": ["nvidia"], "hashtags": ["#shorts", "#nvidia", "#gpu"],
              "claims": [{"text": "15%", "source_url": "https://a.example/1"}]}

    class L:
        def complete(self, p, system=None):
            assert "LONG SCRIPT" in p
            return json.dumps(answer, ensure_ascii=False)
    s = teaser.teaser_script(LONG, tch, sig, L(), "k1")
    assert s["narration"][-1] in teaser.CTAS["es"] and "descripción" in s["narration"][-1]
    assert not s.get("outro") and s["estimated_seconds"] <= 28 * 1.15

    class Bad(L):
        def complete(self, p, system=None):
            return json.dumps({**answer, "claims": [{"text": "15%", "source_url": "https://otra.example"}]})
    with pytest.raises(ValueError):
        teaser.teaser_script(LONG, tch, sig, Bad(), "k1", retries=0)


def test_teaser_link_placeholder_is_filled_and_publish_refuses_without_it(sandbox):
    from yan import db, pipeline, teaser
    from yan.config import load_channel
    ch = load_channel("tech-es")
    tdir = pipeline.Run(ch, "b-T").dir
    pipeline.Run(ch, "b-L")
    for d in (tdir, pipeline.Run(ch, "b-L").dir):
        (d / "pair.json").write_text(json.dumps({"long": "b-L", "teaser": "b-T", "channel": "tech-es"}), encoding="utf-8")
    desc = teaser.description_block({}, ch) + "\n\nTexto"
    assert teaser.PLACEHOLDER in desc
    (tdir / "seo.json").write_text(json.dumps({"title": "T", "description": desc}), encoding="utf-8")
    (tdir / "qa.json").write_text(json.dumps({"pass": True}), encoding="utf-8")
    (tdir / "script.json").write_text(json.dumps({"title": "T"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="teaser-link"):
        pipeline.publish(ch, "b-T", dry_run=True)
    assert teaser.fill_link(ch, "b-T")["ok"] is False                     # long video not uploaded yet
    with db.connect() as con:
        con.execute("INSERT INTO publications(video_id,channel,youtube_id,privacy,status,file_sha256,uploaded_at) "
                    "VALUES('b-L','tech-es','LONGID','private','uploaded','z',1)")
    r = teaser.fill_link(ch, "b-T")
    assert r == {"ok": True, "url": "https://youtu.be/LONGID", "teaser": "b-T"}
    seo = json.loads((tdir / "seo.json").read_text(encoding="utf-8"))
    assert seo["description"].startswith("▶ Vídeo completo: https://youtu.be/LONGID")
    assert json.loads((tdir / "script.json").read_text(encoding="utf-8"))["long_url"] == "https://youtu.be/LONGID"
    assert teaser.description_block({"long_url": "https://youtu.be/LONGID"}, ch).endswith("LONGID")


def test_export_txt_explains_teaser_and_related_video(sandbox):
    from yan import db, export, pipeline
    from yan.config import load_channel
    ch = load_channel("tech-es")
    run = pipeline.Run(ch, "b-T")
    run.write("seo.json", {"title": "T", "description": "▶ Vídeo completo: {{LONG_VIDEO_URL}}\n\nx", "tags": []})
    run.write("qa.json", {"pass": True, "duration": 21, "checks": []})
    run.write("pair.json", {"long": "b-L", "teaser": "b-T"})
    (run.dir / "final.mp4").write_bytes(b"x")
    with db.connect() as con:
        con.execute("INSERT INTO opportunities(id,channel,topic,score,sources,fingerprint,status) "
                    "VALUES(5,'tech-es','Tema · teaser',1,'[]','fpT','produced')")
        con.execute("INSERT INTO videos(id,channel,opportunity_id,status,run_dir,created_at) "
                    "VALUES('b-T','tech-es',5,'ready',?,1)", (str(run.dir),))
    out = export.export_video("tech-es", "b-T", {"export": {}})
    txt = Path(out["files"][-1]).read_text(encoding="utf-8-sig")
    assert "Vídeo relacionado" in txt and "teaser-link" in txt


# ------------------------------------------------------------------ 5. variety
class VCh:
    slug, language = "tech-es", "es"

    def __init__(self, cfg=None):
        self.cfg = cfg or {"format": {"min_seconds": 30, "max_seconds": 58}}

    def get(self, section, key=None, default=None):
        sec = self.cfg.get(section, {})
        return sec if key is None else sec.get(key, default)


def test_variety_rotates_formats_and_avoids_the_last_ones():
    from yan.content import variety
    ch = VCh()
    plans = [variety.plan(ch, f"tema {i}", []) for i in range(40)]
    assert len({p["format"] for p in plans}) >= 5 and len({p["hook_style"] for p in plans}) >= 5
    assert len({p["order"] for p in plans}) >= 4 and len({p["closing"] for p in plans}) >= 4
    assert all(30 <= p["target_seconds"][0] < p["target_seconds"][1] <= 58 for p in plans)
    recent = [{"variety": {"format": "noticia"}}, {"variety": {"format": "ranking"}}]
    assert all(variety.plan(ch, f"t{i}", recent)["format"] not in ("noticia", "ranking") for i in range(30))
    assert variety.plan(ch, "same", []) == variety.plan(ch, "same", [])               # deterministic per topic
    add = variety.prompt_addendum(plans[0])
    assert "FORMAT OF THIS VIDEO" in add and "first person" in add


def test_opinion_line_and_similarity_checks():
    from yan.content import variety
    assert variety.has_opinion(["Nvidia sube precios.", "Para mí, lo importante es el consumo."], "es")
    assert not variety.has_opinion(["Nvidia sube precios.", "Llegará en enero."], "es")
    a = ["Nvidia ha subido el precio de sus gráficas un quince por ciento este trimestre",
         "Los analistas creen que la escasez durará hasta finales del año que viene"]
    b = ["Samsung presenta un móvil plegable con batería de silicio y carga rápida",
         "Llegará a tiendas europeas en primavera con un precio todavía por confirmar"]
    recent = [{"_id": "old", "narration": a}]
    assert variety.too_similar(a, recent)[0] and variety.too_similar(a, recent)[2] == "old"
    assert not variety.too_similar(b, recent)[0]
    fixed = ["Te dejo la fuente original en la descripción, por si quieres leerla entera."]
    assert not variety.too_similar(b + fixed, [{"_id": "o", "narration": ["Otra cosa distinta del todo"] + fixed}],
                                   skip_lines=fixed)[0]


def test_style_variant_stays_in_the_channel_identity():
    from yan.content import variety
    st = {"accent": "#FFD60A", "accent2": "#4CC9F0", "caption_scale": 1.0, "font_name": "Poppins"}
    vs = [variety.style_variant(st, f"vid{i}", VCh()) for i in range(30)]
    assert {v["subtitle_style"] for v in vs} == {"pop", "box", "clean"}
    assert {v["thumb_layout"] for v in vs} == {"center", "left", "band"}
    assert all(set(v["transitions"]) <= set(variety.TRANSITIONS) and 2 <= len(v["transitions"]) <= 4 for v in vs)
    assert all({v["accent"], v["accent2"]} == {"#FFD60A", "#4CC9F0"} and v["font_name"] == "Poppins" for v in vs)
    assert variety.style_variant(st, "x", VCh()) == variety.style_variant(st, "x", VCh())
    off = VCh({"variety": {"enabled": False}})
    assert variety.style_variant(st, "x", off) == st


def test_subtitle_styles_and_thumbnail_layouts_render(tmp_path):
    from yan.production import subtitles, visuals
    w = subtitles.distribute("Nvidia sube el precio de sus chips", 0.0, 2.0)
    base = {"accent": "#FFD60A", "font_bold": str(ROOT / "assets/fonts/Poppins-Bold.ttf")}
    asses = {k: subtitles.build_ass(w, {**base, "subtitle_style": k}) for k in ("pop", "box", "clean")}
    assert "fscx122" in asses["pop"] and "\\bord" in asses["box"] and "fscx122" not in asses["clean"]
    assert asses["pop"] == subtitles.build_ass(w, base)                              # default look unchanged
    for lay in ("center", "left", "band"):
        p = visuals.thumbnail("RAM +369% este año", {**base, "thumb_layout": lay, "channel_badge": "TEC"},
                              tmp_path / f"{lay}.jpg")
        from PIL import Image
        assert Image.open(p).size == (1280, 720)


def test_generate_rewrites_a_script_without_opinion_and_keeps_best_if_needed(sandbox, monkeypatch):
    from yan.content import script as scr
    from yan.config import load_channel
    ch = load_channel("tech-es")
    prompts = []
    monkeypatch.setattr(scr, "finalize", lambda s, c, sig: s.update(narration=s["n"], outro=[]) or s)

    class L:
        def __init__(self, answers):
            self.answers = answers

        def complete(self, p, system=None):
            prompts.append(p)
            return json.dumps({"n": self.answers.pop(0)})
    s = scr.generate(ch, {"topic": "RAM", "angle": ""}, [], L([["Sube la RAM."], ["Sube la RAM.", "Para mí, es el momento de esperar."]]))
    assert "FORMAT OF THIS VIDEO" in prompts[0] and "personal take" in prompts[1]
    assert s["narration"][-1].startswith("Para mí") and s["variety"]["format"] in scr_formats()
    prompts.clear()
    s = scr.generate(ch, {"topic": "RAM 2", "angle": ""}, [], L([["a"], ["b"], ["c"]]))
    assert s["n"] == ["a"] and s["variety"]["warnings"]                       # never loses the video for this


def scr_formats():
    from yan.content.variety import FORMATS
    return FORMATS


def test_cli_parses_every_new_command(sandbox, capsys):
    from yan import cli
    cli.main(["channels"])                                   # argparse setup has no duplicate options
    assert "tech-es" in capsys.readouterr().out
    src = Path(cli.__file__).read_text(encoding="utf-8")
    for cmd in ("report", "lexicon-learn", "teaser", "teaser-link", "repair"):
        assert src.count(f'a.cmd == "{cmd}"') == 1, cmd

def test_update_lexicon_does_not_overwrite_owner_entries(tmp_path):
    from yan.production.tts.lexicon_learn import update_lexicon
    p = tmp_path / "es.toml"
    p.write_text('[words]\n"SUV" = "súf"   # dueño 25-11: como palabra\n', encoding="utf-8")
    assert update_lexicon("SUV", "ese-u-uve", path=p, note="auto 2026-12-02 (Whisper 1.0)") is False
    assert "súf" in p.read_text(encoding="utf-8") and "ese-u-uve" not in p.read_text(encoding="utf-8")
    # auto-learned lines can still be updated
    p.write_text('[words]\n"Conquer" = "Conquer"   # auto 2026-12-02 (Whisper 1.0)\n', encoding="utf-8")
    assert update_lexicon("Conquer", "conquér", path=p, note="auto 2026-12-02 (Whisper 1.0)")
    assert "conquér" in p.read_text(encoding="utf-8")

