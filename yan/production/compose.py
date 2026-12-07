"""Final composition with plain FFmpeg (no moviepy, no ImageMagick).

Why not MoneyPrinterV2's combine(): it imports `moviepy.editor`, which no longer exists in
moviepy 2.x — and requirements.txt does not pin moviepy, so a fresh install breaks (verified:
moviepy 2.2.1 -> ModuleNotFoundError). It also needs ImageMagick for TextClip.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import numpy as np

from .tts.base import read_wav, write_wav
from .visuals import pan_dir

FPS = 30


def ffmpeg_bin() -> str:
    b = shutil.which("ffmpeg")
    if not b:
        raise RuntimeError("ffmpeg not found on PATH (winget install Gyan.FFmpeg)")
    return b


def run(cmd: list[str]):
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed:\n" + " ".join(cmd)[:600] + "\n" + r.stderr[-2500:])
    return r


def build_voice_track(chunks, out: Path, gap: float = 0.16, lead: float = 0.25, tail: float = 0.6) -> list[tuple[float, float]]:
    """Concatenate chunk WAVs with fixed gaps. Returns (start, end) of every chunk."""
    pcs, spans, t = [], [], lead
    sr = None
    for c in chunks:
        pcm, csr = read_wav(c.path)
        if sr is None:
            sr = csr
            pcs.append(np.zeros(int(lead * sr), np.float32))
        if csr != sr:
            raise RuntimeError("chunks with different sample rates")
        pcs.append(pcm)
        spans.append((t, t + len(pcm) / sr))
        t += len(pcm) / sr + gap
        pcs.append(np.zeros(int(gap * sr), np.float32))
    pcs.append(np.zeros(int(tail * sr), np.float32))
    write_wav(out, np.concatenate(pcs), sr)
    return spans


def segment_durations(spans, total: float) -> list[float]:
    """Each visual lasts from its line's start to the next line's start (first starts at 0)."""
    starts = [0.0] + [s for s, _ in spans[1:]]
    ends = starts[1:] + [total]
    return [max(0.4, e - s) for s, e in zip(starts, ends)]


def compose(images: list[Path], durations: list[float], voice: Path, music: Path, ass: Path, out: Path,
            style: dict, crf: int = 20, preset: str = "veryfast", frame=(1080, 1920)) -> Path:
    total = sum(durations)
    args = [ffmpeg_bin(), "-y", "-hide_banner"]
    for img, d in zip(images, durations):
        args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}", "-i", str(img)]
    args += ["-i", str(voice), "-stream_loop", "-1", "-i", str(music)]
    n = len(images)
    fl = []
    for i, d in enumerate(durations):
        x, y = pan_dir(i)
        x, y = x.replace("D", f"{d:.3f}"), y.replace("D", f"{d:.3f}")
        fo = max(0.0, d - 0.12)
        fl.append(f"[{i}:v]crop={frame[0]}:{frame[1]}:x='{x}':y='{y}',setsar=1,format=yuv420p,"
                  f"fade=t=in:st=0:d=0.12,fade=t=out:st={fo:.3f}:d=0.12[v{i}]")
    fl.append("".join(f"[v{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=0[vc]")
    acc = style.get("accent", "#FFD60A").lstrip("#")
    fonts_dir = Path(style["font_bold"]).parent.as_posix().replace(":", "\\:")
    ass_p = ass.as_posix().replace(":", "\\:")
    fl.append(f"[vc]drawbox=x=0:y=0:w='iw*t/{total:.3f}':h=14:color=0x{acc}@0.95:t=fill,"
              f"ass='{ass_p}':fontsdir='{fonts_dir}'[vout]")
    vi, mi = n, n + 1
    mvol = float(style.get("music_volume", 0.22))
    fl.append(f"[{mi}:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={mvol}[m]")
    fl.append(f"[{vi}:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[vo][sc]")
    fl.append("[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=350[md]")
    fl.append(f"[vo][md]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=11,"
              f"atrim=0:{total:.3f}[aout]")
    args += ["-filter_complex", ";".join(fl), "-map", "[vout]", "-map", "[aout]",
             "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(FPS),
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{total:.3f}", str(out)]
    run(args)
    return out


def mux_args(voice: Path, music: Path, sfx: Path, ass: Path, style: dict, total: float, crf: int = 20,
             preset: str = "veryfast", bg: dict | None = None) -> list[str]:
    """FFmpeg arguments that follow the piped video input (input 0): burn captions, mix narration +
    ducked music + sound effects, normalise loudness to -14 LUFS."""
    fonts_dir = Path(style["font_bold"]).parent.as_posix().replace(":", "\\:")
    ass_p = ass.as_posix().replace(":", "\\:")
    mvol, fxvol = float(style.get("music_volume", 0.2)), float(style.get("sfx_volume", 0.55))
    # bg: el dueño's own background music (yan/production/background_music.py). None = unchanged behaviour.
    if bg:
        fades = ""
        fi, fo = float(bg.get("fade_in_s", 0)), float(bg.get("fade_out_s", 0))
        if fi > 0:
            fades += f",afade=t=in:st=0:d={fi:.3f}"
        if fo > 0 and total > fo:
            fades += f",afade=t=out:st={total - fo:.3f}:d={fo:.3f}"
        music_chain = f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={float(bg['gain_db']):.2f}dB{fades}[m]"
        if bg.get("ducking", True):
            duck = (f"[m][sc]sidechaincompress=threshold={float(bg.get('duck_threshold', 0.03))}:"
                    f"ratio={float(bg.get('duck_ratio', 6))}:attack={float(bg.get('duck_attack_ms', 20))}:"
                    f"release={float(bg.get('duck_release_ms', 400))}[md]")
            voice_chain = "[1:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[vo][sc]"
        else:
            duck = "[m]anull[md]"
            voice_chain = "[1:a]aformat=sample_rates=48000:channel_layouts=stereo[vo]"
    else:
        music_chain = f"[2:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={mvol}[m]"
        voice_chain = "[1:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[vo][sc]"
        duck = "[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=350[md]"
    fl = [f"[0:v]ass='{ass_p}':fontsdir='{fonts_dir}',format=yuv420p[vout]",
          music_chain,
          voice_chain,
          duck,
          f"[3:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={fxvol}[fx]",
          f"[vo][md][fx]amix=inputs=3:duration=first:normalize=0,loudnorm=I=-14:TP=-2.0:LRA=11,alimiter=limit=0.78:level=0,atrim=0:{total:.3f}[aout]"]
    return ["-i", str(voice), "-stream_loop", "-1", "-i", str(music), "-i", str(sfx),
            "-filter_complex", ";".join(fl), "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", str(FPS),
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{total:.3f}"]


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                       capture_output=True, text=True)
    return json.loads(r.stdout)
