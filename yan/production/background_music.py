"""Música de fondo del dueño (sus propias canciones), opcional y DESACTIVADA por defecto.

04-12-2026 (dueño): «incluir esa música como sonido de apoyo, que no suene alto, solo de acompañamiento muy por
debajo del volumen de la voz». Algunas canciones son suaves y otras enérgicas: la pista se elige según el nicho.

Cuando [audio.background_music].enabled = true en settings.toml, la etapa «music» usa una canción de
assets/music/propia/ EN LUGAR de la música procedural (sustituye, no se suma: dos músicas chocarían). El montaje
(compose.mux_args) la pone a `level_db` dB por debajo de la sonoridad de la voz (LUFS integrados, EBU R128),
con fundido de entrada/salida y sidechain ducking mientras habla la voz. El 05-12-2026 la biblioteca pasó a pistas instrumentales (sin letra) y level_db a -22 (antes -27), con ducking más suave (ratio 4), para que Content ID pueda detectar la canción sin que la música tape la narración.

La pista elegida se guarda en <run>/music.json (y en seo.json -> "background_music") para poder citarla luego
en la descripción. Rotación por grupo en data/background_music_rotation.json.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from ..config import ROOT, data_dir

log = logging.getLogger("yan")

AUDIO_EXT = (".wav", ".mp3", ".flac", ".m4a", ".ogg")
ENERGIES = ("suave", "media", "energica")

DEFAULTS = {
    "enabled": False,
    "folder": "assets/music/propia",
    "manifest": "manifest.json",          # relativo a folder
    "level_db": -22.0,                    # música respecto a la voz, en LU (negativo = por debajo)
    "fade_in_s": 1.5,
    "fade_out_s": 3.0,
    "ducking": True,
    "duck_threshold": 0.03,
    "duck_ratio": 4,
    "duck_attack_ms": 20,
    "duck_release_ms": 400,
    "niches": {
        "historia": ["suave", "media"],
        "naturaleza": ["suave", "media"],
        "ciencia": ["suave", "media"],
        "politica": ["media", "suave"],
        "tech": ["media"],
        "motor": ["energica"],
        "games": ["energica"],
        "deportes": ["energica"],
        "default": ["suave", "media", "energica"],
    },
}


def config(settings: dict | None) -> dict:
    raw = ((settings or {}).get("audio") or {}).get("background_music") or {}
    cfg = {**DEFAULTS, **{k: v for k, v in raw.items() if k != "niches"}}
    cfg["niches"] = {**DEFAULTS["niches"], **(raw.get("niches") or {})}
    return cfg


def enabled(settings: dict | None) -> bool:
    return bool(config(settings).get("enabled", False))


def _folder(cfg: dict) -> Path:
    p = Path(cfg["folder"])
    return p if p.is_absolute() else ROOT / p


def load_manifest(cfg: dict) -> list[dict]:
    """Tracks from the manifest (with their energy class); files in the folder that are not in the manifest are
    added with energy 'media'. Missing files are skipped."""
    folder = _folder(cfg)
    tracks: list[dict] = []
    mp = folder / cfg.get("manifest", "manifest.json")
    if mp.exists():
        try:
            data = json.loads(mp.read_text(encoding="utf-8"))
            tracks = list(data.get("tracks", []))
        except (OSError, ValueError) as e:
            log.warning("background_music: manifiesto ilegible (%s)", e)
    known = {t.get("file") for t in tracks}
    if folder.is_dir():
        for p in sorted(folder.iterdir()):
            if p.suffix.lower() in AUDIO_EXT and p.name not in known:
                tracks.append({"file": p.name, "title": None, "artist": None, "energy": "media", "in_manifest": False})
    out = []
    for t in tracks:
        if (folder / t["file"]).is_file():
            e = str(t.get("energy", "media")).lower()
            out.append({**t, "energy": e if e in ENERGIES else "media", "path": str(folder / t["file"])})
    return out


def niche_of(channel_slug: str, niches: dict) -> str:
    """'historia-es' -> 'historia'; 'tech-es-largo' -> 'tech'. Longest configured key contained in the slug."""
    slug = (channel_slug or "").lower()
    keys = sorted((k for k in niches if k != "default"), key=len, reverse=True)
    for k in keys:
        if re.search(rf"(^|[-_]){re.escape(k.lower())}($|[-_])", slug):
            return k
    return "default"


def candidates(tracks: list[dict], allowed: list[str]) -> tuple[list[dict], bool]:
    """Tracks whose energy is allowed. If none, the whole library (fallback). Returns (pool, fell_back)."""
    allowed = [a.lower() for a in allowed]
    pool = [t for t in tracks if t["energy"] in allowed]
    if pool:
        return sorted(pool, key=lambda t: t["file"].lower()), False
    return sorted(tracks, key=lambda t: t["file"].lower()), True


def _state_path() -> Path:
    return data_dir() / "background_music_rotation.json"


def _rotate(group: str, pool: list[dict], advance: bool = True) -> dict:
    """Round-robin inside a group: each call takes the next track."""
    sp = _state_path()
    state = {}
    if sp.exists():
        try:
            state = json.loads(sp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
    idx = int(state.get(group, 0)) % len(pool)
    pick = pool[idx]
    if advance:
        state[group] = (idx + 1) % len(pool)
        tmp = sp.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, sp)
    return pick


def select(settings: dict | None, channel_slug: str, advance: bool = True) -> dict | None:
    """Pick al dueño track for this channel, or None if disabled / no tracks."""
    cfg = config(settings)
    if not cfg.get("enabled", False):
        return None
    tracks = load_manifest(cfg)
    if not tracks:
        log.warning("background_music activada pero no hay pistas en %s: se usa la música de siempre", _folder(cfg))
        return None
    niche = niche_of(channel_slug, cfg["niches"])
    allowed = list(cfg["niches"].get(niche) or cfg["niches"]["default"])
    pool, fell_back = candidates(tracks, allowed)
    group = niche if not fell_back else "__all__"
    t = _rotate(group, pool, advance=advance)
    return {
        "path": t["path"],
        "source": "own-background",
        "background_music": True,
        "file": t["file"],
        "title": t.get("title"),
        "artist": t.get("artist"),
        "energy": t["energy"],
        "niche": niche,
        "allowed_energies": allowed,
        "fallback_all_tracks": fell_back,
        "level_db": float(cfg["level_db"]),
        "track_lufs": t.get("track_lufs"),
        "licence": "música propia del dueño",
    }


# ---------------------------------------------------------------- loudness

def integrated_lufs(path: Path) -> float | None:
    """Integrated loudness (EBU R128) via ffmpeg ebur128."""
    from .compose import ffmpeg_bin
    r = subprocess.run([ffmpeg_bin(), "-hide_banner", "-nostats", "-i", str(path), "-af", "ebur128", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.findall(r"I:\s+(-?[\d.]+|-inf)\s+LUFS", r.stderr)
    if not m or m[-1] == "-inf":
        return None
    return float(m[-1])


def gain_db(voice: Path, track: Path, level_db: float, track_lufs: float | None = None) -> dict:
    """Gain to apply to the music so that it sits `level_db` LU below the voice."""
    v = integrated_lufs(voice)
    m = track_lufs if track_lufs is not None else integrated_lufs(track)
    if v is None or m is None:
        g = float(level_db) - 2.0     # conservative fallback
    else:
        g = v + float(level_db) - m
    return {"gain_db": round(g, 2), "voice_lufs": v, "music_lufs": m, "level_db": float(level_db)}


def mix_params(music_info: dict, voice: Path, settings: dict | None, total: float) -> dict | None:
    """Parameters for compose.mux_args when the music stage chose al dueño track."""
    if not music_info or not music_info.get("background_music"):
        return None
    cfg = config(settings)
    g = gain_db(voice, Path(music_info["path"]), float(music_info.get("level_db", cfg["level_db"])),
                music_info.get("track_lufs"))
    return {**g,
            "fade_in_s": float(cfg["fade_in_s"]),
            "fade_out_s": float(cfg["fade_out_s"]),
            "ducking": bool(cfg["ducking"]),
            "duck_threshold": float(cfg["duck_threshold"]),
            "duck_ratio": float(cfg["duck_ratio"]),
            "duck_attack_ms": float(cfg["duck_attack_ms"]),
            "duck_release_ms": float(cfg["duck_release_ms"]),
            "total": float(total)}
