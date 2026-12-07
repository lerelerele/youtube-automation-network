"""Build a clean voice reference for Chatterbox from long, raw recordings of the owner.

    python -m yan voice-prep -c tech-es "Entrenar voz 3 minutos.m4a" 30.m4a

1. Decode each file to mono 24 kHz, high-pass 70 Hz (rumble), no other processing.
2. Measure 50 ms frames: RMS level, a noise floor (10th percentile) and clipping.
3. Slide a 8.5-10 s window that starts and ends in a pause and score it: speech ratio (the first 6 s
   count double), SNR estimate, level steadiness, no clipping. Why 10 s: chatterbox-tts 0.1.7
   (mtl_tts.py) keeps only the first 10 s of the reference for the decoder (DEC_COND_LEN) and the
   first 6 s for the text-to-speech encoder (ENC_COND_LEN); anything longer is silently ignored.
4. Write the best window as voice/reference.wav (loudness -20 LUFS), the next ones as
   voice/candidates/*.wav to audition, and voice/voice_prep.json with every metric.
The tool never "improves" the voice with denoisers: the clone copies whatever it hears.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from .compose import ffmpeg_bin
from .tts.base import write_wav

SR = 24000
HOP = int(0.05 * SR)


def decode(path: Path) -> np.ndarray:
    r = subprocess.run([ffmpeg_bin(), "-v", "error", "-i", str(path), "-ac", "1", "-ar", str(SR),
                        "-af", "highpass=f=70", "-f", "f32le", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, dtype=np.float32).copy()


def frame_db(x: np.ndarray) -> np.ndarray:
    n = len(x) // HOP
    fr = x[: n * HOP].reshape(n, HOP)
    rms = np.sqrt((fr ** 2).mean(axis=1) + 1e-12)
    return 20 * np.log10(rms + 1e-9)


def candidates(x: np.ndarray, source: str, min_s=8.5, max_s=10.0, step_s=0.5) -> list[dict]:
    db = frame_db(x)
    floor = float(np.percentile(db, 10))
    speech = db > floor + 15
    peak = np.abs(x)
    fps = SR / HOP
    out = []
    pauses = np.where(~speech)[0]
    if len(pauses) == 0:
        return out
    for start_f in pauses[:: max(1, int(step_s * fps / 4))]:
        # end at the last pause frame inside [min_s, max_s]
        lo, hi = start_f + int(min_s * fps), start_f + int(max_s * fps)
        ends = pauses[(pauses >= lo) & (pauses <= hi)]
        if len(ends) == 0:
            continue
        end_f = int(ends[-1])
        seg = speech[start_f:end_f]
        sp = float(seg.mean())
        sp6 = float(speech[start_f:start_f + int(6 * fps)].mean())
        # longest gap (silence run) inside the window
        gap, run = 0, 0
        for s in seg:
            run = 0 if s else run + 1
            gap = max(gap, run)
        gap_s = gap / fps
        voiced = db[start_f:end_f][seg]
        if len(voiced) < 10:
            continue
        snr = float(np.median(voiced) - floor)
        steady = float(np.std(voiced))
        a, b = start_f * HOP, end_f * HOP
        clip = float((peak[a:b] > 0.985).mean())
        score = (20 * min(1, sp / 0.8) + 20 * min(1, sp6 / 0.85) + 30 * min(1, snr / 35) + 20 * max(0, 1 - steady / 12)
                 + 10 * (gap_s < 0.9) - 200 * (clip > 1e-4))
        out.append({"source": source, "start": round(a / SR, 2), "end": round(b / SR, 2),
                    "seconds": round((b - a) / SR, 2), "speech_ratio": round(sp, 2), "speech_ratio_first6s": round(sp6, 2), "snr_db": round(snr, 1),
                    "level_std_db": round(steady, 1), "longest_gap_s": round(gap_s, 2),
                    "clipping_ratio": clip, "score": round(score, 1)})
    return out


def _non_overlapping(cands, k):
    picked = []
    for c in sorted(cands, key=lambda c: -c["score"]):
        if all(c["source"] != p["source"] or c["end"] <= p["start"] or c["start"] >= p["end"] for p in picked):
            picked.append(c)
        if len(picked) == k:
            break
    return picked


def _loudnorm(src: Path, dst: Path):
    subprocess.run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(src), "-af", "loudnorm=I=-20:TP=-2:LRA=7",
                    "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(dst)], check=True)


def prepare(files: list[Path], voice_dir: Path, n_candidates: int = 5) -> dict:
    voice_dir.mkdir(parents=True, exist_ok=True)
    (voice_dir / "candidates").mkdir(exist_ok=True)
    audio, allc, stats = {}, [], []
    for f in files:
        x = decode(f)
        audio[f.name] = x
        db = frame_db(x)
        stats.append({"file": f.name, "seconds": round(len(x) / SR, 1),
                      "noise_floor_db": round(float(np.percentile(db, 10)), 1),
                      "speech_level_db": round(float(np.percentile(db, 90)), 1)})
        allc += candidates(x, f.name)
    best = _non_overlapping(allc, n_candidates)
    if not best:
        raise RuntimeError("no usable 8.5-10 s window found (too quiet, too noisy or no pauses)")
    for i, c in enumerate(best):
        x = audio[c["source"]][int(c["start"] * SR): int(c["end"] * SR)]
        raw = voice_dir / "candidates" / f"cand_{i + 1}.raw.wav"
        write_wav(raw, x, SR)
        out = voice_dir / "candidates" / f"cand_{i + 1}.wav"
        _loudnorm(raw, out)
        raw.unlink()
        c["file"] = str(out.name)
    ref = voice_dir / "reference.wav"
    ref.write_bytes((voice_dir / "candidates" / "cand_1.wav").read_bytes())
    report = {"inputs": stats, "rejected_for_clipping": sorted({c["source"] for c in allc if c["clipping_ratio"] > 1e-4}
                                                              - {c["source"] for c in allc if c["clipping_ratio"] <= 1e-4}), "chosen": best[0], "candidates": best,
              "note": "Listen to candidates/*.wav; copy the one that sounds most like you to reference.wav."}
    (voice_dir / "voice_prep.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report
