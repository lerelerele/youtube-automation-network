"""Crea una voz de referencia NEUTRA con Kokoro (CPU) para la prueba de GPU. No usa tu voz.

    .venv\\Scripts\\python.exe scripts\\replica\\ref_kokoro.py data\\replica\\ref.wav
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from yan.production.tts.kokoro import KokoroTTS  # noqa: E402

TEXTO = "Hola, esta es una voz de prueba para comprobar que la tarjeta gráfica funciona bien con el sistema."
out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "data/replica/ref.wav")
out.parent.mkdir(parents=True, exist_ok=True)
eng = KokoroTTS({"language": "es", "kokoro_dir": str(ROOT / "models/kokoro"), "speed": 1.0})
ok, why = eng.available()
if not ok:
    sys.exit("Kokoro no disponible: " + why)
c = eng.synth(TEXTO, out)
out.with_suffix(".txt").write_text(TEXTO, encoding="utf-8")
print(f"referencia: {out} ({c.duration:.1f} s)")
