"""Kokoro-82M through kokoro-onnx (Apache-2.0 weights, runs on CPU, no torch).

Model files (download once, ~330 MB) from the kokoro-onnx GitHub release `model-files-v1.0`:
  kokoro-v1.0.onnx, voices-v1.0.bin  ->  models/kokoro/
Languages: en-us, en-gb, es, fr-fr, it, pt-br, hi, ja, cmn. NOT German (use chatterbox).
Stock voices only: it cannot clone the owner's voice.
"""
from __future__ import annotations

from pathlib import Path

from .base import Chunk, TTSEngine, trim_silence, write_wav

_LANG = {"es": "es", "en": "en-us", "pt": "pt-br", "it": "it", "fr": "fr-fr", "zh": "cmn"}
_DEFAULT_VOICE = {"es": "em_alex", "en": "am_michael", "pt": "pm_alex", "it": "im_nicola",
                  "fr": "ff_siwis", "zh": "zm_yunxi"}


class KokoroTTS(TTSEngine):
    name = "kokoro"
    _model = None

    def _paths(self):
        d = Path(self.cfg.get("kokoro_dir", "models/kokoro"))
        return d / "kokoro-v1.0.onnx", d / "voices-v1.0.bin"

    def available(self):
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError:
            return False, "pip install kokoro-onnx"
        m, v = self._paths()
        if not (m.exists() and v.exists()):
            return False, f"model files missing: {m} / {v} (run scripts/windows/download_models.ps1)"
        if self.cfg.get("language", "es") not in _LANG:
            return False, f"kokoro has no {self.cfg.get('language')} voice"
        return True, "ok"

    def synth(self, text: str, out: Path) -> Chunk:
        from kokoro_onnx import Kokoro
        if KokoroTTS._model is None:
            m, v = self._paths()
            KokoroTTS._model = Kokoro(str(m), str(v))
        lang = self.cfg.get("language", "es")
        voice = self.cfg.get("kokoro_voice") or _DEFAULT_VOICE[lang]
        samples, sr = KokoroTTS._model.create(text, voice=voice, speed=float(self.cfg.get("speed", 1.05)),
                                              lang=_LANG[lang])
        samples = trim_silence(samples, sr)
        self.sample_rate = sr
        return Chunk(text, out, write_wav(out, samples, sr))
