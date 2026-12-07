"""Engine registry and fallback chain.

`voice.engines` in channel.toml is an ordered preference list, e.g.
["owner_voice", "chatterbox", "kokoro", "espeak"]. The first engine whose available() check passes is used,
and the choice (with every skipped engine's reason) is recorded in the run manifest so a video
narrated by the fallback is never mistaken for one in the owner's voice.

ElevenLabs is NOT in the default engine list or fallbacks and is loaded lazily only when explicitly requested.
"""
from __future__ import annotations

from importlib import import_module

from .base import Chunk, TTSEngine
from .espeak import EspeakTTS
from .kokoro import KokoroTTS
from .neural import CastellanoTTS, ChatterboxTTS, OwnerVoiceTTS, QwenTTS

_LAZY_ENGINES = {"elevenlabs": (".elevenlabs", "ElevenLabsTTS")}


class _EngineRegistry(dict):
    def __getitem__(self, key):
        val = super().__getitem__(key)
        if val is None and key in _LAZY_ENGINES:
            mod, cls_name = _LAZY_ENGINES[key]
            val = getattr(import_module(mod, __package__), cls_name)
            super().__setitem__(key, val)
        return val

    def get(self, key, default=None):
        if key not in self:
            return default
        return self[key]

    def items(self):
        return [(k, self[k]) for k in self.keys()]

    def values(self):
        return [self[k] for k in self.keys()]


ENGINES = _EngineRegistry({
    "owner_voice": OwnerVoiceTTS,
    "chatterbox": ChatterboxTTS,
    "castellano": CastellanoTTS,
    "qwen": QwenTTS,
    "kokoro": KokoroTTS,
    "espeak": EspeakTTS,
    "elevenlabs": None,
})


def pick_engine(voice_cfg: dict) -> tuple[TTSEngine, list[dict]]:
    tried = []
    for name in voice_cfg.get("engines", ["owner_voice", "chatterbox", "kokoro", "espeak"]):
        cls = ENGINES.get(name)
        if cls is None:
            tried.append({"engine": name, "ok": False, "reason": "unknown engine"})
            continue
        eng = cls(voice_cfg)
        ok, why = eng.available()
        tried.append({"engine": name, "ok": ok, "reason": why})
        if ok:
            return eng, tried
    raise RuntimeError(f"no TTS engine available: {tried}")


def synth_all(engine: TTSEngine, texts: list[str], outdir, display: list[str] | None = None) -> list[Chunk]:
    """texts = spoken form (normalised); display = what the captions show."""
    display = display or texts
    if hasattr(engine, "synth_batch"):
        return engine.synth_batch(texts, outdir, display)
    out = []
    for i, (t, d) in enumerate(zip(texts, display)):
        c = engine.synth(t, outdir / f"chunk_{i:03d}.wav")
        out.append(Chunk(d, c.path, c.duration, {"spoken": t}))
    return out


__all__ = ["Chunk", "TTSEngine", "ENGINES", "pick_engine", "synth_all"]
