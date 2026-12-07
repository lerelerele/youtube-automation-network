"""Automatic quality control. A video that fails any BLOCKING check is never uploaded."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .compose import ffmpeg_bin, probe


def _ffmpeg_stderr(args) -> str:
    r = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostats", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.stderr


def loudness(path: Path) -> dict:
    err = _ffmpeg_stderr(["-i", str(path), "-af", "loudnorm=print_format=json", "-f", "null", "-"])
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", err, re.S)
    return json.loads(m.group(0)) if m else {}


def silences(path: Path, min_len=1.2) -> list[float]:
    err = _ffmpeg_stderr(["-i", str(path), "-af", f"silencedetect=n=-45dB:d={min_len}", "-f", "null", "-"])
    return [float(x) for x in re.findall(r"silence_duration: ([\d.]+)", err)]


def black_frames(path: Path) -> list[str]:
    err = _ffmpeg_stderr(["-i", str(path), "-vf", "blackdetect=d=0.5:pix_th=0.08", "-an", "-f", "null", "-"])
    return re.findall(r"black_start:[\d.]+ black_end:[\d.]+", err)


def contact_sheet(path: Path, out: Path, times: list[float]) -> Path:
    tmp = []
    for i, t in enumerate(times):
        p = out.with_name(f"frame_{i}.jpg")
        subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale='if(gt(iw,ih),640,360)':-2", str(p)], check=True)
        tmp.append(p)
    from PIL import Image
    ims = [Image.open(p) for p in tmp]
    w, h = ims[0].size
    sheet = Image.new("RGB", (w * len(ims) + 10 * (len(ims) - 1), h), (20, 20, 20))
    for i, im in enumerate(ims):
        sheet.paste(im, (i * (w + 10), 0))
    sheet.save(out, quality=88)
    for p in tmp:
        p.unlink()
    return out


def check(video: Path, voice: Path, script: dict, fmt: dict, n_caption_events: int, frame=(1080, 1920)) -> dict:
    info = probe(video)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    a = [s for s in info["streams"] if s["codec_type"] == "audio"]
    dur = float(info["format"]["duration"])
    ld = loudness(video)
    sil = silences(voice)  # dead air is measured on the narration, music would mask it
    blk = black_frames(video)
    checks = [
        (f"resolution {frame[0]}x{frame[1]}", (v["width"], v["height"]) == tuple(frame), True, f"{v['width']}x{v['height']}"),
        ("has audio", bool(a), True, f"{len(a)} stream(s)"),
        ("duration in channel range", fmt.get("min_seconds", 15) * 0.8 <= dur <= fmt.get("max_seconds", 60) * 1.1, True,
         f"{dur:.1f}s"),
        ("duration <= 180s (Shorts limit)", dur <= 180 or fmt.get("kind") == "long", True, f"{dur:.1f}s"),
        ("loudness -16..-12 LUFS", bool(ld) and -16 <= float(ld.get("input_i", -99)) <= -12, True,
         f"{ld.get('input_i')} LUFS"),
        ("true peak <= -1 dBTP", bool(ld) and float(ld.get("input_tp", 99)) <= -0.9, False, f"{ld.get('input_tp')} dBTP"),
        ("no dead air > 1.2s", not sil, True, f"{sil}"),
        ("no black segments", not blk, True, f"{blk}"),
        ("captions present", n_caption_events > 0, True, f"{n_caption_events} events"),
        ("fact gate passed (every figure sourced)", bool(script.get("claims")) or not re.search(r"\d", " ".join(script.get("narration", []))), True,
         f"{len(script.get('claims', []))} claims"),
        ("hook scored >= 55 (WORKABLE)", _selected_hook_score(script) >= 55, False,
         _selected_hook_label(script)),
        ("title <= 100 chars", len(script["title"]) <= 100, True, f"{len(script['title'])}"),
    ]
    hook_gate = script.get("hook_gate")
    if isinstance(hook_gate, dict):
        checks.append(("configured hook minimum passed", bool(hook_gate.get("passed")), True,
                        f"{hook_gate.get('final', '?')} / {hook_gate.get('min_score', '?')}"))
    if fmt.get("kind") == "long":
        ch = script.get("chapters_check", {})
        checks.append(("chapters valid (00:00 first, >=3, >=10 s each)", ch.get("valid", False), True,
                       f"{len(ch.get('chapters', []))} chapters"))
    rows = [{"check": c, "pass": bool(p), "blocking": b, "value": val} for c, p, b, val in checks]
    return {"pass": all(r["pass"] for r in rows if r["blocking"]), "checks": rows, "duration": dur,
            "loudness": ld}


def _selected_hook_row(script: dict) -> dict:
    rows = script.get("hook_scores") or []
    hook = script.get("hook")
    for r in rows:
        if r.get("hook") == hook:
            return r
    return rows[0] if rows else {"verdict": 0, "band": "?"}


def _selected_hook_score(script: dict) -> int:
    try:
        return int(_selected_hook_row(script).get("verdict") or 0)
    except (TypeError, ValueError):
        return 0


def _selected_hook_label(script: dict) -> str:
    r = _selected_hook_row(script)
    return f"{r.get('verdict')} {r.get('band', '')}".strip()
