# Candados de dependencias

Generados el 03-12-2026 con `pip freeze` de cada entorno, **sin instalar ni actualizar** paquetes.

| Archivo | Entorno | Python |
|---|---|---|
| `main.lock.txt` | `.venv` (fábrica, CPU) | 3.12.10 |
| `qwen3tts.lock.txt` | `.venv-qwen3tts` | 3.12.10 |
| `tts.lock.txt` | `.venv-tts` (chatterbox) | 3.11.9 |
| `voicetrain.lock.txt` | `.venv-voicetrain` | 3.12.10 |

Las dependencias mínimas del venv principal están en `requirements.txt` y en `pyproject.toml`. Para reproducir un entorno: `pip install -r requirements/<nombre>.lock.txt`.

`faster-whisper` se importa de forma opcional en `yan/production/subtitles.py` y no formaba parte de `.venv` en el momento del freeze.
