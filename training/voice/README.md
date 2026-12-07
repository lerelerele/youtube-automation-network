# Entrenar la fábrica con tu voz

Ajusta el modelo abierto **Qwen3-TTS 0.6B** (Apache-2.0) a tu voz. Una vez entrenado, la fábrica narra con tu voz en tu PC, sin pagar por carácter.

## Qué necesitas

- Unos **30-60 minutos de audio tuyo**, hablando con naturalidad, sin música ni eco. Mejor varias grabaciones de días distintos.
- GPU NVIDIA con **16 GB** o más. El entrenamiento dura unas horas.
- Un entorno aparte para entrenar (`.venv-voicetrain`) y el repositorio oficial de Qwen3-TTS clonado en `training/voice/Qwen3-TTS`.

## Pasos

1. **Graba y guarda** tus audios en `data/voice_raw/`.
2. **Referencia corta** para clonar al vuelo mientras entrenas: `python -m yan voice-prep -c mi-canal data\voice_raw\*.wav`.
3. **Dataset**: `v5/01_listen.py` convierte a 24 kHz y transcribe con Whisper, `v5/02_build.py` corta en frases y genera el `train_with_codes.jsonl`. Ajusta antes las rutas y nombres de archivo del principio de cada script.
4. **Entrenamiento**: `v5/run_v5.ps1`. La receta que mejor ha funcionado es lr 5e-6, 6 épocas, batch 2. Antes de lanzarlo, pon tus rutas en `$root` y `$init`.
5. **Evaluación**: `v5/03_eval.py` genera frases de prueba y mide con Whisper si se entienden. Escúchalas: el número no lo dice todo.
6. **Úsala**: copia el modelo a `models/voice/<nombre>` y en `channel.toml`:
   ```toml
   [voice]
   engines = ["owner_voice", "elevenlabs", "kokoro"]
   owner_voice_model = "models/voice/<nombre>"
   owner_voice_speaker = "owner"
   require_owner_voice = true
   ```

Cada frase de cada vídeo se comprueba con Whisper. Si tu voz entrenada no se entiende en alguna, la fábrica la repite y, si sigue mal, deja el vídeo retenido para que lo escuches.

> Estos scripts son los que se usaron para entrenar la voz original del proyecto: funcionan, pero no están pensados como herramienta para cualquiera. Revisa las rutas antes de lanzarlos.
