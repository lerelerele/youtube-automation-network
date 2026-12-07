#!/usr/bin/env python3
"""Convert the two new real recordings to 24 kHz and transcribe them."""
import json, subprocess, time
from pathlib import Path
import numpy as np

ROOT = Path(r"C:\ruta\youtube-automation-network")
FFMPEG = r"C:\Users\TU_USUARIO\ffmpeg\bin\ffmpeg.exe"
OUT = ROOT / "data" / "voice_dataset_v5"
WAV = OUT / "wav"; WAV.mkdir(parents=True, exist_ok=True)
SRC = [
    ("28m58", ROOT / "data" / "voice_raw" / "mi_voz_28m58.wav"),
    ("28m50", ROOT / "data" / "voice_raw" / "mi_voz_28m50.wav"),
]

def convert(src, dst):
    if dst.exists() and dst.stat().st_size > 1000:
        print("exists", dst, flush=True); return
    r = subprocess.run([FFMPEG, "-y", "-i", str(src), "-ac", "1", "-ar", "24000", "-sample_fmt", "s16", str(dst)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(r.stderr[-2000:])
    print("converted", dst, dst.stat().st_size, flush=True)

for name, src in SRC:
    convert(src, WAV / f"{name}_24k.wav")

import whisper, soundfile as sf
model = whisper.load_model("large-v3-turbo", device="cuda")
report = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "files": {}}

for name, src in SRC:
    wav = WAV / f"{name}_24k.wav"
    x, sr = sf.read(str(wav), dtype="float32")
    if x.ndim > 1: x = x.mean(1)
    dur = len(x) / sr
    rms = float(np.sqrt(np.mean(x**2) + 1e-12))
    peak = float(np.max(np.abs(x)))
    clip = float(np.mean(np.abs(x) >= 0.99))
    print(f"TRANSCRIBE {name} {dur/60:.2f} min peak={peak:.3f} clip={clip:.5f} rms_db={20*np.log10(rms+1e-12):.1f}", flush=True)
    t0 = time.time()
    r = model.transcribe(str(wav), language="es", task="transcribe", fp16=True,
                         condition_on_previous_text=False, temperature=0.0, word_timestamps=True, verbose=False)
    text = (r.get("text") or "").strip()
    segs = []
    for s in r.get("segments") or []:
        t = (s.get("text") or "").strip()
        segs.append({
            "start": round(float(s["start"]), 2), "end": round(float(s["end"]), 2),
            "text": t, "avg_logprob": round(float(s.get("avg_logprob", 0)), 3),
            "no_speech_prob": round(float(s.get("no_speech_prob", 0)), 3),
        })
    low = [s for s in segs if s["avg_logprob"] < -0.8 or s["no_speech_prob"] > 0.5]
    (OUT / f"transcript_{name}.txt").write_text(text, encoding="utf-8")
    json.dump({"duration_s": dur, "segments": segs}, open(OUT / f"transcript_{name}.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    info = {
        "src": str(src), "wav": str(wav), "duration_s": round(dur, 2), "duration_min": round(dur/60, 2),
        "peak": round(peak, 4), "clip_frac": round(clip, 5), "rms_db": round(20*np.log10(rms+1e-12), 2),
        "n_whisper_segments": len(segs), "questions": text.count("?"), "exclamations": text.count("!"),
        "q_marks": text.count("¿"), "e_marks": text.count("¡"),
        "low_conf_segments": len(low), "transcribe_seconds": round(time.time()-t0, 1),
        "text_chars": len(text), "text_preview": text[:1200], "text_end": text[-700:],
    }
    report["files"][name] = info
    print(json.dumps({k: v for k, v in info.items() if k not in ("text_preview", "text_end")}, ensure_ascii=False), flush=True)
    print("--- PREVIEW ---", flush=True); print(text[:1800], flush=True)
    print("--- END ---", flush=True); print(text[-900:], flush=True)

report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
json.dump(report, open(OUT / "listen_report.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("LISTEN_DONE", flush=True)
