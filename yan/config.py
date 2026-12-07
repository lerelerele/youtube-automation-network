"""Configuration: one global settings.toml + one channel.toml per channel.

channels/<slug>/
    channel.toml        identity, language, voice, style, formats, cadence, sources, strategy
    voice/reference.wav owner's voice sample (for chatterbox)
    secrets/            client_secret.json + token.json  (git-ignored, never shared across channels)
Adding a channel = adding a folder. The engine never hard-codes a channel.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(os.environ.get("YAN_ROOT", Path(__file__).resolve().parent.parent))


def _load(p: Path) -> dict:
    with open(p, "rb") as f:
        return tomllib.load(f)


def settings() -> dict:
    p = ROOT / "settings.toml"
    s = _load(p) if p.exists() else _load(ROOT / "settings.example.toml")
    s.setdefault("paths", {})
    s["paths"].setdefault("data", "data")
    return s


def data_dir() -> Path:
    d = ROOT / settings()["paths"]["data"]
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Channel:
    slug: str
    dir: Path
    cfg: dict = field(repr=False)

    @property
    def language(self) -> str:
        return self.cfg["channel"]["language"]

    @property
    def name(self) -> str:
        return self.cfg["channel"]["name"]

    def get(self, section: str, key: str = None, default=None):
        sec = self.cfg.get(section, {})
        return sec if key is None else sec.get(key, default)

    @property
    def secrets_dir(self) -> Path:
        # [publish] secrets_dir in settings.toml = one OAuth login shared by every channel that uploads to the
        # same YouTube channel (20-11-2026: all niches go to el canal). Empty = per-channel folder.
        # 06-12-2026: [publish] secrets_dir in channel.toml wins (musica-es uploads to el dueño's own el canal del artista).
        own = (self.cfg.get("publish", {}) or {}).get("secrets_dir", "")
        if own:
            return ROOT / own
        shared = (settings().get("publish", {}) or {}).get("secrets_dir", "")
        return (ROOT / shared) if shared else self.dir / "secrets"

    def voice_cfg(self) -> dict:
        v = dict(self.cfg.get("voice", {}))
        v["language"] = self.language
        if v.get("reference_wav"):
            v["reference_wav"] = str((self.dir / v["reference_wav"]).resolve())
        s = settings().get("tts", {})
        v.setdefault("tts_python", s.get("tts_python") or None)
        v.setdefault("qwen_python", s.get("qwen_python") or None)
        v.setdefault("owner_voice_python", s.get("owner_voice_python") or None)
        if s.get("owner_voice_model") and not v.get("owner_voice_model"):
            v["owner_voice_model"] = s["owner_voice_model"]
        if s.get("owner_voice_speaker") and not v.get("owner_voice_speaker"):
            v["owner_voice_speaker"] = s["owner_voice_speaker"]
        from .production.tts.normalize import load_lexicon
        v["_lexicon"] = load_lexicon(self.language, ROOT, v.get("lexicon"))
        v["verify"] = {"enabled": True, "model": "openai/whisper-large-v3-turbo", "threshold": 0.86, "max_attempts": 3,
                       **s.get("verify", {}), **(v.get("verify") or {})}
        v.setdefault("kokoro_dir", str(ROOT / s.get("kokoro_dir", "models/kokoro")))
        return v


def channels_dir() -> Path:
    return ROOT / "channels"


def load_channel(slug: str) -> Channel:
    d = channels_dir() / slug
    p = d / "channel.toml"
    if not p.exists():
        raise FileNotFoundError(f"channel '{slug}' not found at {p}")
    cfg = _load(p)
    _validate(cfg, slug)
    return Channel(slug, d, cfg)


def list_channels() -> list[str]:
    return sorted(p.parent.name for p in channels_dir().glob("*/channel.toml"))


REQUIRED = {"channel": ["name", "language", "niche"], "voice": ["engines"], "style": [], "format": ["kind"]}


def _validate(cfg: dict, slug: str):
    for sec, keys in REQUIRED.items():
        if sec not in cfg:
            raise ValueError(f"[{slug}] channel.toml missing [{sec}]")
        for k in keys:
            if k not in cfg[sec]:
                raise ValueError(f"[{slug}] channel.toml missing {sec}.{k}")
