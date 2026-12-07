"""Tests de genclips contra un ComfyUI simulado (http.server en un hilo)."""
import json
import subprocess
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from yan.production import genclips as g

ROOT = Path(__file__).resolve().parents[1]
STILL = ROOT / "workflows/still_flux_schnell.json"
VIDEO = ROOT / "workflows/i2v_wan22_5b.json"
LICS = {"flux1-schnell-fp8.safetensors": "apache-2.0", "wan2.2_ti2v_5B_fp16.safetensors": "apache-2.0",
        "umt5_xxl_fp8_e4m3fn_scaled.safetensors": "apache-2.0", "wan2.2_vae.safetensors": "apache-2.0"}


def _make_media(tmp: Path):
    png, mp4 = tmp / "s.png", tmp / "c.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=red:s=704x1280",
                    "-frames:v", "1", str(png)], check=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=s=704x1280:r=24:d=2",
                    "-pix_fmt", "yuv420p", str(mp4)], check=True)
    return png.read_bytes(), mp4.read_bytes()


class FakeComfy:
    def __init__(self, tmp, nodes=None, vram_gb=16, fail_video=False, never_finish=False):
        self.png, self.mp4 = _make_media(tmp)
        self.nodes = nodes
        self.vram = vram_gb
        self.fail_video = fail_video
        self.never_finish = never_finish
        self.history, self.submitted, self.freed, self.uploads = {}, [], 0, []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                b = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                p = self.path
                if p == "/system_stats":
                    return self._send(200, {"devices": [{"vram_total": fake.vram * 1024 ** 3}]})
                if p == "/object_info":
                    types = fake.nodes
                    if types is None:
                        types = {n["class_type"] for f in (STILL, VIDEO) for n in g.load_template(f).values()}
                    return self._send(200, {t: {} for t in types})
                if p.startswith("/models/"):
                    return self._send(200, list(LICS))
                if p.startswith("/history/"):
                    pid = p.split("/")[-1]
                    return self._send(200, {} if fake.never_finish else {pid: fake.history[pid]} if pid in fake.history else {})
                if p.startswith("/view"):
                    return self._send(200, fake.mp4 if ".mp4" in p else fake.png, "application/octet-stream")
                self._send(404, {})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(n)
                if self.path == "/prompt":
                    wf = json.loads(body)["prompt"]
                    fake.submitted.append(wf)
                    pid = uuid.uuid4().hex
                    is_video = any(v["class_type"] == "SaveVideo" for v in wf.values())
                    if is_video and fake.fail_video:
                        fake.history[pid] = {"status": {"status_str": "error", "completed": False,
                                                        "messages": [["execution_error", {"exception_message": "OOM"}]]},
                                             "outputs": {}}
                    elif is_video:
                        fake.history[pid] = {"status": {"status_str": "success", "completed": True},
                                             "outputs": {"12": {"images": [{"filename": "x_clip_00001_.mp4", "subfolder": "yan", "type": "output"}],
                                                                "animated": [True]}}}
                    else:
                        fake.history[pid] = {"status": {"status_str": "success", "completed": True},
                                             "outputs": {"7": {"images": [{"filename": "x_still_00001_.png", "subfolder": "yan", "type": "output"}]}}}
                    return self._send(200, {"prompt_id": pid, "node_errors": {}})
                if self.path == "/upload/image":
                    fake.uploads.append(len(body))
                    return self._send(200, {"name": "up.png", "subfolder": "", "type": "input"})
                if self.path == "/free":
                    fake.freed += 1
                    return self._send(200, {})
                if self.path == "/interrupt":
                    return self._send(200, {})
                self._send(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


def cfg_for(url, **kw):
    base = dict(enabled=True, url=url, still_workflow=str(STILL), video_workflow=str(VIDEO), models=dict(LICS),
                max_clips=2, ollama_url="http://127.0.0.1:9", out_width=216, out_height=384)
    base.update(kw)
    return g.GenClipsConfig(**base)


@pytest.fixture
def comfy(tmp_path):
    f = FakeComfy(tmp_path)
    yield f
    f.close()


def _fast_client(url):
    c = g.ComfyClient(url)
    orig = c.wait
    c.wait = lambda pid, timeout, poll=0.05: orig(pid, timeout, poll)
    return c


def test_fill_template_types_and_missing():
    wf = g.fill_template(g.load_template(VIDEO), {"prompt": "p", "negative": "n", "seed": 7, "width": 704, "height": 1280,
                                                   "frames": 121, "fps": 24, "steps_video": 20, "image": "a.png", "prefix": "yan/k"})
    assert wf["8"]["inputs"]["length"] == 121 and isinstance(wf["9"]["inputs"]["seed"], int)
    assert wf["5"]["inputs"]["text"].startswith("p,")
    with pytest.raises(g.GenClipsError):
        g.fill_template({"a": "{{nada}}"}, {})


def test_license_guard_blocks_noncommercial():
    cfg = g.GenClipsConfig(commercial=True, models={**LICS, "flux1-schnell-fp8.safetensors": "non-commercial"})
    probs = g.check_licenses(cfg, [g.load_template(STILL)])
    assert probs and "flux1-schnell" in probs[0]
    cfg.commercial = False
    assert g.check_licenses(cfg, [g.load_template(STILL)]) == []


def test_unknown_license_blocked_when_commercial():
    cfg = g.GenClipsConfig(commercial=True, models={})
    assert len(g.check_licenses(cfg, [g.load_template(VIDEO)])) == 3


def test_preflight_ok(comfy):
    assert g.preflight(cfg_for(comfy.url)) == []


def test_preflight_reports_missing_nodes_and_low_vram(tmp_path):
    f = FakeComfy(tmp_path, nodes={"KSampler"}, vram_gb=8)
    try:
        probs = g.preflight(cfg_for(f.url))
        assert any("VRAM" in p for p in probs)
        assert any("Wan22ImageToVideoLatent" in p for p in probs)
    finally:
        f.close()


def test_preflight_comfy_down():
    probs = g.preflight(cfg_for("http://127.0.0.1:9"))
    assert probs and "no responde" in probs[-1]


def test_generate_end_to_end_and_resume(comfy, tmp_path):
    shots = [g.Shot("a", "lighthouse", 1), g.Shot("b", "bottle", 2), g.Shot("c", "sea", 3)]
    res = g.generate_clips(shots, cfg_for(comfy.url), tmp_path / "run", client=_fast_client(comfy.url))
    assert len(res) == 2 and all(r.path and r.path.exists() for r in res)      # max_clips=2
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(res[0].path)], capture_output=True, text=True).stdout.strip()
    assert probe == "216,384"
    assert len(comfy.submitted) == 4 and comfy.freed == 1 and len(comfy.uploads) == 2
    v = comfy.submitted[1]
    assert v["7"]["inputs"]["image"] == "up.png" and v["8"]["inputs"]["length"] % 4 == 1
    g.generate_clips(shots, cfg_for(comfy.url), tmp_path / "run", client=_fast_client(comfy.url))
    assert len(comfy.submitted) == 4                                              # reanuda sin regenerar


def test_video_failure_is_reported_not_raised(tmp_path):
    f = FakeComfy(tmp_path, fail_video=True)
    try:
        res = g.generate_clips([g.Shot("a", "x", 1)], cfg_for(f.url), tmp_path / "r", client=_fast_client(f.url))
        assert res[0].path is None and "OOM" in res[0].error and f.freed == 1
    finally:
        f.close()


def test_timeout_interrupts(tmp_path):
    f = FakeComfy(tmp_path, never_finish=True)
    try:
        res = g.generate_clips([g.Shot("a", "x", 1)], cfg_for(f.url, timeout_per_clip=1, total_budget=100),
                               tmp_path / "r", client=_fast_client(f.url))
        assert res[0].path is None and "Tiempo agotado" in res[0].error
    finally:
        f.close()


def test_disabled_and_down_fall_back(tmp_path):
    shots = [g.Shot("a", "x", 1)]
    assert g.generate_clips(shots, cfg_for("http://x", enabled=False), tmp_path)[0].error == "genclips desactivado"
    r = g.generate_clips(shots, cfg_for("http://127.0.0.1:9"), tmp_path)[0]
    assert r.path is None and "no responde" in r.error


def test_license_block_prevents_any_submit(comfy, tmp_path):
    cfg = cfg_for(comfy.url, models={})
    r = g.generate_clips([g.Shot("a", "x", 1)], cfg, tmp_path, client=_fast_client(comfy.url))[0]
    assert r.path is None and r.error.startswith("licencia") and comfy.submitted == []


def test_shots_from_lines_spread_and_llm():
    lines = [f"frase {i}" for i in range(10)]
    s = g.shots_from_lines(lines, 3)
    assert [x.text for x in s] == ["frase 0", "frase 4", "frase 9"] or [x.text for x in s] == ["frase 0", "frase 5", "frase 9"]
    s2 = g.shots_from_lines(lines, 2, llm=lambda p: 'Claro: ["a red lighthouse", "a glass bottle"]')
    assert [x.prompt for x in s2] == ["a red lighthouse", "a glass bottle"]
    s3 = g.shots_from_lines(lines, 2, llm=lambda p: "no json")
    assert [x.prompt for x in s3] == [x.text for x in s3]
    assert g.shots_from_lines([], 3) == []


def test_normalize_pads_short_clip(tmp_path):
    _, mp4 = _make_media(tmp_path)
    src = tmp_path / "in.mp4"
    src.write_bytes(mp4)
    out = g.normalize_clip(src, tmp_path / "o.mp4", 216, 384, 30, seconds=3.5)
    d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                             capture_output=True, text=True).stdout)
    assert abs(d - 3.5) < 0.1


def test_config_from_toml(tmp_path):
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows/still_flux_schnell.json").write_text("{}")
    t = tmp_path / "channel.toml"
    t.write_text((ROOT / "workflows/channel_genclips.example.toml").read_text(encoding="utf-8"), encoding="utf-8")
    cfg = g.GenClipsConfig.from_toml(t)
    assert cfg.models["wan2.2_vae.safetensors"] == "apache-2.0" and cfg.commercial and not cfg.enabled
    assert cfg.still_workflow == str(tmp_path / "workflows/still_flux_schnell.json")


# ---------------------------------------------------------------- integración en el pipeline
def test_pick_scenes_skips_loop_and_text_only_scenes():
    specs = [{}, {}, {}, {}, {}, {"_loop": True}]
    scenes = [{"media_ok": m} for m in (True, False, True, True, True, True)]
    assert g.pick_scenes(specs, scenes, 1) == [0]
    assert g.pick_scenes(specs, scenes, 2) == [0, 4]
    assert g.pick_scenes(specs, scenes, 9) == [0, 2, 3, 4]
    assert g.pick_scenes(specs, scenes, 0) == []


def test_shots_for_scenes_falls_back_to_stock_query():
    shots = g.shots_for_scenes(["La RAM sube", "Nadie lo esperaba"], ["memory chips factory", ""])
    assert [s.prompt for s in shots] == ["memory chips factory", "Nadie lo esperaba"]
    bad_llm = lambda p: "no json"  # noqa: E731
    assert g.shots_for_scenes(["a"], ["q"], bad_llm)[0].prompt == "q"


@pytest.mark.slow
def test_short_uses_ai_clips_as_backgrounds(tmp_path):
    """Short completo con genclips activado contra el ComfyUI simulado: los planos entran como fondo de vídeo
    en las escenas elegidas, el bucle reutiliza el del gancho y el vídeo pasa QA."""
    import os
    import shutil
    import sys
    comfy = FakeComfy(tmp_path)
    try:
        for d in ("yan", "vendor", "assets", "channels", "workflows"):
            shutil.copytree(ROOT / d, tmp_path / d, symlinks=True)
        shutil.copy(ROOT / "settings.example.toml", tmp_path / "settings.example.toml")
        for c in (tmp_path / "channels").glob("*/channel.toml"):
            c.write_text(c.read_text(encoding="utf-8").replace("require_owner_voice = true", "require_owner_voice = false"),
                         encoding="utf-8")
        ch = tmp_path / "channels/tech-es/channel.toml"
        txt = ch.read_text(encoding="utf-8")
        assert "[genclips]" in txt
        txt = (txt.replace("enabled = false                 # true cuando", "enabled = true                  # true cuando")
               .replace('url = "http://127.0.0.1:8188"', f'url = "{comfy.url}"')
               .replace("max_clips = 3 ", "max_clips = 2 ")
               .replace("loop_line = false", "loop_line = true"))   # este test comprueba también el bucle
        txt += '\n'  # ollama apagado en el test: nada que descargar
        ch.write_text(txt, encoding="utf-8")
        env = {**os.environ, "YAN_ROOT": str(tmp_path)}
        py = [sys.executable, "-m", "yan"]
        res = tmp_path / "channels/tech-es/research/2026-11-15_ram.json"
        scr = tmp_path / "channels/tech-es/research/2026-11-15_ram.script.json"
        subprocess.run(py + ["research", "-c", "tech-es", "--manual", str(res)], cwd=tmp_path, env=env, check=True,
                       capture_output=True)
        r = subprocess.run(py + ["make", "-c", "tech-es", "--opportunity", "1", "--llm-file", str(scr)], cwd=tmp_path,
                           env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2500:]
        run = next((tmp_path / "data/runs/tech-es").iterdir())
        gj = json.loads((run / "genclips.json").read_text(encoding="utf-8"))
        assert gj["enabled"] and len(gj["clips"]) == 2 and all(c["path"] for c in gj["clips"])
        assert gj["clips"][0]["scene"] == 0
        vis = json.loads((run / "visuals.json").read_text(encoding="utf-8"))
        ai = [i for i, m in enumerate(vis["media"]) if m and m.get("source") == "genclips"]
        assert ai[:2] == [c["scene"] for c in gj["clips"]] and len(ai) == 3   # + la línea de bucle
        assert "planos generados con IA" in vis["credits"]
        rend = json.loads((run / "render.json").read_text(encoding="utf-8"))
        assert all(rend["scenes"][i]["background"] == "video" for i in ai)
        assert json.loads((run / "qa.json").read_text(encoding="utf-8"))["pass"]
        assert comfy.freed == 1 and len(comfy.submitted) == 4
    finally:
        comfy.close()
