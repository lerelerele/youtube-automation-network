#!/usr/bin/env python3
"""Build data/voice_dataset_v5 from all four real recordings.

Same pipeline as v4. Holdout includes ! and ? lines from the NEW recordings
(28m58, 28m50); those holdout lines are never written to train.
If the new material is expressive, !/? train lines are duplicated once (2x).
"""
import json, random, shutil, sys
from collections import Counter
from pathlib import Path
import librosa, numpy as np, pyloudnorm as pyln, soundfile as sf, torch

ROOT = Path(r"C:\ruta\youtube-automation-network")
OUT = ROOT / "data" / "voice_dataset_v5"
SEG = OUT / "segments"; SEG.mkdir(exist_ok=True)
HO = OUT / "holdout"; HO.mkdir(exist_ok=True)
WAVS = {
    "30m": OUT / "wav" / "30m_24k.wav",
    "50m": OUT / "wav" / "50m_24k.wav",
    "28m58": OUT / "wav" / "28m58_24k.wav",
    "28m50": OUT / "wav" / "28m50_24k.wav",
}
NEW = {"28m58", "28m50"}
SR = 24000
sys.path.insert(0, str(ROOT / "training" / "voice"))
import prepare_dataset as prep

def load(path):
    x, sr = sf.read(str(path), dtype="float32")
    if x.ndim > 1: x = x.mean(1)
    if sr != SR: x = librosa.resample(x, orig_sr=sr, target_sr=SR)
    return x

meter = pyln.Meter(SR)
PEAK = 10 ** (-1 / 20)

def normalize(x):
    l = meter.integrated_loudness(x)
    y = pyln.normalize.loudness(x, l, -16.0) if np.isfinite(l) else x.copy()
    p = np.max(np.abs(y)) if y.size else 0
    if p > PEAK: y = y * (PEAK / p)
    return y.astype(np.float32)

def kind(t):
    if "?" in t or "¿" in t: return "q"
    if "!" in t or "¡" in t: return "e"
    return "s"

print("segmenting...", flush=True)
raw = []
for src, path in WAVS.items():
    if not path.exists():
        raise SystemExit(f"missing {path}")
    x = load(path)
    segs = prep.segments_from_pauses(x, sr=SR, min_s=3.0, max_s=12.0)
    print(f"  {src}: {len(x)/SR:.1f}s -> {len(segs)} raw segments", flush=True)
    for i, (a, b) in enumerate(segs):
        raw.append({"src": src, "i": i, "a": a, "b": b, "dur": (b-a)/SR, "audio_full": str(path)})

import whisper
asr = whisper.load_model("large-v3-turbo", device="cuda")
items, dropped = [], Counter()
tmp = OUT / "_tmp_seg"; tmp.mkdir(exist_ok=True)
for k, it in enumerate(raw):
    x = load(it["audio_full"])[it["a"]:it["b"]]
    if prep.peak_clip_frac(x) > 0.01:
        dropped["clipping"] += 1; continue
    if not (1.0 <= it["dur"] <= 20.0):
        dropped["duration"] += 1; continue
    p = tmp / f"{it['src']}_{it['i']:04d}.wav"
    sf.write(p, x, SR, subtype="PCM_16")
    r = asr.transcribe(str(p), language="es", fp16=True, temperature=0.0, condition_on_previous_text=False)
    text = prep.clean_text(r.get("text") or "")
    segs_w = r.get("segments") or []
    avg_lp = float(np.mean([s.get("avg_logprob", -10) for s in segs_w])) if segs_w else -10.0
    no_sp = float(np.mean([s.get("no_speech_prob", 1) for s in segs_w])) if segs_w else 1.0
    reason = prep.is_bad_text(text)
    if reason:
        dropped[reason] += 1; p.unlink(missing_ok=True); continue
    if avg_lp < -0.85 or no_sp > 0.55:
        dropped["whisper_conf"] += 1; p.unlink(missing_ok=True); continue
    it.update(text=text, avg_logprob=round(avg_lp, 3), no_speech_prob=round(no_sp, 3), tmp=str(p))
    items.append(it)
    if k % 50 == 0:
        print(f"  {k}/{len(raw)} kept={len(items)} dropped={dict(dropped)} last={text[:80]}", flush=True)

del asr; torch.cuda.empty_cache()
print("whisper kept", len(items), "dropped", dict(dropped), flush=True)

from resemblyzer import VoiceEncoder, preprocess_wav
enc = VoiceEncoder(device="cuda")
real = sorted((ROOT / "data" / "voice_dataset" / "segments_v2").glob("*.wav"))[:80]
rm = np.mean([enc.embed_utterance(preprocess_wav(str(p))) for p in real], 0)
rm = rm / (np.linalg.norm(rm) + 1e-9)
for it in items:
    e = enc.embed_utterance(preprocess_wav(it["tmp"]))
    it["sim_real"] = float(e @ rm / (np.linalg.norm(e) + 1e-9))
E = np.stack([enc.embed_utterance(preprocess_wav(it["tmp"])) for it in items])
gm = E.mean(0); gm = gm / (np.linalg.norm(gm) + 1e-9)
for k, it in enumerate(items):
    it["sim_group"] = float(E[k] @ gm)
sims = np.array([it["sim_real"] for it in items])
print("sim_real pct", np.round(np.percentile(sims, [0, 1, 5, 10, 50]), 3), "mean", round(float(sims.mean()), 3),
      "by_src", {s: round(float(np.mean([i["sim_real"] for i in items if i["src"]==s])), 3) for s in WAVS}, flush=True)

kept, rejected_spk = [], 0
for it in items:
    if it["sim_real"] < 0.78:
        dropped["speaker_outlier"] += 1; rejected_spk += 1
    else:
        kept.append(it)
items = kept
print("after speaker filter", len(items), "outliers", rejected_spk, flush=True)
print("kinds all", dict(Counter(kind(i["text"]) for i in items)),
      "new q/e", sum(kind(i["text"])=="q" and i["src"] in NEW for i in items),
      sum(kind(i["text"])=="e" and i["src"] in NEW for i in items), flush=True)

import difflib, re, unicodedata
def _norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9ñü\s]", " ", s)).strip()
def too_close(a, b, thr=0.90):
    na, nb = _norm(a).split(), _norm(b).split()
    if not na or not nb: return False
    return difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio() >= thr

random.seed(11)
ho, used = [], set()

def take(pred, n):
    pool = [i for i in items if pred(i) and i["avg_logprob"] >= -0.55 and 2.5 <= i["dur"] <= 11
            and (i["src"], i["i"]) not in used]
    pool.sort(key=lambda i: (i["src"], i["a"]))
    if not pool or n <= 0:
        return
    if len(pool) <= n:
        chosen = pool
    else:
        idxs = np.linspace(0, len(pool)-1, n, dtype=int)
        chosen = [pool[int(j)] for j in dict.fromkeys(idxs)]
    for i in chosen:
        if any(too_close(i["text"], h["text"]) for h in ho):
            continue
        ho.append(i); used.add((i["src"], i["i"]))

# Prefer NEW-file questions and exclamations in holdout; do not later put them in train
n_q_new = sum(kind(i["text"])=="q" and i["src"] in NEW for i in items)
n_e_new = sum(kind(i["text"])=="e" and i["src"] in NEW for i in items)
take(lambda i: kind(i["text"])=="q" and i["src"] in NEW, min(8, max(3, n_q_new // 3 if n_q_new >= 6 else min(6, n_q_new))))
take(lambda i: kind(i["text"])=="e" and i["src"] in NEW, min(8, max(3, n_e_new // 3 if n_e_new >= 6 else min(6, n_e_new))))
# if not enough new !/?, fill from older real recordings
take(lambda i: kind(i["text"])=="q", 8 - sum(kind(i["text"])=="q" for i in ho))
take(lambda i: kind(i["text"])=="e", 6 - sum(kind(i["text"])=="e" for i in ho))
# statements from each source to reach 24
for s in ("28m58", "28m50", "30m", "50m"):
    take(lambda i, s=s: kind(i["text"])=="s" and i["src"]==s, 3)
take(lambda i: True, 24 - len(ho))
hoids = {(i["src"], i["i"]) for i in ho}
train, n_near = [], 0
for i in items:
    if (i["src"], i["i"]) in hoids:
        continue
    if any(too_close(i["text"], h["text"]) for h in ho):
        n_near += 1
        dropped["near_holdout_dup"] += 1
        continue
    train.append(i)
print("removed near-duplicates of holdout from train:", n_near, flush=True)
print("holdout", len(ho), "q", sum(kind(i["text"])=="q" for i in ho), "e", sum(kind(i["text"])=="e" for i in ho),
      "from_new", sum(i["src"] in NEW for i in ho), flush=True)

# expressive ref from TRAIN, prefer new-file !/?
cands = [i for i in train if 6.5 <= i["dur"] <= 12 and i["avg_logprob"] >= -0.4]
if not cands:
    cands = [i for i in train if 5 <= i["dur"] <= 12]
for c in cands:
    x = load(c["tmp"])
    f0, vf, _ = librosa.pyin(x, fmin=60, fmax=400, sr=SR, frame_length=1024)
    f0v = f0[~np.isnan(f0)]
    c["f0_std_st"] = float(np.std(12 * np.log2(f0v / np.median(f0v)))) if f0v.size > 20 else 0.0
    c["is_expr"] = 1.5 if (kind(c["text"]) in "qe" and c["src"] in NEW) else (1.0 if kind(c["text"]) in "qe" else 0.0)
best = max(cands, key=lambda c: c["is_expr"] * 4 + c["sim_group"] * 8 + c["f0_std_st"])
ref = OUT / "ref_v5.wav"
sf.write(ref, normalize(load(best["tmp"])), SR, subtype="PCM_16")
(OUT / "ref_v5.txt").write_text(best["text"], encoding="utf-8")
print("REF", best["src"], best["text"], "dur", round(best["dur"],2), "f0", round(best["f0_std_st"],2), flush=True)

# write unique train wavs (no holdout)
train_rows = []
with open(OUT / "train_raw.jsonl", "w", encoding="utf-8") as f:
    for n, i in enumerate(train):
        dst = SEG / f"v5_{n:05d}.wav"
        sf.write(dst, normalize(load(i["tmp"])), SR, subtype="PCM_16")
        i["dst"] = str(dst)
        row = {"audio": str(dst), "text": i["text"], "ref_audio": str(ref), "src": i["src"], "kind": kind(i["text"])}
        f.write(json.dumps({"audio": str(dst), "text": i["text"], "ref_audio": str(ref)}, ensure_ascii=False) + "\n")
        train_rows.append((row, i))

# modest upweight of !/? if the NEW files clearly have them
n_e_new_train = sum(kind(i["text"])=="e" and i["src"] in NEW for i in train)
n_q_new_train = sum(kind(i["text"])=="q" and i["src"] in NEW for i in train)
upweight = n_e_new_train >= 8 or (n_e_new_train + n_q_new_train) >= 20
n_extra = 0
if upweight:
    with open(OUT / "train_raw.jsonl", "a", encoding="utf-8") as f:
        for row, i in train_rows:
            if kind(i["text"]) in "qe":
                f.write(json.dumps({"audio": row["audio"], "text": row["text"], "ref_audio": str(ref)}, ensure_ascii=False) + "\n")
                n_extra += 1
    print(f"UPWEIGHT 2x on {n_extra} q/e train lines (new-train e={n_e_new_train} q={n_q_new_train})", flush=True)
else:
    print(f"NO upweight (new-train e={n_e_new_train} q={n_q_new_train})", flush=True)

with open(OUT / "eval_holdout.jsonl", "w", encoding="utf-8") as f:
    for n, i in enumerate(ho):
        dst = HO / f"ho_{n:02d}_{kind(i['text'])}_{i['src']}.wav"
        sf.write(dst, normalize(load(i["tmp"])), SR, subtype="PCM_16")
        f.write(json.dumps({"audio": str(dst), "text": i["text"], "kind": kind(i["text"]),
                            "src": i["src"], "dur": i["dur"]}, ensure_ascii=False) + "\n")

for p in tmp.glob("*.wav"):
    p.unlink()
tmp.rmdir()

# leak check
ho_texts = {i["text"].strip() for i in ho}
train_texts = {i["text"].strip() for i in train}
leak = ho_texts & train_texts
print("holdout_text_leak", len(leak), flush=True)

st = {
    "sources": {k: str(v) for k, v in WAVS.items()},
    "dropped": dict(dropped),
    "train_unique_lines": len(train),
    "train_jsonl_lines": len(train) + n_extra,
    "upweight_qe": upweight, "upweight_extra": n_extra,
    "train_hours": round(sum(i["dur"] for i in train)/3600, 3),
    "train_minutes": round(sum(i["dur"] for i in train)/60, 2),
    "train_questions": sum(kind(i["text"])=="q" for i in train),
    "train_exclamations": sum(kind(i["text"])=="e" for i in train),
    "train_by_source": {s: sum(1 for i in train if i["src"]==s) for s in WAVS},
    "train_minutes_by_source": {s: round(sum(i["dur"] for i in train if i["src"]==s)/60, 2) for s in WAVS},
    "holdout_n": len(ho),
    "holdout_minutes": round(sum(i["dur"] for i in ho)/60, 2),
    "holdout": [{"src": i["src"], "kind": kind(i["text"]), "text": i["text"], "dur": i["dur"]} for i in ho],
    "ref": {"src": best["src"], "text": best["text"], "dur": best["dur"], "f0_std_semitones": best.get("f0_std_st")},
    "sim_real_min": float(min(i["sim_real"] for i in items)),
    "sim_real_mean": float(np.mean([i["sim_real"] for i in items])),
    "holdout_text_leak": len(leak),
}
json.dump(st, open(OUT / "prep_stats.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(json.dumps({k:v for k,v in st.items() if k!="holdout"}, ensure_ascii=False, indent=2), flush=True)
print("BUILD_DONE", flush=True)
