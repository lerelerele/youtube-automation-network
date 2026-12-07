"""ComfyUI health check in the watchdog (04-12-2026): retries, startup grace, hourly cap. Mocks only, no network."""
import time

from yan import watchdog as wd

C = {**wd.DEFAULTS, "comfyui_retries": 2, "comfyui_retry_seconds": 0, "comfyui_startup_grace_minutes": 3,
     "comfyui_max_relaunches_per_hour": 3, "comfyui_task": "YAN-comfyui"}
NOW = 1_800_000_000.0
FARM = {"now": NOW, "farm": {"worker": {"pid": 1, "created": NOW - 3600}, "launcher": {"pid": 2}, "wrapper": {"pid": 3}},
        "log": {"log": "x", "activity": NOW - 60, "last_ready": NOW - 120, "errors_recent": 0, "deliberate_stop": False,
                "idle": False, "long_in_progress": False, "last_start": NOW - 3600},
        "code_mtime": NOW - 7200, "stop_file": False, "paused": False}


def test_probe_accepts_http_200():
    class R:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): pass
    import urllib.request as u
    old = u.urlopen
    u.urlopen = lambda url, timeout=5: R()
    try:
        assert wd.probe_comfyui("http://127.0.0.1:8188/system_stats") == (True, "ok")
    finally:
        u.urlopen = old


def test_probe_reports_connection_error():
    import urllib.request as u
    old = u.urlopen
    def boom(url, timeout=5):
        raise OSError("refused")
    u.urlopen = boom
    try:
        ok, why = wd.probe_comfyui("http://127.0.0.1:8188/system_stats")
        assert not ok and "OSError" in why and "refused" in why
    finally:
        u.urlopen = old


def test_retry_recovers_after_one_failure_and_does_not_sleep_when_delay_is_zero():
    calls = {"n": 0, "slept": []}
    def probe(url):
        calls["n"] += 1
        return (False, "timeout") if calls["n"] == 1 else (True, "ok")
    ok, why = wd.comfyui_up(C, probe=probe, sleep=lambda s: calls["slept"].append(s))
    assert ok and why == "ok" and calls["n"] == 2 and calls["slept"] == [0]


def test_all_retries_fail():
    calls = {"n": 0}
    def probe(url):
        calls["n"] += 1
        return False, "down"
    ok, why = wd.comfyui_up(C, probe=probe, sleep=lambda s: None)
    assert not ok and why == "down" and calls["n"] == 3   # 1 + 2 retries


def test_decide_comfy_ok_does_not_relaunch_or_touch_the_farm():
    farm = wd.decide(FARM, {"phase": "idle"}, C)
    r = wd.decide_comfy(True, "ok", farm["state"], C, NOW)
    assert r["action"] == "none" and r["why"] == "ComfyUI: ok" and r["alerts"] == []
    assert r["state"]["comfy"]["ok"] is True and r["state"]["comfy"]["last_ok"] == NOW
    assert r["state"]["phase"] == "idle" and farm["action"] == "none"


def test_decide_comfy_down_relaunches_and_records_time():
    r = wd.decide_comfy(False, "OSError: refused", {"phase": "idle"}, C, NOW)
    assert r["action"] == "start" and "relanzo YAN-comfyui" in r["why"]
    assert r["state"]["comfy"]["last_relaunch"] == NOW
    assert r["state"]["comfy"]["relaunches"] == [NOW]
    assert r["state"]["phase"] == "idle"          # farm untouched


def test_startup_grace_skips_a_second_relaunch():
    st = {"phase": "idle", "comfy": {"last_relaunch": NOW - 60, "relaunches": [NOW - 60]}}
    r = wd.decide_comfy(False, "down", st, C, NOW)
    assert r["action"] == "none" and "margen de arranque" in r["why"]
    assert r["state"]["comfy"]["relaunches"] == [NOW - 60]


def test_hourly_cap_alerts_and_does_not_relaunch():
    prev = [NOW - 3000, NOW - 2000, NOW - 1000]
    st = {"comfy": {"last_relaunch": NOW - 1000, "relaunches": prev}}
    r = wd.decide_comfy(False, "down", st, C, NOW)
    assert r["action"] == "none" and "3 relanzamientos" in r["why"]
    assert r["alerts"][0][0] == "comfy_rate_limited"
    # a relaunch from two hours ago is forgotten
    st2 = {"comfy": {"last_relaunch": NOW - 4 * 3600, "relaunches": [NOW - 4 * 3600]}}
    r2 = wd.decide_comfy(False, "down", st2, C, NOW)
    assert r2["action"] == "start" and r2["state"]["comfy"]["relaunches"] == [NOW]


def test_farm_restart_decision_is_independent():
    # new code would stop the farm; ComfyUI being down must not change that action
    facts = dict(FARM)
    facts["code_mtime"] = NOW - 20 * 60
    facts["farm"] = {**FARM["farm"], "worker": {"pid": 1, "created": NOW - 3600}}
    r = wd.decide(facts, {}, C)
    assert r["action"] == "stop"
    c = wd.decide_comfy(False, "down", r["state"], C, NOW)
    assert r["action"] == "stop" and c["action"] == "start" and c["state"]["phase"] == "stopping"