"""Audience-retention analysis with the vendored yt-retention/retention.py.

Input: the CSV you export from YouTube Studio (Analytics -> video -> Engagement -> retention chart ->
download). The YouTube APIs do not offer per-second retention for regular channels, so this step needs
that export. Output: data/runs/<channel>/<id>/retention.json with hook leak, cliffs (and what the
narration said at each cliff, from captions.srt) and the middle slide.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ..config import ROOT

TOOL = ROOT / "vendor" / "youtube_agent_skill" / "skills" / "yt-retention" / "retention.py"


def analyse(run_dir: Path, csv_path: Path) -> dict:
    qa = json.loads((run_dir / "qa.json").read_text(encoding="utf-8"))
    cmd = [sys.executable, str(TOOL), str(csv_path), "--json", "--duration", f"{qa['duration']:.2f}"]
    srt = run_dir / "captions.srt"
    if srt.exists():
        cmd += ["--transcript", str(srt)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(r.stdout + r.stderr)
    out = json.loads(r.stdout)
    hl = out["hook_leak"]
    out["verdict"] = "healthy" if hl < 25 else "leaking" if hl < 40 else "severe"
    (run_dir / "retention.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out
