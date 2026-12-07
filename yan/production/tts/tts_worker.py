"""Runs inside a TTS virtualenv (torch + qwen-tts, or torch + chatterbox-tts).
Usage: python tts_worker.py jobs.json

For every line: synthesise -> trim silence -> (optional) loudness normalise -> (optional) listen to
the result with Whisper and compare it with the text that should have been said. If the match is
below the threshold (or a number/keyword is mispronounced), try again with another seed and keep
the best take, flagging lines that still fail after max_attempts. Word timestamps from Whisper are
returned for exact captions.
"""
import importlib.util
import json
import os
import sys
import traceback

# This file sits next to our own modules. Run as a script, Python would put this folder first on sys.path
# and `import chatterbox` could load a local file instead of the installed package. Drop that entry.
_here = os.path.dirname(os.path.abspath(__file__))
sys.path = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != _here]

import numpy as np  # noqa: E402

LANG_NAME = {"es": "Spanish", "en": "English", "pt": "Portuguese", "de": "German", "it": "Italian", "zh": "Chinese",
             "fr": "French", "ja": "Japanese", "ko": "Korean", "ru": "Russian"}


def load_normalizer(path):
    spec = importlib.util.spec_from_file_location("yan_normalize", path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def trim(x, sr, thresh=0.01, pad=0.04):
    idx = np.where(np.abs(x) > thresh)[0]
    if len(idx) == 0:
        return x
    p = int(pad * sr)
    return x[max(0, idx[0] - p): min(len(x), idx[-1] + p)]


def to_numpy(wav):
    if hasattr(wav, "detach"):
        wav = wav.detach().cpu().float().numpy()
    wav = np.asarray(wav, dtype=np.float32)
    return wav.reshape(-1) if wav.ndim > 1 else wav


def normalize_loudness(wav, sr, target_lufs=-16.0, peak_dbfs=-1.0):
    """Normalize speech loudness to target LUFS and cap peaks at peak_dbfs (-1 dBFS)."""
    wav = np.asarray(wav, dtype=np.float32)
    if len(wav) == 0 or float(np.abs(wav).max()) < 1e-6:
        return wav
    lufs = None
    try:
        import pyloudnorm as pyln
        dur = len(wav) / float(sr)
        if dur >= 0.45:
            lufs = float(pyln.Meter(sr).integrated_loudness(wav.astype(np.float64)))
        elif dur >= 0.12:
            lufs = float(pyln.Meter(sr, block_size=min(0.4, max(0.1, dur * 0.8))).integrated_loudness(wav.astype(np.float64)))
    except Exception:
        lufs = None
    if lufs is None or not np.isfinite(lufs) or lufs < -60.0:
        rms = float(np.sqrt(np.mean(wav.astype(np.float64) ** 2)))
        if rms > 1e-6:
            lufs = 20.0 * float(np.log10(rms)) - 0.691
        else:
            return wav
    gain_db = min(24.0, float(target_lufs) - float(lufs))
    out = wav * np.float32(10.0 ** (gain_db / 20.0))
    limit = float(10.0 ** (float(peak_dbfs) / 20.0))
    peak = float(np.abs(out).max())
    if peak > limit:
        knee = limit * 0.8
        head = limit - knee
        mag = np.abs(out)
        over = mag > knee
        if np.any(over):
            excess = (mag[over] - knee) / head
            compressed = knee + head * np.tanh(excess)
            out = out.copy()
            out[over] = np.sign(out[over]) * compressed.astype(np.float32)
        out = np.clip(out, -limit, limit)
    return out.astype(np.float32)


def backend_owner_voice(jobs, device):
    import torch
    from qwen_tts import Qwen3TTSModel
    kw = {"device_map": "cuda:0", "dtype": torch.bfloat16, "attn_implementation": "sdpa"} if device == "cuda" else {"device_map": "cpu"}
    try:
        model = Qwen3TTSModel.from_pretrained(jobs["owner_voice_model"], **kw)
    except TypeError:
        kw.pop("attn_implementation", None)
        model = Qwen3TTSModel.from_pretrained(jobs["owner_voice_model"], **kw)
    speaker = jobs.get("owner_voice_speaker", "owner")
    lang = LANG_NAME.get(jobs["language"], "Auto")
    cap = int(jobs.get("owner_voice_max_new_tokens", 1200))

    def gen(text, attempt, item=None):
        seed = int(jobs.get("seed", 1234)) + attempt * 101
        torch.manual_seed(seed)
        if device == "cuda" and torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
        max_tok = max(200, min(cap, len(text) * 4))
        wavs, sr = model.generate_custom_voice(
            text=text,
            speaker=speaker,
            language=lang,
            max_new_tokens=max_tok,
            non_streaming_mode=True,
        )
        return to_numpy(wavs[0]), sr
    return gen


def backend_chatterbox(jobs, device):
    import torch
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS
    model = ChatterboxMultilingualTTS.from_pretrained(device=device)
    model.prepare_conditionals(jobs["reference_wav"], exaggeration=jobs["exaggeration"])
    extra = {k: jobs[k] for k in ("temperature", "repetition_penalty") if jobs.get(k) is not None}

    def gen(text, attempt, item=None):
        torch.manual_seed(int(jobs.get("seed", 1234)) + attempt * 101)
        # later attempts: steadier pacing, which is what fixes most slurred words
        cfg = max(0.25, jobs["cfg_weight"] - 0.1 * attempt)
        try:
            wav = model.generate(text, language_id=jobs["language"], exaggeration=jobs["exaggeration"], cfg_weight=cfg, **extra)
        except TypeError:
            wav = model.generate(text, language_id=jobs["language"], exaggeration=jobs["exaggeration"], cfg_weight=cfg)
        return to_numpy(wav), model.sr
    return gen


def backend_castellano(jobs, device):
    """Re-voice a Spanish-from-Spain base recording (item["source"], made by Kokoro) with the owner's
    timbre. Uses the S3Gen of the multilingual Chatterbox model that is already in the cache."""
    import torch
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS
    from chatterbox.vc import ChatterboxVC
    mtl = ChatterboxMultilingualTTS.from_pretrained(device=device)
    vc = ChatterboxVC(mtl.s3gen, device)
    vc.set_target_voice(jobs["reference_wav"])
    del mtl.t3                                # the text model is not needed here: free the GPU memory

    def gen(text, attempt, item=None):
        torch.manual_seed(int(jobs.get("seed", 1234)) + attempt * 101)
        wav = vc.generate(item["source"])
        return to_numpy(wav), vc.sr
    return gen


def backend_qwen(jobs, device, asr):
    import torch
    from qwen_tts import Qwen3TTSModel
    kw = {"device_map": "cuda:0", "dtype": torch.bfloat16} if device == "cuda" else {"device_map": "cpu"}
    model = Qwen3TTSModel.from_pretrained(jobs.get("qwen_model", "Qwen/Qwen3-TTS-12Hz-1.7B-Base"), **kw)
    ref_text = jobs.get("reference_text") or ""
    txt_path = os.path.splitext(jobs["reference_wav"])[0] + ".txt"
    if not ref_text and os.path.exists(txt_path):
        ref_text = open(txt_path, encoding="utf-8").read().strip()
    if not ref_text and asr is not None:  # transcribe the reference once and keep it next to the wav
        import soundfile as sf
        x, sr = sf.read(jobs["reference_wav"], dtype="float32")
        ref_text = asr(x if x.ndim == 1 else x.mean(axis=1), sr, jobs.get("reference_language", "es"))[0].strip()
        if ref_text:
            open(txt_path, "w", encoding="utf-8").write(ref_text)
    prompt = model.create_voice_clone_prompt(ref_audio=jobs["reference_wav"], ref_text=ref_text or None,
                                             x_vector_only_mode=not ref_text)
    lang = LANG_NAME.get(jobs["language"], "Auto")

    def gen(text, attempt, item=None):
        torch.manual_seed(int(jobs.get("seed", 1234)) + attempt * 101)
        wavs, sr = model.generate_voice_clone(text=text, language=lang, voice_clone_prompt=prompt)
        return to_numpy(wavs[0]), sr
    return gen


def _load_hf_asr(model_id, device):
    import torch
    from transformers import pipeline
    kw = dict(model=model_id, device=0 if device == "cuda" else -1)
    dt = torch.float16 if device == "cuda" else torch.float32
    pipe = None
    for extra in ({"dtype": dt, "model_kwargs": {"local_files_only": True}},
                  {"torch_dtype": dt, "model_kwargs": {"local_files_only": True}},
                  {"dtype": dt},
                  {"torch_dtype": dt}):
        try:
            pipe = pipeline("automatic-speech-recognition", **kw, **extra)
            break
        except TypeError:
            continue
        except Exception:
            if "model_kwargs" in extra:
                continue
            raise
    if pipe is None:
        pipe = pipeline("automatic-speech-recognition", **kw)

    def asr(x, sr, lang):
        if sr != 16000:
            x = np.interp(np.linspace(0, len(x) - 1, int(len(x) * 16000 / sr)), np.arange(len(x)), x).astype(np.float32)
        gk = {"language": LANG_NAME.get(lang, "english").lower(), "task": "transcribe"}
        try:
            r = pipe({"raw": x, "sampling_rate": 16000}, return_timestamps="word", generate_kwargs=gk)
            words = [{"w": c["text"].strip(), "start": float(c["timestamp"][0] or 0.0),
                      "end": float(c["timestamp"][1] if c["timestamp"][1] is not None else (c["timestamp"][0] or 0.0) + 0.2)}
                     for c in r.get("chunks", []) if c.get("text", "").strip()]
        except Exception:  # model without alignment heads: text only
            r = pipe({"raw": x, "sampling_rate": 16000}, generate_kwargs=gk)
            words = []
        return r["text"], words
    return asr


def _load_openai_whisper_asr(model_id, device):
    import whisper
    name = model_id.split("/")[-1].removeprefix("whisper-")
    wm = whisper.load_model(name, device=device)

    def asr(x, sr, lang):
        if sr != 16000:
            x = np.interp(np.linspace(0, len(x) - 1, int(len(x) * 16000 / sr)), np.arange(len(x)), x).astype(np.float32)
        res = wm.transcribe(x, language=lang, task="transcribe", word_timestamps=True, fp16=(device == "cuda"))
        words = [{"w": w["word"].strip(), "start": float(w["start"]), "end": float(w["end"])}
                 for seg in res.get("segments", []) for w in seg.get("words", []) if w.get("word", "").strip()]
        return res.get("text", ""), words
    return asr


def load_asr(model_id, device):
    if "/" in model_id:
        try:
            return _load_hf_asr(model_id, device)
        except Exception:
            pass
    try:
        return _load_openai_whisper_asr(model_id, device)
    except Exception:
        return _load_hf_asr(model_id, device)


def main(path):
    import soundfile as sf
    import torch
    jobs = json.load(open(path, encoding="utf-8"))
    device = jobs.get("device", "auto")
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    ver = jobs.get("verify") or {}
    norm = load_normalizer(jobs["normalize_py"]) if jobs.get("normalize_py") else None
    asr, asr_note = None, "disabled"
    if ver.get("enabled") and norm is not None:
        try:
            asr = load_asr(ver.get("model", "openai/whisper-large-v3-turbo"), device)
            asr_note = "ok"
        except Exception as e:
            asr_note = f"unavailable: {type(e).__name__}: {e}"[:300]
    gen = {
        "owner_voice": lambda: backend_owner_voice(jobs, device),
        "qwen": lambda: backend_qwen(jobs, device, asr),
        "castellano": lambda: backend_castellano(jobs, device),
    }.get(jobs["engine"], lambda: backend_chatterbox(jobs, device))()
    lang, lex = jobs["language"], jobs.get("lexicon") or {}
    thr, tries = float(ver.get("threshold", 0.86)), int(ver.get("max_attempts", 3)) if asr else 1
    ln_cfg = jobs.get("loudnorm")
    results = []
    for it in jobs["items"]:
        best = None
        exp_words = max(1, len(it.get("text", "").split()))
        max_dur = max(10.0, exp_words * 1.15 + 3.0)
        for attempt in range(tries):
            wav, sr = gen(it["text"], attempt, it)
            wav = trim(wav, sr)
            if ln_cfg:
                wav = normalize_loudness(
                    wav, sr,
                    target_lufs=float(ln_cfg.get("target_lufs", -16.0)),
                    peak_dbfs=float(ln_cfg.get("peak_dbfs", -1.0)),
                )
            dur = len(wav) / float(sr)
            take = {"wav": wav, "sr": sr, "attempt": attempt + 1, "score": None, "heard": None,
                    "words": [], "qa_ok": True, "qa_reason": None}
            if dur > max_dur:
                take["qa_ok"] = False
                take["qa_reason"] = f"duration runaway ({dur:.1f}s > {max_dur:.1f}s)"
            if asr is not None:
                try:
                    heard, words = asr(wav, sr, lang)
                    if hasattr(norm, "qa_check"):
                        qa_ok, score, qa_reason = norm.qa_check(it.get("display", it["text"]), it["text"], heard, lang, lex, thr)
                    else:
                        h = norm.comparable(heard, lang, lex)
                        score = round(float(max(
                            norm.similarity(norm.comparable(it.get("display", it["text"]), lang, lex), h),
                            norm.similarity(norm.comparable(it["text"], lang, {}), h))), 3)
                        qa_ok = score >= thr
                        qa_reason = None if qa_ok else f"similarity {score:.3f} < {thr}"
                    if not take["qa_ok"] and qa_ok:
                        qa_ok = False
                        qa_reason = take["qa_reason"]
                    take.update(score=score, heard=heard.strip(), words=words, qa_ok=qa_ok, qa_reason=qa_reason)
                except Exception as e:
                    asr_note = f"failed: {type(e).__name__}: {e}"[:300]
            if best is None or (take["qa_ok"], take["score"] or 0.0) > (best["qa_ok"], best["score"] or 0.0):
                best = take
            if take["qa_ok"] and (take["score"] is None or take["score"] >= thr):
                break
        sf.write(it["out"], best["wav"], best["sr"], subtype="PCM_16")
        flagged = not best["qa_ok"]
        entry = {"out": it["out"], "attempts": attempt + 1, "kept_attempt": best["attempt"],
                 "score": best["score"], "heard": best["heard"], "words": best["words"],
                 "seconds": round(len(best["wav"]) / best["sr"], 3), "flagged": flagged,
                 "qa_ok": bool(best["qa_ok"]), "qa_reason": best.get("qa_reason")}
        if flagged and best["qa_reason"]:
            entry["flag_reason"] = best["qa_reason"]
        results.append(entry)
        tag = f"FLAGGED({best['qa_reason']})" if flagged else "ok"
        print(tag, it["out"], best["score"], flush=True)
    json.dump({"asr": asr_note, "device": device, "items": results}, open(jobs["results"], "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)


def full_speed():
    """Same as yan.winenv.full_speed: the real python here is a grandchild of the factory (the venv launcher is in between)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        s = (ctypes.c_ulong * 3)(1, 1, 0)
        k.SetProcessInformation(ctypes.c_void_p(k.GetCurrentProcess()), 4, ctypes.byref(s), ctypes.sizeof(s))
    except Exception:
        pass


if __name__ == "__main__":
    full_speed()
    try:
        main(sys.argv[1])
    except Exception:
        traceback.print_exc()
        sys.exit(1)
