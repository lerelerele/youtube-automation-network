"""Slow tests: real last30days engine (mock mode, no network) and a full Short in a temp root."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.skipif(not (ROOT / "vendor/last30days-skill/skills").exists(), reason="no last30days checkout")
def test_last30days_adapter_mock():
    from yan.config import load_channel
    from yan.research.collectors import Last30Days
    sigs = Last30Days(load_channel("tech-es"), {"research": {}}).collect(mock=True)
    assert sigs and all(s.collector == "last30days" and s.url for s in sigs)


@pytest.mark.slow
def test_end_to_end_short(tmp_path):
    for d in ("yan", "vendor", "assets", "channels"):
        shutil.copytree(ROOT / d, tmp_path / d, symlinks=True)
    shutil.copy(ROOT / "settings.example.toml", tmp_path / "settings.example.toml")
    for _c in (tmp_path / "channels").glob("*/channel.toml"):     # CI has no cloned voice: allow the fallback here only
        _c.write_text(_c.read_text(encoding="utf-8").replace("require_owner_voice = true", "require_owner_voice = false"), encoding="utf-8")
    env = {**os.environ, "YAN_ROOT": str(tmp_path)}
    res = tmp_path / "channels/tech-es/research/2026-11-15_ram.json"
    scr = tmp_path / "channels/tech-es/research/2026-11-15_ram.script.json"
    py = [sys.executable, "-m", "yan"]
    subprocess.run(py + ["research", "-c", "tech-es", "--manual", str(res)], cwd=tmp_path, env=env, check=True,
                   capture_output=True)
    r = subprocess.run(py + ["make", "-c", "tech-es", "--opportunity", "1", "--llm-file", str(scr)], cwd=tmp_path,
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    run = next((tmp_path / "data/runs/tech-es").iterdir())
    qa = json.loads((run / "qa.json").read_text(encoding="utf-8"))
    assert qa["pass"] and 30 <= qa["duration"] <= 64
    # dry-run publish writes the request and never touches the network
    r = subprocess.run(py + ["publish", "-c", "tech-es", "--video", run.name], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0 and (run / "upload_request.json").exists()
