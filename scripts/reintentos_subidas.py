"""Vacía la cola de subidas a YouTube respetando el ritmo (04-12-2026). Tarea YAN-reintentos, cada 30 min desde las 09:05.

Respaldo del hilo de la fábrica: usa la misma cola, el mismo ritmo ([publish.pacing]) y la misma idempotencia
(marcador yan-<sha16> y bloqueo). Si no hay nada en cola, no hace nada. Sube en privado, como la fábrica.
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from yan.config import settings  # noqa: E402
from yan.publish import pacing  # noqa: E402

if __name__ == "__main__":
    res = pacing.drain(settings(), limit=1)
    line = json.dumps({"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "resultado": res or "nada en cola"}, ensure_ascii=False)
    d = ROOT / "data" / "backfill"
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "reintentos.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")
    if sys.stdout:
        print(line)