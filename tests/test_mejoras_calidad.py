"""02-12-2026 (owner): best hook >= 45, TTS gate, watchdog, evergreen 8-min long videos."""
import json
import shutil
import time
from pathlib import Path

import pytest

from yan.config import load_channel
from yan.content import script as scr
from yan.content.hooks import score_hook

ROOT = Path(__file__).resolve().parent.parent
RESEARCH = ROOT / "channels/tech-es/research/2026-11-15_ram.json"
SCRIPT = ROOT / "channels/tech-es/research/2026-11-15_ram.script.json"
STRONG = "¿Por qué tu próximo PC te cuesta más si los fabricantes de memoria ingresan un 369% más?"


def _signals():
    d = json.loads(RESEARCH.read_text(encoding="utf-8"))
    return [{"title": s["title"], "url": s["url"], "published_at": s.get("published_at", ""),
             "metrics": {}, "extra": {"claims": s.get("claims", [])}} for s in d["signals"]]


def _final():
    ch = load_channel("tech-es")
    return ch, scr.finalize(json.loads(SCRIPT.read_text(encoding="utf-8")), ch, _signals())


class FakeLLM:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), 0

    def complete(self, prompt, system="", json_mode=True):
        self.calls += 1
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return json.dumps(a, ensure_ascii=False)


# ------------------------------------------------------------------ 1. hooks
def test_strong_hook_scores_above_45_and_is_usable():
    ch, s = _final()
    assert score_hook(STRONG, "es")["verdict"] >= 45
    assert [r["hook"] for r in scr.usable_hooks([STRONG], s, ch, _signals())] == [STRONG]


def test_hook_gate_keeps_a_good_hook_without_calling_the_model():
    ch, s = _final()
    llm = FakeLLM([{"hooks": [STRONG]}])
    out = scr.ensure_hook(s, ch, _signals(), llm, st={"hooks": {"min_score": scr.hook_verdict(s)}})
    assert llm.calls == 0 and out["hook_gate"]["passed"]


def test_hook_gate_rewrites_only_the_hook_when_it_is_weak():
    ch, s = _final()
    floor = score_hook(STRONG, "es")["verdict"]
    assert scr.hook_verdict(s) < floor
    llm = FakeLLM([{"hooks": ["¿Sabías que la RAM sube?", STRONG]}])
    beats = [b["voice"] for b in s["beats"]]
    out = scr.ensure_hook(s, ch, _signals(), llm, st={"hooks": {"min_score": floor, "regen_attempts": 2}})
    assert out["hook"] == STRONG and out["narration"][0] == STRONG
    assert [b["voice"] for b in out["beats"]] == beats            # nothing else is rewritten
    assert out["hook_gate"]["passed"] and out["hook_gate"]["regenerations"] == 1


def test_hook_gate_rejects_the_script_when_no_hook_reaches_the_minimum():
    ch, s = _final()
    llm = FakeLLM([{"hooks": ["La memoria RAM sube de precio este año en todo el mundo."]}])
    with pytest.raises(ValueError, match="hook below the minimum score 99"):
        scr.ensure_hook(s, ch, _signals(), llm, st={"hooks": {"min_score": 99, "regen_attempts": 3}})
    assert llm.calls == 3


def test_hook_gate_is_off_with_min_score_zero_and_ignores_invented_figures():
    ch, s = _final()
    assert scr.ensure_hook(s, ch, _signals(), FakeLLM([{}]), st={"hooks": {"min_score": 0}}) is s
    bad = "¿Por qué tu próximo PC te cuesta más si la memoria ya sube un 812%?"     # 812 is in no source
    assert scr.usable_hooks([bad], s, ch, _signals()) == []


def test_finalize_explains_why_a_higher_scored_hook_was_skipped():
    ch = load_channel("tech-es")
    s = json.loads(SCRIPT.read_text(encoding="utf-8"))
    s["hooks"] = ["¿Sabías que tu PC te cuesta más antes de que nunca pagues?",
                  "Los fabricantes de memoria ingresan un 369% más que hace un año, y esa factura la pagas tú.",
                  "La RAM sube."]
    out = scr.finalize(s, ch, _signals())
    hc = out["hook_choice"]
    assert "369" in out["hook"] and hc["chosen"] == scr.hook_verdict(out)
    assert all(x["verdict"] > hc["chosen"] for x in hc["skipped"])


# ------------------------------------------------------------------ 5. evergreen 8-min long videos
def _ever(n_facts=34, collector="evergreen"):
    facts = [f"El dato número {i} del imperio dice que en el año {1500 + i} hubo {i * 3} batallas registradas." for i in range(n_facts)]
    return [{"collector": collector, "topic": "Dinastía Joseon", "title": "Dinastía Joseon",
             "url": "https://es.wikipedia.org/wiki/Dinast%C3%ADa_Joseon", "published_at": "", "metrics": {},
             "extra": {"claims": facts, "evergreen": collector == "evergreen"}}]


def _ch(**teaser):
    from yan.config import Channel
    ch = load_channel("historia-es")
    c = json.loads(json.dumps(ch.cfg))
    c["teaser"] = {"enabled": True, "long_topics": "evergreen", "long_require_8min": True,
                   "long_target_max_seconds": 720, "long_max_per_day": 1, "evergreen_min_sources": 1,
                   "evergreen_min_facts": 30, **teaser}
    return Channel(ch.slug, ch.dir, c)


def test_evergreen_bar_and_8_minute_plan_with_a_single_encyclopedia_source():
    from yan import teaser
    from yan.content import budget as bud
    ch = _ch()
    lch = teaser.long_channel(ch)
    teaser._evergreen_bar(lch, ch, _ever())
    p = bud.plan_for(lch, _ever())
    assert p["long_ok"] and p["extended"] and 480 <= p["target_seconds"] <= 720
    assert not bud.plan(_ever())["long_ok"]                       # the news bar still asks for 3 sites
    lch2 = teaser.long_channel(ch)
    teaser._evergreen_bar(lch2, ch, _ever(n_facts=20))
    assert not bud.plan_for(lch2, _ever(n_facts=20))["long_ok"]   # thin article: no long video


def test_strict_long_channel_never_writes_a_90_300_second_video(monkeypatch):
    from yan import teaser
    from yan.research import news
    monkeypatch.setattr(news, "fetch_article", lambda u: "")
    lch = teaser.long_channel(_ch())
    assert lch.cfg["format"]["require_extended"] and lch.cfg["format"]["extended_max"] == 720
    thin = _ever(n_facts=5, collector="news")
    with pytest.raises(ValueError, match="8-minute"):
        scr._generate(lch, {"topic": "x", "angle": "", "fingerprint": "abc"}, thin, FakeLLM([{}]))


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    for d in ("channels", "assets/lexicon"):
        shutil.copytree(ROOT / d, tmp_path / d)
    shutil.copy(ROOT / "settings.example.toml", tmp_path / "settings.example.toml")
    import yan.config as cfg
    import yan.export as ex
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setattr(ex, "ROOT", tmp_path)
    return tmp_path


def test_long_policy_news_go_to_shorts_and_the_daily_cap(sandbox):
    from yan import db, teaser
    ch = _ch()
    assert "actualidad" in teaser.long_policy(ch, _ever(collector="news"), "20261202-historia-es-aaaa")
    assert teaser.long_policy(ch, _ever(), "20261202-historia-es-aaaa") is None
    with db.connect() as con:
        con.execute("INSERT INTO videos(id,channel,status,created_at) VALUES('20261202-historia-es-bbbb-L','historia-es','ready',?)",
                    (time.time(),))
    assert "ya hay 1" in teaser.long_policy(ch, _ever(), "20261202-historia-es-aaaa")
    # a failed long attempt does not use up the day
    with db.connect() as con:
        con.execute("UPDATE videos SET status='producing' WHERE id='20261202-historia-es-bbbb-L'")
        con.execute("INSERT INTO stages(video_id,stage,status) VALUES('20261202-historia-es-bbbb-L','script','failed')")
    assert teaser.long_policy(ch, _ever(), "20261202-historia-es-aaaa") is None
    # a long video already started is always finished
    d = sandbox / "data" / "runs" / "historia-es" / "20261202-historia-es-cccc-L"
    d.mkdir(parents=True)
    (d / "script.json").write_text("{}", encoding="utf-8")
    assert teaser.long_policy(ch, _ever(collector="news"), "20261202-historia-es-cccc") is None


def test_long_policy_no_per_channel_cap_when_zero(sandbox):
    """04-12 (dueño): long_max_per_day = 0 leaves the material gate in charge, even if the niche already has a long video today."""
    from yan import db, teaser
    ch = _ch(long_max_per_day=0)
    with db.connect() as con:
        con.execute("INSERT INTO videos(id,channel,status,created_at) VALUES('20261202-historia-es-bbbb-L','historia-es','ready',?)",
                    (time.time(),))
    assert teaser.long_policy(ch, _ever(), "20261202-historia-es-aaaa") is None


def test_long_policy_global_daily_cap_still_applies(sandbox):
    """The factory-wide cap in settings.toml still sends further topics to Shorts."""
    from yan import db, teaser
    (sandbox / "settings.toml").write_text("[factory]\nlong_max_per_day_total = 1\n", encoding="utf-8")
    ch = _ch(long_max_per_day=0)
    with db.connect() as con:
        con.execute("INSERT INTO videos(id,channel,status,created_at) VALUES('20261202-ciencia-es-zzzz-L','ciencia-es','ready',?)",
                    (time.time(),))
    why = teaser.long_policy(ch, _ever(), "20261202-historia-es-aaaa")
    assert why and "tope global" in why


# ------------------------------------------------------------------ 4. TTS gate
def test_tts_gate_tells_name_spelling_from_real_mispronunciations():
    from yan.production import tts_gate as g
    benign = ["keyword mismatch: patryk -> patrick", "keyword mismatch: lykawka -> likauka",
              "keyword mismatch: elroq -> elrock", "keyword mismatch: edgerunners -> edge runners"]
    severe = ["keyword mismatch: be -> b", "number mismatch: tisiete -> te siete", "similarity 0.833 < 0.86",
              "keyword mismatch: tesla -> nvidia", "duration runaway (14.0s > 9.0s)"]
    assert all(g.is_benign({"flag_reason": r}) for r in benign)
    assert not any(g.is_benign({"flag_reason": r}) for r in severe)
    assert not g.is_benign({"flag_reason": benign[0]}, {**g.DEFAULTS, "ignore_name_spelling": False})
    lines = [{"flagged": False}, {"flagged": True, "flag_reason": benign[0]},
             {"flagged": True, "flag_reason": severe[1], "text": "un 27 %", "heard": "te siete"}]
    assert g.severe(lines) == [2]
    h = g.hold_for({"lines": lines})
    assert h["lines"] == [2] and "tisiete" in g.hold_text(h)
    assert g.hold_for({"lines": lines[:2]}) is None
    assert g.hold_for({"lines": lines}, {**g.DEFAULTS, "block_upload": False}) is None


def _ready(root, vid, slug="motor-es"):
    from yan import db
    run = root / "data" / "runs" / slug / vid
    run.mkdir(parents=True)
    (run / "final.mp4").write_bytes(b"MP4")
    (run / "seo.json").write_text(json.dumps({"title": "T", "description": "D", "tags": []}), encoding="utf-8")
    (run / "qa.json").write_text(json.dumps({"pass": True, "duration": 40, "checks": []}), encoding="utf-8")
    (run / "script.json").write_text("{}", encoding="utf-8")
    with db.connect() as con:
        con.execute("INSERT INTO opportunities(id,channel,topic,fingerprint,status) VALUES(77,?,?,?,?)",
                    (slug, "El Tank 300 llega a España", "fp77", "produced"))
        con.execute("INSERT INTO videos(id,channel,opportunity_id,status,run_dir,created_at) VALUES(?,?,?,?,?,?)",
                    (vid, slug, 77, "ready", str(run), time.time()))
    return run


def test_held_video_goes_to_review_folder_and_is_never_uploaded(sandbox):
    from yan import db, export, pipeline
    run = _ready(sandbox, "20261202-motor-es-aaaa-S")
    tts = {"engine": "owner_voice", "owner_voice": True, "lines": [
        {"text": "Tiene 48V", "flagged": True, "flag_reason": "number mismatch: voltios -> uve", "heard": "uve"}]}
    (run / "tts.json").write_text(json.dumps(tts), encoding="utf-8")
    ch = load_channel("motor-es")
    r = pipeline.Run(ch, "20261202-motor-es-aaaa-S")
    h = pipeline.mark_hold(r, tts)
    assert h and (run / "hold.json").exists()
    with db.connect() as con:
        assert "uve" in con.execute("SELECT hold FROM videos WHERE id=?", (r.id,)).fetchone()[0]
    out = export.export_video("motor-es", r.id)
    assert "Revisar voz" in out["file"]
    txt = Path(out["file"]).with_suffix(".txt").read_text(encoding="utf-8-sig")
    assert "RETENIDO" in txt
    with pytest.raises(RuntimeError, match="retenido"):
        pipeline.publish(ch, r.id, dry_run=True)
    # a clean re-voice clears the hold
    tts["lines"][0].update(flagged=False)
    assert pipeline.mark_hold(r, tts) is None and not (run / "hold.json").exists()
    with db.connect() as con:
        assert con.execute("SELECT hold FROM videos WHERE id=?", (r.id,)).fetchone()[0] is None


# ------------------------------------------------------------------ 3. watchdog (decision logic, dry)
from yan import watchdog as wd  # noqa: E402

C = dict(wd.DEFAULTS)
NOW = 1_800_000_000.0


def _facts(worker=True, activity_age=60, last_ready_age=600, code_age=None, deliberate=False, errors=0,
           long_run=False, stop_file=False, paused=False, launcher=True, created_age=3600 * 5):
    w = {"pid": 33336, "created": NOW - created_age} if worker else None
    return {"now": NOW, "farm": {"worker": w, "launcher": ({"pid": 2992} if worker and launcher else None),
                                 "wrapper": {"pid": 49776} if worker else None},
            "log": {"log": "factory-x.log", "activity": NOW - activity_age, "last_ready": NOW - last_ready_age,
                    "errors_recent": errors, "deliberate_stop": deliberate, "idle": False,
                    "long_in_progress": long_run, "last_start": NOW - created_age},
            "code_mtime": (NOW - code_age) if code_age is not None else NOW - created_age - 100,
            "stop_file": stop_file, "paused": paused}


def test_watchdog_healthy_does_nothing():
    r = wd.decide(_facts(), {}, C)
    assert r["action"] == "none" and r["alerts"] == []


def test_watchdog_dead_farm_is_started_but_a_manual_stop_is_respected():
    r = wd.decide(_facts(worker=False), {}, C)
    assert r["action"] == "start" and r["state"]["phase"] == "starting"
    r = wd.decide(_facts(worker=False, deliberate=True), {}, C)
    assert r["action"] == "none" and r["alerts"][0][0] == "manual_stop"


def test_watchdog_new_code_waits_until_settled_then_stops_and_waits_for_the_video():
    r = wd.decide(_facts(code_age=5 * 60, created_age=3600), {}, C)
    assert r["action"] == "none" and "espero" in r["why"]
    r = wd.decide(_facts(code_age=20 * 60, created_age=3600), {}, C)
    assert r["action"] == "stop" and r["state"]["phase"] == "stopping"
    st = r["state"]
    r = wd.decide(_facts(code_age=20 * 60, created_age=3600, activity_age=120), st, C)
    assert r["action"] == "none" and "esperando" in r["why"]          # still finishing its video
    r = wd.decide(_facts(worker=False, deliberate=True), st, C)
    assert r["action"] == "start"                                      # our own stop, not a manual one


def test_watchdog_kills_only_when_the_log_is_still_for_90_minutes():
    st = {"phase": "stopping", "since": NOW - 4 * 3600, "restarts": [NOW - 4 * 3600]}
    assert wd.decide(_facts(activity_age=80 * 60), st, C)["action"] == "none"
    assert wd.decide(_facts(activity_age=95 * 60), st, C)["action"] == "kill_start"
    r = wd.decide(_facts(activity_age=95 * 60), {}, C)
    assert r["action"] == "kill_start" and any(a[0] == "hung" for a in r["alerts"])


def test_watchdog_rate_limit_and_gives_up_after_three_failed_restarts():
    r = wd.decide(_facts(worker=False), {"restarts": [NOW - 20 * 60]}, C)
    assert r["action"] == "none" and any(a[0] == "rate_limited" for a in r["alerts"])
    st = {"phase": "starting", "since": NOW - 10 * 60, "failed": 2, "restarts": [NOW - 10 * 60]}
    r = wd.decide(_facts(worker=False), st, C)
    assert r["state"]["gave_up"] and any(a[0] == "gave_up" for a in r["alerts"])
    r = wd.decide(_facts(worker=False), {**r["state"], "restarts": []}, C)
    assert r["action"] == "none"


def test_watchdog_successful_start_resets_failures():
    st = {"phase": "starting", "since": NOW - 11 * 60, "failed": 2, "restarts": [NOW - 11 * 60]}
    r = wd.decide(_facts(created_age=10 * 60), st, C)
    assert r["state"]["phase"] == "idle" and r["state"]["failed"] == 0


def test_watchdog_alerts_no_video_crash_loop_and_missing_launcher():
    r = wd.decide(_facts(last_ready_age=130 * 60), {}, C)
    assert [a[0] for a in r["alerts"]] == ["no_video"] and r["action"] == "none"
    assert wd.decide(_facts(last_ready_age=130 * 60, long_run=True), {}, C)["alerts"] == []
    keys = [a[0] for a in wd.decide(_facts(errors=4, launcher=False), {}, C)["alerts"]]
    assert "crash_loop" in keys and "no_launcher" in keys
    assert wd.decide(_facts(worker=False), {}, C)["action"] == "start"
    assert wd.decide(_facts(worker=False, paused=True), {}, C)["action"] == "none"


def test_watchdog_reads_the_factory_log_and_process_tree(tmp_path):
    log = tmp_path / "factory-20261202.log"
    now = time.time()
    t = lambda s: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - s)) + ",123"   # noqa: E731
    log.write_text("\n".join([
        f"{t(7200)} INFO fábrica en marcha · canales: x",
        f"{t(3000)} ERROR [motor-es] error inesperado; la fábrica sigue",
        "Traceback (most recent call last):",
        f"{t(2000)} INFO [tech-es]   LISTO -> C:/listos/a.mp4",
        f"{t(1000)} INFO [games-es] 3 fuentes independientes (mínimo 3), 29 hechos distintos. Entra en vídeo largo.",
        f"{t(500)} INFO Plano 0 listo en 268 s"]), encoding="utf-8")
    f = wd.log_facts(log, now)
    assert f["errors_recent"] == 1 and abs(f["last_ready"] - (now - 2000)) < 2 and f["long_in_progress"]
    assert not f["deliberate_stop"]
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"\n{t(10)} INFO parada solicitada: fábrica detenida (3 vídeos en esta sesión)\n")
    assert wd.log_facts(log, now)["deliberate_stop"]
    procs = [{"pid": 49776, "ppid": 1, "name": "powershell.exe", "cmd": "powershell -File producir.ps1 -SinAbrir"},
             {"pid": 2992, "ppid": 49776, "name": "python.exe", "cmd": ".venv\\Scripts\\python.exe -m yan factory -c a,b"},
             {"pid": 33336, "ppid": 2992, "name": "python.exe", "cmd": "Python312\\python.exe -m yan factory -c a,b"}]
    fm = wd.farm(procs)
    assert (fm["wrapper"]["pid"], fm["launcher"]["pid"], fm["worker"]["pid"]) == (49776, 2992, 33336)
    procs_w = [
        {"pid": 10, "ppid": 1, "name": "pythonw.exe", "cmd": ".venv\\Scripts\\pythonw.exe -m yan factory -c a,b"},
        {"pid": 11, "ppid": 10, "name": "pythonw.exe", "cmd": "Python312\\pythonw.exe -m yan factory -c a,b"},
    ]
    fm_w = wd.farm(procs_w)
    assert fm_w["wrapper"] is None
    assert (fm_w["launcher"]["pid"], fm_w["worker"]["pid"]) == (10, 11)
    assert wd.farm([])["worker"] is None
