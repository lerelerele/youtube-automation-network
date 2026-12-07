"""Prueba de humo en GPU (ejecutar con el python de .venv-voicetrain). No sube nada, no toca la fabrica.

    .venv-voicetrain\\Scripts\\python.exe scripts\\replica\\prueba_gpu.py --ref data\\replica\\ref.wav --out data\\replica

1. CUDA: nombre de la grafica, VRAM, una multiplicacion bf16.
2. Qwen3-TTS 0.6B Base clona la voz de --ref (Kokoro) y dice una frase en espanol.
3. Whisper large-v3-turbo la transcribe; debe coincidir >= 0.80 con el texto.
Codigo de salida 0 = todo bien.
"""
import argparse
import difflib
import re
import sys
import time
import unicodedata
from pathlib import Path

FRASE = "La fábrica de vídeos ya funciona en este ordenador con la tarjeta gráfica."


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--out", default="data/replica")
    ap.add_argument("--device", default="cuda", choices=("cuda", "cpu"))
    a = ap.parse_args()
    import numpy as np
    import soundfile as sf
    import torch

    dev = a.device
    if dev == "cuda":
        if not torch.cuda.is_available():
            print("FALLO: torch no ve la GPU (driver NVIDIA >= 570 y torch +cu128)")
            return 2
        p = torch.cuda.get_device_properties(0)
        print(f"GPU: {p.name}  VRAM {p.total_memory / 2**30:.1f} GiB  capacidad sm_{p.major}{p.minor}  torch {torch.__version__}")
        x = torch.randn(2048, 2048, device="cuda", dtype=torch.bfloat16)
        torch.cuda.synchronize(); t = time.time(); (x @ x).sum().item(); torch.cuda.synchronize()
        print(f"matmul bf16 ok ({(time.time() - t) * 1000:.0f} ms)")

    from qwen_tts import Qwen3TTSModel
    kw = {"device_map": "cuda:0", "dtype": torch.bfloat16} if dev == "cuda" else {"device_map": "cpu"}
    t = time.time()
    model = Qwen3TTSModel.from_pretrained("Qwen/Qwen3-TTS-12Hz-0.6B-Base", **kw)
    print(f"Qwen3-TTS 0.6B cargado en {time.time() - t:.0f} s")
    ref_txt = Path(a.ref).with_suffix(".txt")
    prompt = model.create_voice_clone_prompt(ref_audio=a.ref, ref_text=ref_txt.read_text(encoding="utf-8").strip()
                                             if ref_txt.exists() else None, x_vector_only_mode=not ref_txt.exists())
    torch.manual_seed(1234)
    t = time.time()
    wavs, sr = model.generate_voice_clone(text=FRASE, language="Spanish", voice_clone_prompt=prompt)
    wav = np.asarray(wavs[0] if not hasattr(wavs[0], "cpu") else wavs[0].float().cpu().numpy(), dtype=np.float32).squeeze()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    sf.write(out / "prueba_gpu.wav", wav, sr)
    print(f"audio: {out / 'prueba_gpu.wav'}  {len(wav) / sr:.1f} s en {time.time() - t:.0f} s")
    del model
    if dev == "cuda":
        torch.cuda.empty_cache()

    from transformers import pipeline
    asr = pipeline("automatic-speech-recognition", model="openai/whisper-large-v3-turbo",
                   device=0 if dev == "cuda" else -1, dtype=torch.float16 if dev == "cuda" else torch.float32)
    import librosa
    y16 = librosa.resample(wav, orig_sr=sr, target_sr=16000)
    heard = asr({"raw": y16, "sampling_rate": 16000}, generate_kwargs={"language": "es", "task": "transcribe"})["text"]
    score = difflib.SequenceMatcher(None, norm(FRASE), norm(heard)).ratio()
    print(f"Whisper oye: {heard.strip()!r}  coincidencia {score:.2f}")
    if score < 0.80:
        print("FALLO: la frase no se entiende bien")
        return 1
    print("PRUEBA GPU OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
