# -*- coding: utf-8 -*-
"""Prepare Qwen3-TTS official fine-tune JSONL from the 32-min owner recording.

CPU-friendly: energy+pause segmentation, Whisper large-v3-turbo on CPU by default
(so we do not steal the GPU from Claude's zero-shot job). Output matches
finetuning/README.md: {"audio","text","ref_audio"} per line.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import wave
from pathlib import Path

import numpy as np

SR = 24000


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        assert w.getnchannels() == 1 and w.getframerate() == SR
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    return x


def write_wav(path: Path, x: np.ndarray, sr: int = SR) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    y = np.clip(x, -1.0, 1.0)
    pcm = (y * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def frame_rms(x: np.ndarray, hop: int, win: int) -> np.ndarray:
    n = (len(x) - win) // hop + 1
    if n <= 0:
        return np.array([], dtype=np.float32)
    # stride
    out = np.empty(n, dtype=np.float32)
    for i in range(n):
        sl = x[i * hop : i * hop + win]
        out[i] = np.sqrt(np.mean(sl * sl) + 1e-12)
    return out


def segments_from_pauses(x: np.ndarray, sr: int = SR, min_s: float = 3.0, max_s: float = 12.0,
                         min_pause: float = 0.28, pad: float = 0.12) -> list[tuple[int, int]]:
    """Split on pauses using energy relative to a noise floor. Merge/cut into 3-12 s."""
    win, hop = int(0.03 * sr), int(0.01 * sr)
    rms = frame_rms(x, hop, win)
    db = 20 * np.log10(rms + 1e-12)
    floor = float(np.percentile(db, 15))
    # speech if clearly above floor; this recording is dense
    thr = max(floor + 12.0, -45.0)
    speech = db > thr
    # close 80ms holes
    close = max(1, int(0.08 * sr / hop))
    s2 = speech.copy()
    # dilate then erode slightly? just fill short gaps
    run = 0
    for i, v in enumerate(speech):
        if not v:
            run += 1
        else:
            if 0 < run <= close:
                s2[i - run : i] = True
            run = 0
    speech = s2

    # raw speech runs in samples
    raw = []
    i = 0
    n = len(speech)
    while i < n:
        if not speech[i]:
            i += 1
            continue
        j = i
        while j < n and speech[j]:
            j += 1
        a = max(0, int(i * hop - pad * sr))
        b = min(len(x), int(j * hop + win + pad * sr))
        raw.append((a, b))
        i = j

    # merge runs separated by short pauses
    merged = []
    for a, b in raw:
        if not merged:
            merged.append([a, b])
            continue
        if a - merged[-1][1] <= int(min_pause * sr) or (b - merged[-1][0]) / sr < min_s:
            # merge if pause short OR current piece would be too short alone
            # but don't exceed max too much if pause is real
            if a - merged[-1][1] <= int(0.45 * sr):
                merged[-1][1] = b
            else:
                merged.append([a, b])
        else:
            merged.append([a, b])

    # split long ones at the quietest 0.3s valley in the middle third
    final = []
    def split_long(a, b):
        dur = (b - a) / sr
        if dur <= max_s:
            if dur >= min_s:
                final.append((a, b))
            elif dur >= 2.0:
                final.append((a, b))  # keep slightly short; filter later if <2.5
            return
        # search split
        mid0 = a + int(0.35 * (b - a))
        mid1 = a + int(0.65 * (b - a))
        w = int(0.25 * sr)
        best, best_e = mid0, 1e9
        t = mid0
        while t + w < mid1:
            e = float(np.mean(x[t : t + w] ** 2))
            if e < best_e:
                best_e, best = e, t + w // 2
            t += int(0.05 * sr)
        split_long(a, best)
        split_long(best, b)

    for a, b in merged:
        split_long(a, b)

    # drop tiny
    out = [(a, b) for a, b in final if (b - a) / sr >= 2.4 and (b - a) / sr <= 13.5]
    return out


_KEEP = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ0-9]")


def clean_text(s: str) -> str:
    s = (s or "").strip()
    s = re.sub(r"\s+", " ", s)
    return s


def is_bad_text(s: str) -> str | None:
    if len(s) < 8:
        return "too_short_text"
    if not _KEEP.search(s):
        return "no_letters"
    # mostly non-spanish garbage / music lyrics in english maybe ok to drop if no accents and short?
    letters = sum(ch.isalpha() for ch in s)
    if letters / max(len(s), 1) < 0.35:
        return "low_letter_ratio"
    # repeated token
    toks = s.lower().split()
    if len(toks) >= 8 and len(set(toks)) <= 2:
        return "repetitive"
    return None


def peak_clip_frac(x: np.ndarray) -> float:
    return float(np.mean(np.abs(x) >= 0.99))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--whisper-model", default="large-v3-turbo")
    ap.add_argument("--holdout", type=int, default=10)
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args()

    wav_path = Path(args.wav)
    outdir = Path(args.outdir)
    segdir = outdir / "segments"
    segdir.mkdir(parents=True, exist_ok=True)
    x = read_wav(wav_path)
    segs = segments_from_pauses(x)
    print(f"audio {len(x)/SR:.1f}s  raw_segments={len(segs)}", flush=True)

    # pick ref: 9s window with high SNR, mid-recording
    win = int(9.0 * SR)
    hop = int(1.0 * SR)
    best, best_s = None, -1e9
    for start in range(int(60 * SR), min(len(x) - win, int((len(x)/SR - 60) * SR)), hop):
        sl = x[start : start + win]
        rms = float(np.sqrt(np.mean(sl ** 2) + 1e-12))
        peak = float(np.max(np.abs(sl)))
        if peak > 0.98:
            continue
        db = 20 * np.log10(rms + 1e-12)
        # prefer -20 to -12 RMS
        score = -abs(db + 16) - 5 * peak_clip_frac(sl)
        if score > best_s:
            best_s, best = score, start
    if best is None:
        best = int(0.4 * len(x))
    ref_path = outdir / "ref.wav"
    write_wav(ref_path, x[best : best + win])
    print(f"ref window {best/SR:.1f}-{best/SR+9:.1f}s -> {ref_path}", flush=True)

    import whisper
    print(f"loading whisper {args.whisper_model} on {args.device}", flush=True)
    model = whisper.load_model(args.whisper_model, device=args.device)

    rows = []
    dropped = []
    for i, (a, b) in enumerate(segs):
        sl = x[a:b]
        dur = len(sl) / SR
        if peak_clip_frac(sl) > 0.002:
            dropped.append({"i": i, "reason": "clipping", "dur": dur})
            continue
        path = segdir / f"utt_{i:04d}.wav"
        write_wav(path, sl)
        r = model.transcribe(str(path), language="es", fp16=False, temperature=0.0, condition_on_previous_text=False)
        text = clean_text(r.get("text") or "")
        segs_w = r.get("segments") or []
        avg_lp = float(np.mean([s.get("avg_logprob", -10) for s in segs_w])) if segs_w else -10.0
        no_speech = float(np.mean([s.get("no_speech_prob", 1) for s in segs_w])) if segs_w else 1.0
        reason = is_bad_text(text)
        if reason:
            dropped.append({"i": i, "reason": reason, "text": text, "dur": dur})
            path.unlink(missing_ok=True)
            continue
        if avg_lp < -0.85 or no_speech > 0.55:
            dropped.append({"i": i, "reason": f"whisper_conf lp={avg_lp:.2f} ns={no_speech:.2f}", "text": text, "dur": dur})
            path.unlink(missing_ok=True)
            continue
        rows.append({
            "audio": str(path.resolve()),
            "text": text,
            "ref_audio": str(ref_path.resolve()),
            "dur": round(dur, 3),
            "start": round(a / SR, 3),
            "end": round(b / SR, 3),
            "avg_logprob": round(avg_lp, 3),
            "no_speech_prob": round(no_speech, 3),
        })
        if (i + 1) % 10 == 0:
            print(f"  transcribed {i+1}/{len(segs)} kept={len(rows)} dropped={len(dropped)}", flush=True)

    rng = random.Random(args.seed)
    # hold out 10 reasonably long, diverse sentences
    cand = [r for r in rows if 4.5 <= r["dur"] <= 11.5 and len(r["text"].split()) >= 8]
    if len(cand) < args.holdout:
        cand = list(rows)
    cand_sorted = sorted(cand, key=lambda r: r["start"])
    # pick spread across the recording
    hold = []
    if cand_sorted:
        idxs = np.linspace(0, len(cand_sorted) - 1, num=min(args.holdout, len(cand_sorted)), dtype=int)
        seen = set()
        for i in idxs:
            if i not in seen:
                hold.append(cand_sorted[int(i)])
                seen.add(int(i))
        while len(hold) < args.holdout and len(hold) < len(cand_sorted):
            extra = rng.choice(cand_sorted)
            if extra not in hold:
                hold.append(extra)
    hold_set = {h["audio"] for h in hold}
    train = [r for r in rows if r["audio"] not in hold_set]

    def write_jsonl(path: Path, items, official=True):
        with path.open("w", encoding="utf-8") as f:
            for r in items:
                if official:
                    f.write(json.dumps({"audio": r["audio"], "text": r["text"], "ref_audio": r["ref_audio"]}, ensure_ascii=False) + "\n")
                else:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")

    write_jsonl(outdir / "train_raw.jsonl", train, True)
    write_jsonl(outdir / "eval_holdout.jsonl", hold, True)
    write_jsonl(outdir / "train_raw.meta.jsonl", train, False)
    write_jsonl(outdir / "eval_holdout.meta.jsonl", hold, False)
    stats = {
        "source_wav": str(wav_path),
        "source_seconds": round(len(x) / SR, 3),
        "raw_segments": len(segs),
        "kept": len(rows),
        "train": len(train),
        "holdout": len(hold),
        "train_minutes": round(sum(r["dur"] for r in train) / 60, 2),
        "holdout_minutes": round(sum(r["dur"] for r in hold) / 60, 2),
        "kept_minutes": round(sum(r["dur"] for r in rows) / 60, 2),
        "dropped": len(dropped),
        "drop_reasons": {},
        "ref_audio": str(ref_path.resolve()),
        "whisper_model": args.whisper_model,
        "device": args.device,
    }
    for d in dropped:
        stats["drop_reasons"][d["reason"].split()[0]] = stats["drop_reasons"].get(d["reason"].split()[0], 0) + 1
    (outdir / "prep_stats.json").write_text(json.dumps({"stats": stats, "dropped": dropped, "holdout_texts": [h["text"] for h in hold]}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(stats, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()