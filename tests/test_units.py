import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from yan.config import load_channel
from yan.content import script as scr
from yan.content.hooks import lint_title, score_hook
from yan.content.llm import LLM, extract_json
from yan.production import subtitles
from yan.research.base import Signal, fingerprint, jaccard
from yan.research.collectors import Competitors, GoogleTrends
from yan.research.scoring import score

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"
CH = load_channel("tech-es")
RESEARCH = ROOT / "channels/tech-es/research/2026-11-15_ram.json"
SCRIPT = ROOT / "channels/tech-es/research/2026-11-15_ram.script.json"


def _signals():
    d = json.loads(RESEARCH.read_text(encoding="utf-8"))
    return [{"title": s["title"], "url": s["url"], "published_at": s.get("published_at", ""),
             "metrics": {}, "extra": {"claims": s.get("claims", [])}} for s in d["signals"]]


# ---------------------------------------------------------------- research
def test_scoring_labels_hypotheses_and_penalises_repeats():
    sigs = [Signal("manual", "RAM cara", "x", "https://a.com/1", "2026-11-10")]
    r = score("Por qué la RAM está cara", sigs, CH.cfg, past_topics=[])
    assert 0 <= r["score"] <= 100
    assert r["factors"]["outlier"]["evidence"] == "hypothesis"
    assert r["hypothesis_share"] > 0
    rep = score("Por qué la RAM está cara", sigs, CH.cfg, past_topics=["por qué la ram está tan cara"])
    assert rep["repeat_penalty"] == 100 and rep["score"] == 0


def test_fingerprint_ignores_accents_order_and_stopwords():
    assert fingerprint("Por qué la RAM está cara") == fingerprint("cara está RAM, por que")
    assert jaccard("precio de la RAM", "precio RAM") == 1.0


def test_google_trends_parser():
    sigs = GoogleTrends(CH, {}).parse((FIX / "trends_es.xml").read_bytes())
    assert [s.title for s in sigs] == ["precio ram", "eclipse"]
    assert sigs[0].metrics["approx_traffic"] == 2000 and sigs[1].metrics["approx_traffic"] == 50000
    assert sigs[0].url == "https://example.com/ram" and sigs[0].evidence == "estimate"


def test_competitor_outliers_use_own_channel_median():
    rows = [{"channel": "a", "title": f"v{i}", "views": v, "url": "", "duration": 30}
            for i, v in enumerate([1000, 1200, 900, 1100, 9000])]
    rows += [{"channel": "small", "title": "x", "views": 10**6, "url": "", "duration": 30}]  # <4 videos: ignored
    out = Competitors.outliers(rows, 2.0)
    assert len(out) == 1 and out[0]["title"] == "v4" and out[0]["multiple"] == 8.18


# ---------------------------------------------------------------- content
def test_spanish_hook_lexicon_detects_address():
    h = "Nadie te cuenta por qué tu factura de luz subió un 30% este mes"
    es = score_hook(h, "es")
    en = score_hook(h, "en")  # upstream English-only lexicon
    assert es["properties"]["ADDRESS"] > en["properties"]["ADDRESS"]


def test_title_linter_spanish():
    r = lint_title("Por qué la RAM está tan cara en 2026", "¿QUIÉN PAGA?", "es")
    assert r["score"] >= 90 and not r["issues"]


def test_fact_gate_accepts_sourced_script():
    s = json.loads(SCRIPT.read_text(encoding="utf-8"))
    out = scr.finalize(s, CH, _signals())
    assert out["hook"] and out["title"] and out["narration"][0] == out["hook"]


def test_fact_gate_rejects_unsourced_figure():
    s = json.loads(SCRIPT.read_text(encoding="utf-8"))
    s["beats"][0]["voice"] = "Los precios subieron un 812% en un mes."
    with pytest.raises(ValueError, match="in no source of the EVIDENCE"):
        scr.finalize(s, CH, _signals())


def test_fact_gate_drops_invented_urls_and_reties_figures_to_their_real_source():
    s = json.loads(SCRIPT.read_text(encoding="utf-8"))
    s["claims"] = [{"text": "ingresos DRAM +369%", "source_url": "https://invented.example"}]   # writer cited a made-up URL
    out = scr.finalize(s, CH, _signals())
    urls = {x["url"] for x in _signals()}
    assert out["claims"] and all(c["source_url"] in urls for c in out["claims"])               # nothing invented survives
    assert any(c.get("auto") and "369" in c["text"] for c in out["claims"])                    # 369 tied to the source that states it
    s2 = json.loads(SCRIPT.read_text(encoding="utf-8"))
    s2["claims"] = []
    s2["beats"][0]["voice"] = "Subieron un 812% y nadie lo ha publicado."
    with pytest.raises(ValueError, match="812"):
        scr.finalize(s2, CH, _signals())


def test_script_too_short_is_rejected_before_rendering():
    s = json.loads(SCRIPT.read_text(encoding="utf-8"))
    s["beats"] = [dict(b, voice="Sube.") for b in s["beats"][:3]]
    s["hooks"] = ["¿Por qué sube la RAM?"] * 3
    s["cta"], s["loop_line"] = "Cuéntamelo.", ""
    with pytest.raises(ValueError, match="too short"):
        scr.finalize(s, CH, _signals())


def test_extract_json_tolerates_fences_and_braces_in_strings():
    assert extract_json('Sure!\n```json\n{"a": "x}y", "b": {"c": 1}}\n```') == {"a": "x}y", "b": {"c": 1}}


def test_ollama_provider_against_fake_server():
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            out = json.dumps({"message": {"role": "assistant", "content": '{"ok": true}'}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    llm = LLM({"provider": "ollama", "base_url": f"http://127.0.0.1:{srv.server_port}", "model": "m"})
    assert extract_json(llm.complete("hi", "sys")) == {"ok": True}
    assert seen["body"]["format"] == "json" and seen["body"]["messages"][0]["role"] == "system"


# ---------------------------------------------------------------- production
def test_word_distribution_covers_interval():
    w = subtitles.distribute("Hola, esto es una prueba.", 1.0, 3.0)
    assert w[0].start == 1.0 and abs(w[-1].end - 3.0) < 1e-9
    assert all(a.end == b.start for a, b in zip(w, w[1:]))
    ass = subtitles.build_ass(w, {"accent": "#FFD60A"})
    assert ass.count("\nDialogue:") == len(w)


def test_safe_text_replaces_missing_glyph():
    from yan.production.visuals import safe_text
    assert safe_text("4:1 → 2:1", str(ROOT / "assets/fonts/Poppins-Bold.ttf")) == "4:1 » 2:1"


# ---------------------------------------------------------------- publishing guards
def test_publish_gates():
    from yan.publish.youtube import build_body, check_gates
    with pytest.raises(PermissionError):
        check_gates({"publish": {"enabled": False}}, CH, "private")
    with pytest.raises(ValueError):
        build_body(CH, {"title": "t", "description": "d", "tags": []}, "public", "2026-12-01T10:00:00Z")
    b = build_body(CH, {"title": "t" * 150, "description": "d", "tags": []}, "private", None)
    assert len(b["snippet"]["title"]) == 100 and b["status"]["containsSyntheticMedia"] is True


def test_extract_json_handles_escaped_quotes():
    raw = 'x {"title": "\\"Apenas te sientas\\": la guerra", "n": 1} y'
    assert extract_json(raw) == {"title": '"Apenas te sientas": la guerra', "n": 1}
    assert extract_json('{"a": "c:\\\\", "b": 2}') == {"a": "c:\\", "b": 2}


def test_mux_limiter_does_not_auto_raise_level():
    from yan.production import compose
    args = compose.mux_args(Path("v.wav"), Path("m.wav"), Path("s.wav"), Path("c.ass"),
                            {"font_bold": "f/Poppins-Bold.ttf"}, 30.0)
    assert "alimiter=limit=0.78:level=0" in args[args.index("-filter_complex") + 1]


def test_description_drops_dangling_source_label():
    from yan.pipeline import strip_model_links
    d = "Nueve juegos llegan a Game Pass. Mira la lista. Fuente: https://example.com/x"
    assert strip_model_links(d) == "Nueve juegos llegan a Game Pass. Mira la lista."
    assert strip_model_links("Texto.\nFuentes:\nhttps://a.com\nhttps://b.com") == "Texto."
    assert strip_model_links("La fuente: un informe de Sony.") == "La fuente: un informe de Sony."


def test_dated_calendar_emoji_drawn_without_date():
    from yan.production.motion import Ctx
    ctx = object.__new__(Ctx)
    ctx._emoji = {}
    a, b = ctx.emoji("\U0001F4C5", 64), ctx.emoji("\U0001F5D3\ufe0f", 64)
    assert a is not None and a.tobytes() == b.tobytes()


def test_exclude_keywords_send_topic_off_niche():
    from yan.research.scoring import niche_fit
    cfg = {"research": {"keywords": ["pc", "apple"], "exclude_keywords": ["gta 6", "xbox"]}}
    assert niche_fit("Apple sube el precio del Mac", [], cfg)["ok"]
    r = niche_fit("GTA 6 llega a PC en 2027", [], cfg)
    assert not r["ok"] and r["excluded"] == ["gta 6"]
    assert niche_fit("Xbox Cloud en el PC", [], {"research": {"keywords": ["pc"]}})["ok"]


def test_winenv_fills_missing_user_vars(monkeypatch):
    import os
    from yan import winenv
    if os.name != "nt":
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
        names = []
        i = 0
        while True:
            try:
                names.append(winreg.EnumValue(k, i)[0])
            except OSError:
                break
            i += 1
    name = next((n for n in names if n.upper() not in ("PATH", "TEMP", "TMP")), None)
    if not name:
        return
    monkeypatch.delenv(name, raising=False)
    winenv.user_env_from_registry()
    assert os.environ.get(name)


def test_loop_line_can_be_turned_off():
    from yan.content import script as scr

    class Ch:
        def __init__(self, on): self.fmt = {"kind": "short", "loop_line": on}
        def get(self, *k):
            return self.fmt if k == ("format",) else {}
    assert scr.loop_enabled(Ch(True)) and not scr.loop_enabled(Ch(False))
    assert scr.loop_enabled(type("C", (), {"get": lambda self, *k: {}})())   # default: on


def test_outro_lines_get_their_own_cards_and_a_pinned_comment():
    from yan.content.script import pick_outro
    from yan.production.motion import build_specs

    class Ch:
        def __init__(self, cfg): self.cfg = cfg
        def get(self, *k):
            return self.cfg.get(k[0]) if len(k) == 1 else self.cfg.get(k[0], {}).get(k[1], k[2] if len(k) > 2 else None)
    ch = Ch({"outro": {"always": [{"say": "La fuente está en los comentarios.", "big": "FUENTE"}],
                       "extras": ["Suscríbete."], "extra_chance": 1.0}})
    out = pick_outro(ch, "un gancho")
    assert [o["say"] for o in out] == ["La fuente está en los comentarios.", "Suscríbete."]
    assert pick_outro(ch, "un gancho") == out                       # same video, same outro
    assert pick_outro(Ch({}), "x") == []
    script = {"thumbnail_text": "X", "beats": [{"voice": "a", "visual": {"type": "statement", "big": "A"}}],
              "cta": "¿Y tú?", "outro": out, "narration": ["h", "a", "¿Y tú?"] + [o["say"] for o in out]}
    specs = build_specs(script, {"cta_big": "¿Y TÚ?"})
    assert len(specs) == len(script["narration"])
    assert [s.get("_outro", False) for s in specs] == [False, False, False, True, True]
    assert specs[3]["big"] == "FUENTE" and specs[4]["big"] == "INFO" and not any(s.get("_loop") for s in specs)


def test_article_download_has_a_total_time_limit(monkeypatch):
    import io
    import time as _t
    import pytest
    from yan.research import news

    class Slow(io.RawIOBase):
        def read(self, n=-1):
            _t.sleep(0.4)
            return b"x" * 10
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(news.urllib.request, "urlopen", lambda req, timeout: Slow())
    t0 = _t.monotonic()
    with pytest.raises(TimeoutError):
        news._get("http://example.invalid/", timeout=1)
    assert _t.monotonic() - t0 < 4


def test_article_text_ignores_related_story_articles():
    from yan.research.news import html_to_text
    main = "<p>" + "El hilo dental experimental recoge fluido gingival con marcadores de salud. " * 8 + "</p>"
    related = "<article><p>Un equipo de la Universidad de Copenhague analizó el tracto digestivo de 61 adultos.</p></article>"
    text = html_to_text(f"<html><body><article>{main}</article>{related}{related}</body></html>")
    assert "hilo dental" in text and "Copenhague" not in text


def test_niche_gate_trend_needs_backing_headlines_and_drops_deals():
    from yan.research.scoring import niche_fit
    cfg = {"research": {"keywords": ["tiktok", "móvil", "xiaomi", "memoria"],
                        "exclude_keywords": ["black friday", "precio mínimo", "regalando"]}}
    one = [{"collector": "google_trends", "title": "ivan redondo", "extra": {"news": [
        {"title": "La canción viral de Sánchez en TikTok"}, {"title": "Redondo opina sobre las elecciones"},
        {"title": "Iván Redondo, en la radio"}]}}]
    assert not niche_fit("ivan redondo", one, cfg)["ok"]           # one headline of three is not enough
    two = [{"collector": "google_trends", "title": "redmi 15", "extra": {"news": [
        {"title": "Xiaomi presenta el móvil Redmi 15"}, {"title": "Redmi 15: precio del nuevo Xiaomi"}]}}]
    assert niche_fit("redmi 15", two, cfg)["ok"]
    assert not niche_fit("La tele de Xiaomi se adelanta al Black Friday con un precio mínimo", [], cfg)["ok"]
    assert niche_fit("El disparatado precio de la memoria revive una tecnología", [], cfg)["ok"]


def test_factory_channel_weight_gives_three_science_turns(monkeypatch):
    from yan import factory
    monkeypatch.setattr(factory.export, "export_pending", lambda slugs: [])
    monkeypatch.setattr(factory, "user_env_from_registry", lambda: None)
    monkeypatch.setattr(factory, "check_stop", lambda: None)   # a real data/STOP (a running factory being stopped) must not matter
    order, left = [], {"ciencia-es": 4}          # science runs dry after 4: the others fill in

    class F(factory.Factory):
        def turn(self, ch):
            if ch.slug in left:
                if not left[ch.slug]:
                    return None
                left[ch.slug] -= 1
            order.append(ch.slug)
            return "ready"
    F(["ciencia-es", "tech-es", "games-es"], False, 9).run()
    assert order == ["ciencia-es"] * 3 + ["tech-es", "games-es", "ciencia-es", "tech-es", "games-es", "tech-es"]


def _feedback_env(tmp_path, monkeypatch):
    from yan import db
    from yan.analytics import feedback
    monkeypatch.setattr(db, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(feedback, "data_dir", lambda: tmp_path)
    out = tmp_path / "listos"
    st = {"export": {"dir": str(out)}, "feedback": {"youtube_channel": "@yo", "min_with_views": 3, "min_age_days": 0}}
    vids = {"v1": ("tech-es", "Publicados", "Black Friday en MediaMarkt con rebajas en móviles"),
            "v2": ("tech-es", "Publicidad o política", "Ofertas de fibra de Digi para clientes"),
            "v3": ("tech-es", "Voz robótica", "Nvidia presenta su nueva gráfica"),
            "v4": ("tech-es", "", "Apple lanza el iPhone plegable"),
            "v5": ("tech-es", "Publicados", "Apple sube el precio del iPhone en Europa"),
            "v6": ("tech-es", "Publicados", "Samsung presenta el Galaxy S30 con batería de silicio")}
    with db.connect() as con:
        for vid, (ch, folder, topic) in vids.items():
            run = tmp_path / "runs" / ch / vid
            run.mkdir(parents=True)
            (run / "opportunity.json").write_text(json.dumps({"topic": topic}), encoding="utf-8")
            (run / "seo.json").write_text(json.dumps({"title": topic}), encoding="utf-8")
            d = out / ch / folder if folder else out / ch
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{vid}.mp4").write_bytes(b"x")
            con.execute("INSERT INTO exports(video_id,channel,path,exported_at) VALUES(?,?,?,?)",
                        (vid, ch, str(out / ch / f"{vid}.mp4"), 0))
    return feedback, st


def test_feedback_reads_owner_folders(tmp_path, monkeypatch):
    feedback, st = _feedback_env(tmp_path, monkeypatch)
    c = feedback.scan_folders(st)
    assert c == {"published": 3, "rejected": 1, "ignored": 1, "pending": 1}   # "Voz robótica" says nothing about topics
    m = feedback.load_model(st)
    cfg = {"research": {"keywords": ["fibra"]}}
    adj = feedback.learned_adjust("tech-es", "Nuevas ofertas de fibra de Digi para sus clientes", cfg, st, model=m)
    assert adj["reject"] and "descartaste" in adj["why"]
    assert not feedback.learned_adjust("ciencia-es", "Nuevas ofertas de fibra de Digi para sus clientes", cfg, st, model=m)["reject"]


def test_feedback_youtube_views_adjust_score(tmp_path, monkeypatch):
    feedback, st = _feedback_env(tmp_path, monkeypatch)
    feedback.scan_folders(st)
    monkeypatch.setenv("YAN_YT_API_KEY", "k")
    pages = {"channels": {"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]},
             "playlistItems": {"items": [{"snippet": {"resourceId": {"videoId": y}, "title": t, "publishedAt": "2026-11-01T00:00:00Z"}}
                                         for y, t in [("y1", "Black Friday en MediaMarkt con rebajas en móviles"),
                                                      ("y5", "Apple sube el precio del iPhone en Europa"),
                                                      ("y6", "Samsung presenta el Galaxy S30 con batería de silicio"),
                                                      ("y9", "Un vídeo que no hizo YAN")]]},
             "videos": {"items": [{"id": "y1", "statistics": {"viewCount": "100"}}, {"id": "y5", "statistics": {"viewCount": "9000"}},
                                  {"id": "y6", "statistics": {"viewCount": "500"}}, {"id": "y9", "statistics": {"viewCount": "7"}}]}}
    r = feedback.fetch_youtube(st, get=lambda url: pages[url.split("/v3/")[1].split("?")[0]])
    assert r == {"ok": True, "uploads": 4, "matched": 3, "units": 3}
    m = feedback.load_model(st)
    up = feedback.learned_adjust("tech-es", "Apple sube otra vez el precio del iPhone", {}, st, model=m)
    down = feedback.learned_adjust("tech-es", "MediaMarkt adelanta su Black Friday", {}, st, model=m)
    assert up["points"] > 0 > down["points"] and up["evidence"] == "verified"


def test_select_skips_story_already_made_by_sibling_channel(tmp_path, monkeypatch):
    from yan import db, pipeline
    from yan.config import load_channel
    monkeypatch.setattr(db, "data_dir", lambda: tmp_path)
    ch, sib = load_channel("naturaleza-es"), "ciencia-es"
    src = lambda u: db.j([{"collector": "news", "title": "t", "url": u}])
    with db.connect() as con:
        rows = [(sib, "Un coral del océano Índico mide 1,5 kilómetros", "produced", src("https://x.es/coral")),
                ("naturaleza-es", "Un coral del océano Índico mide 1,5 kilómetros y es un solo organismo", "new", src("https://y.es/otro")),
                ("naturaleza-es", "Los lobos vuelven a los Picos de Europa", "new", src("https://x.es/coral")),
                ("naturaleza-es", "Las abejas reconocen caras humanas", "new", src("https://z.es/abejas"))]
        for i, (c, t, stt, s) in enumerate(rows):
            con.execute("INSERT INTO opportunities(channel,topic,score,sources,fingerprint,status,created_at) VALUES(?,?,?,?,?,?,?)",
                        (c, t, 90 - i, s, f"fp{i}", stt, db.now()))
    monkeypatch.setattr(pipeline, "_feedback_model", lambda: {})
    got = pipeline.select(ch, min_score=0)
    assert got["topic"] == "Las abejas reconocen caras humanas"   # one same topic, one same source URL
    with db.connect() as con:
        assert [r[0] for r in con.execute("SELECT status FROM opportunities WHERE channel='naturaleza-es' ORDER BY id")] \
            == ["duplicate", "duplicate", "selected"]


def test_factory_upload_needs_switches_and_token(tmp_path, monkeypatch):
    """Upload after export: off unless both switches are on, and never opens a browser without token.json."""
    from yan import factory as fac
    calls = []
    monkeypatch.setattr(fac.pipeline, "publish", lambda ch, vid, **k: calls.append(vid) or {"status": "uploaded", "youtube_id": "x"})

    class Ch:
        slug, secrets_dir = "t", tmp_path
        def __init__(self, on): self.on = on
        def get(self, s, k=None, d=None): return self.on
    f = fac.Factory.__new__(fac.Factory)
    f.upload(Ch(True), "v1", {"publish": {"enabled": False}})
    f.upload(Ch(False), "v1", {"publish": {"enabled": True}})
    f.upload(Ch(True), "v1", {"publish": {"enabled": True}})          # no token.json yet
    assert calls == []
    (tmp_path / "token.json").write_text("{}")
    f.upload(Ch(True), "v1", {"publish": {"enabled": True}})
    assert calls == ["v1"]
