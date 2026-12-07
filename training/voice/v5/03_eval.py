#!/usr/bin/env python3
"""v5 eval: holdout + the 3 comparison lines; score vs v4 ep3 and v3 ep4."""
import gc, glob, json, sys, time, unicodedata, re, difflib, shutil
from pathlib import Path
import numpy as np, soundfile as sf, torch, librosa

ROOT = Path(r"C:\ruta\youtube-automation-network")
DS = ROOT / "data" / "voice_dataset_v5"
OUT = ROOT / "docs" / "voz-v5" / "eval"; OUT.mkdir(parents=True, exist_ok=True)
CMP = ROOT / "docs" / "voz-v5" / "comparacion"; CMP.mkdir(parents=True, exist_ok=True)
HO = [json.loads(l) for l in open(DS / "eval_holdout.jsonl", encoding="utf-8")]
V3 = ROOT / "models" / "voice" / "owner-v3-06b-lr5e-6" / "checkpoint-epoch-4"
V4 = ROOT / "models" / "voice" / "owner-v4-06b-lr5e-6" / "checkpoint-epoch-3"
V3_CMP = ROOT / "docs" / "voz-v3" / "comparacion"
V4_CMP = ROOT / "docs" / "voz-v4" / "comparacion"
CMP_LINES = [
    ("1_pregunta_tumba_jade", "Una tumba con 15 piezas de jade, ¿te lo crees?"),
    ("2_pregunta_pantano", "¿Qué secreto guardaba el pantano escocés durante 200 años?"),
    ("3_exclamacion_date_prisa", "¡Date prisa y aprovecha las ofertas!"),
]

models = {"v3_lr5e-6_ep4": V3, "v4_lr5e-6_ep3": V4}
pats = sys.argv[1:] or [str(ROOT / "models/voice/owner-v5-*/checkpoint-epoch-*")]
for p in pats:
    for ck in sorted(glob.glob(p)):
        ck = Path(ck)
        if (ck / "model.safetensors").exists():
            models[f"{ck.parent.name.replace('owner-', '')}_ep{ck.name.split('-')[-1]}"] = ck

def unload():
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

def gen_one(m, text, seed=1234):
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)
    wavs, sr = m.generate_custom_voice(text=text, speaker="owner", language="spanish",
                                       max_new_tokens=max(200, min(1200, len(text)*4)),
                                       non_streaming_mode=True)
    return np.asarray(wavs[0], dtype=np.float32).squeeze(), sr

gen = {}
for mid, path in models.items():
    d = OUT / mid; d.mkdir(exist_ok=True)
    todo_ho = [(n, h) for n, h in enumerate(HO) if not (d / f"ho_{n:02d}.wav").exists()]
    todo_cmp = [c for c in CMP_LINES if not (d / f"cmp_{c[0]}.wav").exists()]
    if todo_ho or todo_cmp:
        from qwen_tts import Qwen3TTSModel
        print("LOAD", mid, flush=True)
        m = Qwen3TTSModel.from_pretrained(str(path), device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa")
        for n, h in todo_ho:
            x, sr = gen_one(m, h["text"])
            sf.write(d / f"ho_{n:02d}.wav", x, sr, subtype="PCM_16")
        for cid, text in todo_cmp:
            x, sr = gen_one(m, text)
            sf.write(d / f"cmp_{cid}.wav", x, sr, subtype="PCM_16")
        del m; unload()
    gen[mid] = [d / f"ho_{n:02d}.wav" for n in range(len(HO))]

gen = {"GT_real": [Path(h["audio"]) for h in HO], **gen}

import whisper
asr = whisper.load_model("large-v3-turbo", device="cuda")
res = {mid: [] for mid in gen}

def norm(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9ñü\s]", " ", s)

for mid, files in gen.items():
    for h, f in zip(HO, files):
        x, sr = sf.read(f, dtype="float32")
        x16 = librosa.resample(x, orig_sr=sr, target_sr=16000) if sr != 16000 else x
        heard = (asr.transcribe(x16, language="es", fp16=True, condition_on_previous_text=False, temperature=0.0).get("text") or "").strip()
        et, ht = norm(h["text"]).split(), norm(heard).split()
        cov = (sum(1 for t in et if t in set(ht)) / len(et)) if et else 0
        simt = difflib.SequenceMatcher(None, et, ht, autojunk=False).ratio() if et else 1
        res[mid].append({"file": str(f), "kind": h["kind"], "src": h.get("src"), "text": h["text"], "heard": heard,
                         "asr": round(max(cov, simt), 4), "qa_ok": max(cov, simt) >= 0.86,
                         "dur": round(len(x)/sr, 2)})
        print(mid, "ho", res[mid][-1]["asr"], heard[:70], flush=True)
del asr; unload()

from resemblyzer import VoiceEncoder, preprocess_wav
enc = VoiceEncoder(device="cuda")
real = sorted(glob.glob(str(ROOT / "data/voice_dataset/segments_v2/*.wav")))[:80]
rm = np.mean([enc.embed_utterance(preprocess_wav(p)) for p in real], 0); rm /= np.linalg.norm(rm)
train_wavs = sorted((DS / "segments").glob("v5_*.wav"))[:150]
tm = np.mean([enc.embed_utterance(preprocess_wav(str(p))) for p in train_wavs], 0); tm /= np.linalg.norm(tm)
gte = [enc.embed_utterance(preprocess_wav(str(f))) for f in gen["GT_real"]]
for mid, files in gen.items():
    for r, f, g in zip(res[mid], files, gte):
        e = enc.embed_utterance(preprocess_wav(str(f)))
        r["sim_real"] = float(e @ rm / (np.linalg.norm(e)+1e-9))
        r["sim_v5bank"] = float(e @ tm / (np.linalg.norm(e)+1e-9))
        r["sim_gt"] = float(e @ g / ((np.linalg.norm(e)*np.linalg.norm(g))+1e-9))

def f0_feats(f):
    x, sr = sf.read(f, dtype="float32")
    if sr != 24000:
        x = librosa.resample(x, orig_sr=sr, target_sr=24000); sr = 24000
    f0, vf, _ = librosa.pyin(x, fmin=60, fmax=400, sr=sr, frame_length=1024, hop_length=256)
    v = ~np.isnan(f0)
    if v.sum() < 20: return None
    st = 12 * np.log2(f0[v] / np.median(f0[v]))
    n = len(st); tail = st[int(n*0.85):]; body = st[int(n*0.2):int(n*0.7)]
    return {"f0_std": float(np.std(st)), "f0_range": float(np.percentile(st,95)-np.percentile(st,5)),
            "end_rise": float(np.median(tail)-np.median(body)), "f0_med_hz": float(np.median(f0[v]))}

for mid, files in gen.items():
    for r, f in zip(res[mid], files):
        r.update(f0_feats(str(f)) or {})

cmp_items = []
for cid, text in CMP_LINES:
    paths = {
        "GT_elevenlabs": V3_CMP / f"{cid}_A_elevenlabs_original.wav",
        "v3_lr5e-6_ep4": V4_CMP / f"{cid}_C_v3_nueva.wav" if (V4_CMP / f"{cid}_C_v3_nueva.wav").exists() else V3_CMP / f"{cid}_C_v3_nueva.wav",
        "v4_lr5e-6_ep3": V4_CMP / f"{cid}_D_v4_nueva.wav",
    }
    for mid in list(models):
        paths[mid] = OUT / mid / f"cmp_{cid}.wav"
    seen = set()
    for mid, p in paths.items():
        if not p.exists() or mid in seen:
            continue
        seen.add(mid)
        x, sr = sf.read(p, dtype="float32")
        feats = f0_feats(str(p)) or {}
        e = enc.embed_utterance(preprocess_wav(str(p)))
        cmp_items.append({"model": mid, "id": cid, "text": text, "path": str(p),
                          "sim_real": float(e @ rm / (np.linalg.norm(e)+1e-9)),
                          "dur": round(len(x)/sr, 2), **feats})

def mean(xs):
    xs = [x for x in xs if x is not None]
    return round(float(np.mean(xs)), 4) if xs else None

summary = []
for mid, rs in res.items():
    q = [r for r in rs if r["kind"]=="q"]; e = [r for r in rs if r["kind"]=="e"]
    summary.append({
        "model": mid, "asr_mean": mean([r["asr"] for r in rs]),
        "qa_fail": sum(not r["qa_ok"] for r in rs),
        "sim_gt": mean([r["sim_gt"] for r in rs]),
        "sim_real": mean([r["sim_real"] for r in rs]),
        "q_end_rise_st": mean([r.get("end_rise") for r in q]),
        "q_rising_frac": round(float(np.mean([r.get("end_rise", -9)>1.0 for r in q])), 2) if q else None,
        "excl_f0_std": mean([r.get("f0_std") for r in e]),
        "excl_range": mean([r.get("f0_range") for r in e]),
        "all_f0_std": mean([r.get("f0_std") for r in rs]),
        "runaway": sum(r["dur"]>20 for r in rs),
    })

gt_f0 = next((s["all_f0_std"] for s in summary if s["model"]=="GT_real"), 4.0)
gt_ex = next((s["excl_f0_std"] for s in summary if s["model"]=="GT_real"), 4.0)
v5s = [s for s in summary if s["model"].startswith("v5")]
def score(s):
    asr = s["asr_mean"] or 0
    sim = s["sim_gt"] or 0
    f0pen = abs((s["all_f0_std"] or 0) - (gt_f0 or 0))
    expen = abs((s["excl_f0_std"] or 0) - (gt_ex or 0))
    return (int(asr >= 0.95), int((s["qa_fail"] or 9) <= 2), sim, -expen, -f0pen, asr)
v5s_sorted = sorted(v5s, key=score, reverse=True)
best = v5s_sorted[0]["model"] if v5s_sorted else None

json.dump({"models": {k: str(v) for k,v in models.items()}, "best": best, "summary": summary,
           "items": res, "comparison_lines": cmp_items},
          open(OUT / "eval_v5.json", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
for s in summary:
    print(json.dumps(s), flush=True)
print("BEST", best, flush=True)

if best:
    for cid, text in CMP_LINES:
        src_v5 = OUT / best / f"cmp_{cid}.wav"
        if src_v5.exists():
            shutil.copy2(src_v5, CMP / f"{cid}_E_v5_nueva.wav")
        for lab, src in (
            ("A_elevenlabs_original", V3_CMP / f"{cid}_A_elevenlabs_original.wav"),
            ("C_v3_nueva", V4_CMP / f"{cid}_C_v3_nueva.wav" if (V4_CMP / f"{cid}_C_v3_nueva.wav").exists() else V3_CMP / f"{cid}_C_v3_nueva.wav"),
            ("D_v4_nueva", V4_CMP / f"{cid}_D_v4_nueva.wav"),
        ):
            if src.exists():
                shutil.copy2(src, CMP / f"{cid}_{lab}.wav")
print("EVAL_V5_DONE", flush=True)
