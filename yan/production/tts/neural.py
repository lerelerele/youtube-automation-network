"""Voice-cloning and fine-tuned local engines that run in their own virtualenv through tts_worker.py.

  owner_voice Fine-tuned Qwen3-TTS 0.6B (Apache-2.0)  venv: [tts] owner_voice_python (.venv-voicetrain)
  chatterbox  Chatterbox Multilingual (MIT)            venv: [tts] tts_python         (.venv-tts)
  qwen        Qwen3-TTS 1.7B Base (Apache-2.0)         venv: [tts] qwen_python        (.venv-qwen3tts)

All get the SPOKEN form of each line (normalize.py) and, when [voice.verify] is on, every take is
transcribed with Whisper; takes that do not match the script are regenerated and flagged if still off.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from ...config import ROOT
from .base import Chunk, TTSEngine, read_wav

WORKER = Path(__file__).with_name("tts_worker.py")
NORMALIZE = Path(__file__).with_name("normalize.py")


class WorkerTTS(TTSEngine):
    name = "worker"
    module_check = ""
    python_key = "tts_python"
    setup_hint = ""
    owner_voice = True
    needs_reference_wav = True

    def _python(self) -> str:
        return self.cfg.get(self.python_key) or sys.executable

    def available(self):
        if self.needs_reference_wav:
            ref = Path(self.cfg.get("reference_wav", ""))
            if not ref.is_file():
                return False, f"owner voice reference missing: {ref} (python -m yan voice-prep ...)"
        if self.python_key != "tts_python" and not self.cfg.get(self.python_key):
            return False, f"[tts] {self.python_key} not set ({self.setup_hint})"
        try:
            r = subprocess.run([self._python(), "-c", f"import {self.module_check}"], capture_output=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, f"{self.python_key} not runnable: {e}"
        if r.returncode != 0:
            return False, f"{self.module_check} not importable in {self.python_key} ({self.setup_hint})"
        return True, "ok"

    def extra_jobs(self) -> dict:
        return {}

    def extra_items(self, items: list[dict], outdir: Path):
        """Per-line inputs prepared in this process before the worker runs (default: none)."""

    def synth_batch(self, texts: list[str], outdir: Path, display: list[str] | None = None) -> list[Chunk]:
        outdir.mkdir(parents=True, exist_ok=True)
        display = display or texts
        ref_wav = self.cfg.get("reference_wav") or ""
        jobs = {
            "engine": self.name, "language": self.cfg.get("language", "es"),
            "reference_wav": str(Path(ref_wav).resolve()) if ref_wav else "",
            "exaggeration": float(self.cfg.get("exaggeration", 0.5)), "cfg_weight": float(self.cfg.get("cfg_weight", 0.5)),
            "temperature": self.cfg.get("temperature"), "seed": int(self.cfg.get("seed", 1234)),
            "device": self.cfg.get("device", "auto"), "verify": self.cfg.get("verify") or {},
            "normalize_py": str(NORMALIZE), "lexicon": self.cfg.get("_lexicon") or {},
            "results": str((outdir / "results.json").resolve()),
            "items": [{"text": t, "display": d, "out": str((outdir / f"chunk_{i:03d}.wav").resolve())}
                      for i, (t, d) in enumerate(zip(texts, display))],
            **self.extra_jobs(),
        }
        self.extra_items(jobs["items"], outdir)
        jf = outdir / "jobs.json"
        jf.write_text(json.dumps(jobs, ensure_ascii=False, indent=1), encoding="utf-8")
        r = subprocess.run([self._python(), str(WORKER), str(jf)], capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"{self.name} worker failed:\n{r.stderr[-3000:]}")
        res = json.loads((outdir / "results.json").read_text(encoding="utf-8"))
        chunks = []
        for it, meta in zip(jobs["items"], res["items"]):
            pcm, sr = read_wav(Path(it["out"]))
            chunks.append(Chunk(it["display"], Path(it["out"]), len(pcm) / sr,
                                {**meta, "spoken": it["text"], "asr": res.get("asr")}))
        return chunks

    def synth(self, text: str, out: Path) -> Chunk:
        c = self.synth_batch([text], out.parent / (out.stem + "_w"))[0]
        c.path.replace(out)
        return Chunk(text, out, c.duration, c.meta)


DEFAULT_OWNER_VOICE_MODEL = "models/voice/owner-v6-06b-lr5e-6/checkpoint-epoch-0"


class OwnerVoiceTTS(WorkerTTS):
    name = "owner_voice"
    module_check = "qwen_tts, soundfile, pyloudnorm"
    python_key = "owner_voice_python"
    setup_hint = "models/voice/owner-v6-06b-lr5e-6/checkpoint-epoch-0 + .venv-voicetrain"
    needs_reference_wav = False

    def _model_dir(self) -> Path:
        p = Path(self.cfg.get("owner_voice_model", DEFAULT_OWNER_VOICE_MODEL))
        return p if p.is_absolute() else (ROOT / p).resolve()

    def available(self):
        mdir = self._model_dir()
        if not (mdir / "config.json").is_file() or not (mdir / "model.safetensors").is_file():
            return False, f"owner_voice checkpoint missing: {mdir}"
        return super().available()

    def extra_jobs(self):
        return {
            "owner_voice_model": str(self._model_dir()),
            "owner_voice_speaker": self.cfg.get("owner_voice_speaker", "owner"),
            "owner_voice_max_new_tokens": int(self.cfg.get("owner_voice_max_new_tokens", 1200)),
            "loudnorm": self.cfg.get("loudnorm") or {"target_lufs": -16.0, "peak_dbfs": -1.0},
        }


class ChatterboxTTS(WorkerTTS):
    name, module_check, python_key = "chatterbox", "chatterbox.mtl_tts", "tts_python"
    setup_hint = "scripts/windows/setup_tts_gpu.ps1"


class QwenTTS(WorkerTTS):
    name, module_check, python_key = "qwen", "qwen_tts", "qwen_python"
    setup_hint = "scripts/windows/setup_qwen_tts.ps1"

    def extra_jobs(self):
        return {"qwen_model": self.cfg.get("qwen_model", "Qwen/Qwen3-TTS-12Hz-1.7B-Base"),
                "reference_text": self.cfg.get("reference_text", ""),
                "reference_language": self.cfg.get("reference_language", "es")}


class CastellanoTTS(WorkerTTS):
    """Spanish from Spain (distinción: «cerca» with /θ/, not /s/) in the owner's voice.

    Chatterbox Multilingual speaks a seseante Spanish: «ce», «ci» and «z» come out as /s/ whatever the
    reference. Here the words are first spoken by Kokoro, whose phonemiser for `es` writes /θ/
    (espeak-ng castellano), and that audio is then re-voiced with the owner's timbre by Chatterbox's
    voice converter (S3Gen of the already downloaded multilingual model: no extra download).
    The converter keeps the sounds and the rhythm of the base voice and changes who is speaking.
    """
    name, module_check, python_key = "castellano", "chatterbox.vc", "tts_python"
    setup_hint = "scripts/windows/setup_tts_gpu.ps1 + Kokoro model files"

    def _base(self):
        from .kokoro import KokoroTTS
        return KokoroTTS({**self.cfg, "language": "es", "speed": float(self.cfg.get("castellano_speed", 1.0)),
                          "kokoro_voice": self.cfg.get("castellano_base_voice") or self.cfg.get("kokoro_voice") or "em_alex"})

    def available(self):
        if self.cfg.get("language", "es") != "es":
            return False, "castellano is for Spanish channels only"
        ok, why = self._base().available()
        if not ok:
            return False, f"base voice (Kokoro): {why}"
        return super().available()

    def extra_jobs(self):
        return {"engine": "castellano"}

    def extra_items(self, items, outdir):
        base = self._base()
        for i, it in enumerate(items):
            src = outdir / f"base_{i:03d}.wav"
            base.synth(it["text"], src)
            it["source"] = str(src.resolve())
