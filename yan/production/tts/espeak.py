"""eSpeak-NG engine through the libespeak-ng shipped by the `espeakng-loader` wheel.

Robotic voice: it exists as a zero-download fallback so the pipeline can always be tested
end to end (CI, a fresh machine, a sandbox). Never use it for published videos.
License note: eSpeak-NG is GPL-3.0; it is loaded dynamically, not redistributed by YAN.
"""
from __future__ import annotations

import ctypes
from pathlib import Path

import numpy as np

from .base import Chunk, TTSEngine, trim_silence, write_wav

_AUDIO_OUTPUT_SYNCHRONOUS = 0x02
_espeakCHARS_UTF8 = 1
_POS_CHARACTER = 1

_LANG = {"es": "es", "en": "en-us", "pt": "pt-br", "de": "de", "it": "it", "zh": "cmn", "fr": "fr"}


class EspeakTTS(TTSEngine):
    name = "espeak"
    _lib = None
    _buf: list = []

    def available(self):
        try:
            import espeakng_loader  # noqa: F401
            return True, "espeakng-loader present"
        except ImportError:
            return False, "pip install espeakng-loader"

    def _init(self):
        if EspeakTTS._lib is not None:
            return
        import espeakng_loader
        lib = ctypes.cdll.LoadLibrary(espeakng_loader.get_library_path())
        data = espeakng_loader.get_data_path().encode()
        sr = lib.espeak_Initialize(_AUDIO_OUTPUT_SYNCHRONOUS, 500, ctypes.c_char_p(data), 0)
        if sr <= 0:
            raise RuntimeError("espeak_Initialize failed")
        self.sample_rate = sr
        EspeakTTS.sample_rate = sr
        CB = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.POINTER(ctypes.c_short), ctypes.c_int, ctypes.c_void_p)

        def _cb(wav, n, events):
            if n > 0 and wav:
                EspeakTTS._buf.append(np.ctypeslib.as_array(wav, shape=(n,)).copy())
            return 0

        EspeakTTS._cb = CB(_cb)  # keep a reference
        lib.espeak_SetSynthCallback(EspeakTTS._cb)
        EspeakTTS._lib = lib

    def synth(self, text: str, out: Path) -> Chunk:
        self._init()
        lib = EspeakTTS._lib
        lang = _LANG.get(self.cfg.get("language", "es"), "es")
        lib.espeak_SetVoiceByName(ctypes.c_char_p(lang.encode()))
        lib.espeak_SetParameter(1, int(self.cfg.get("espeak_rate", 165)), 0)  # espeakRATE
        EspeakTTS._buf = []
        b = text.encode("utf-8")
        lib.espeak_Synth(ctypes.c_char_p(b), len(b) + 1, 0, _POS_CHARACTER, 0, _espeakCHARS_UTF8, None, None)
        lib.espeak_Synchronize()
        if not EspeakTTS._buf:
            raise RuntimeError("espeak produced no audio")
        pcm = np.concatenate(EspeakTTS._buf).astype(np.float32) / 32768
        pcm = trim_silence(pcm, EspeakTTS.sample_rate)
        dur = write_wav(out, pcm, EspeakTTS.sample_rate)
        return Chunk(text, out, dur)
