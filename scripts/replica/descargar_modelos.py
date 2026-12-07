"""Descarga los modelos ABIERTOS que usa la voz (ejecutar con el python de .venv-voicetrain).

    .venv-voicetrain\\Scripts\\python.exe scripts\\replica\\descargar_modelos.py [--sin-17b]

Todo va a la cache normal de Hugging Face (%USERPROFILE%\\.cache\\huggingface\\hub). No hace falta cuenta
ni token: son repos publicos. Revisiones fijadas = las que funcionan en el PC de referencia (28-11-2026).
"""
import argparse
import sys

from huggingface_hub import snapshot_download

MODELOS = [
    # (repo, revision, para que, ~GB)
    ("Qwen/Qwen3-TTS-12Hz-0.6B-Base", "5d83992436eae1d760afd27aff78a71d676296fc", "base para entrenar TU voz (owner_voice)", 2.5),
    ("Qwen/Qwen3-TTS-Tokenizer-12Hz", "7dd38ad4e9bad454aae9cd937d0cd577604fe229", "codigos de audio para el fine-tune", 0.7),
    ("openai/whisper-large-v3-turbo", "41f01f3fe87f28c78e2fbf8b568835947dd65ed9", "verificar cada frase (Whisper)", 1.6),
    ("Qwen/Qwen3-TTS-12Hz-1.7B-Base", "fd4b254389122332181a7c3db7f27e918eec64e3", "motor 'qwen': clonar voz con 10-20 s, sin entrenar", 4.5),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sin-17b", action="store_true", help="no bajar el 1.7B (motor 'qwen')")
    a = ap.parse_args()
    fallos = 0
    for repo, rev, para, gb in MODELOS:
        if a.sin_17b and "1.7B" in repo:
            continue
        print(f"-> {repo} ({para}, ~{gb} GB)", flush=True)
        try:
            p = snapshot_download(repo, revision=rev)
        except Exception as e:  # noqa: BLE001 - una revision retirada: se intenta la ultima
            print(f"   revision fijada no disponible ({e.__class__.__name__}); probando 'main'", flush=True)
            try:
                p = snapshot_download(repo)
            except Exception as e2:  # noqa: BLE001
                print(f"   FALLO: {e2}", flush=True)
                fallos += 1
                continue
        print(f"   ok: {p}", flush=True)
    return 1 if fallos else 0


if __name__ == "__main__":
    sys.exit(main())
