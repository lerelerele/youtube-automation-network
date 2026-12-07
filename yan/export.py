"""Finished videos -> a clean folder, named after the topic.

    <export dir>/<channel>/<topic>.mp4     the video, ready to upload
    <export dir>/<channel>/<topic>.txt     title, description and tags to paste into YouTube
    <export dir>/<channel>/<topic>.jpg     thumbnail (16:9 for long videos, 9:16 for Shorts)

Nothing else is written there: scripts, audio, captions and logs stay in data/runs/. A video is
exported once; if you move or delete the files after publishing they are not created again.

settings.toml:
    [export]
    dir = "listos"          # relative to the project or absolute, e.g. "D:/YouTube/listos"
    by_channel = true       # one subfolder per channel
    sidecar = true          # write the .txt next to the video
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

from . import db
from .config import ROOT, data_dir, settings

_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def export_root(st: dict | None = None) -> Path:
    d = Path((st if st is not None else settings()).get("export", {}).get("dir", "listos"))
    return d if d.is_absolute() else ROOT / d


def safe_name(topic: str, max_len: int = 90) -> str:
    """A topic as a file name valid on Windows: no \\ / : * ? " < > |, no trailing dot or space."""
    t = re.sub(r"[\x00-\x1f]", " ", topic or "")
    if "?" in t:
        t = t.replace("¿", "")
    t = re.sub(r"\s*:\s*", " - ", t)
    t = re.sub(r"[\\/|]", "-", t)
    t = re.sub(r'[*?"<>]', "", t)
    t = re.sub(r"\s+", " ", t).strip(" .-")
    if len(t) > max_len:
        cut = t[:max_len]
        t = (cut[:cut.rfind(" ")] if " " in cut[max_len // 2:] else cut).strip(" .-,;")
    if not t:
        t = "video"
    if t.split(".")[0].upper() in _RESERVED:
        t = "_" + t
    return t


def _copy(src: Path, dst: Path):
    tmp = dst.with_name(dst.name + ".part")     # never leave a half-written file under the final name
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)


def _sidecar(seo: dict, info: list[str]) -> str:
    tags = ", ".join(seo.get("tags") or [])
    pinned = f"COMENTARIO FIJADO (opcional: pregunta para abrir debate + fuentes)\n{seo['pinned_comment']}\n\n" \
        if seo.get("pinned_comment") else ""
    return (f"TÍTULO\n{seo['title']}\n\nDESCRIPCIÓN\n{seo['description']}\n\nETIQUETAS\n{tags}\n\n" + pinned
            + "-" * 40 + "\n" + "\n".join(info) + "\n")


def export_video(channel_slug: str, video_id: str, st: dict | None = None) -> dict:
    st = st if st is not None else settings()
    cfg = st.get("export", {})
    with db.connect() as con:
        v = con.execute("SELECT * FROM videos WHERE id=? AND channel=?", (video_id, channel_slug)).fetchone()
        if not v:
            raise ValueError(f"unknown video {channel_slug}/{video_id}")
        o = con.execute("SELECT topic, score FROM opportunities WHERE id=?", (v["opportunity_id"],)).fetchone()
        mine = {r["path"] for r in con.execute("SELECT path FROM exports WHERE video_id=?", (video_id,))}
    run = Path(v["run_dir"]) if v["run_dir"] and Path(v["run_dir"]).exists() else data_dir() / "runs" / channel_slug / video_id
    final, seo = run / "final.mp4", json.loads((run / "seo.json").read_text(encoding="utf-8"))
    if not final.exists():
        raise FileNotFoundError(final)
    qa = json.loads((run / "qa.json").read_text(encoding="utf-8")) if (run / "qa.json").exists() else {}
    if qa and not qa.get("pass", True):
        raise RuntimeError("refusing to export a video that failed QA")

    folder = export_root(st) / channel_slug if cfg.get("by_channel", True) else export_root(st)
    hold = None
    if (run / "hold.json").exists():        # 02-12: TTS gate -> a separate folder, never mixed with the good ones
        try:
            hold = json.loads((run / "hold.json").read_text(encoding="utf-8"))
        except ValueError:
            hold = {"text": "hold.json ilegible"}
        has_editorial = hold.get("reason") == "editorial" or bool(hold.get("editorial"))
        has_voice = hold.get("reason") == "tts" or bool(hold.get("voice"))
        if has_editorial and has_voice:
            folder = folder / "Revisar contenido y voz"
        elif has_editorial:
            folder = folder / "Revisar contenido"
        else:
            from .production.tts_gate import HOLD_FOLDER
            folder = folder / HOLD_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    base = safe_name((o["topic"] if o else None) or v["title"] or video_id)
    name, n = base, 1
    while (folder / f"{name}.mp4").exists() and str(folder / f"{name}.mp4") not in mine:
        n += 1
        name = f"{base} ({n})"
    out = folder / f"{name}.mp4"
    _copy(final, out)
    files = [out]
    thumb = seo.get("thumbnail")
    if thumb and Path(thumb).exists():
        _copy(Path(thumb), folder / f"{name}.jpg")
        files.append(folder / f"{name}.jpg")
    if cfg.get("sidecar", True):
        tts = json.loads((run / "tts.json").read_text(encoding="utf-8")) if (run / "tts.json").exists() else {}
        script = json.loads((run / "script.json").read_text(encoding="utf-8")) if (run / "script.json").exists() else {}
        info = [f"Canal: {channel_slug} · Duración: {qa.get('duration', 0):.0f} s · Voz: "
                + ("clonada del autor" if tts.get("owner_voice") else "sintética de reserva") + f" ({tts.get('engine', '?')})",
                f"Tema: {o['topic'] if o else ''}" + (f" · Puntuación: {o['score']}" if o and o["score"] is not None else ""),
                f"ID interno: {video_id}"]
        info.append("RECUERDA: al subir, marca en YouTube «Contenido alterado o sintético: Sí» (voz generada por IA).")
        warn = [c["check"] for c in qa.get("checks", []) if not c["pass"]]
        editorial = (script.get("editorial_hold") or (hold or {}).get("editorial") or {})
        if editorial.get("reasons"):
            warn.append("revisión editorial: " + "; ".join(editorial["reasons"])[:500])
        names = (script.get("grounding") or {}).get("names_not_in_evidence") or []
        if names:
            warn.append("nombres que no aparecen en las fuentes: " + ", ".join(names))
        pair_p = run / "pair.json"
        if pair_p.exists():          # teaser + long video (yan/teaser.py)
            pair = json.loads(pair_p.read_text(encoding="utf-8"))
            if pair.get("teaser") == video_id:
                info.append(f"TEASER (Short vertical) del vídeo largo {pair.get('long')}. En YouTube Studio pon ese vídeo "
                            "como «Vídeo relacionado» del Short.")
                if "{{LONG_VIDEO_URL}}" in seo.get("description", ""):
                    warn.append("falta el enlace al vídeo largo en la descripción: súbelo primero y ejecuta "
                                f"python -m yan teaser-link -c {channel_slug} {video_id}")
            else:
                info.append(f"VÍDEO LARGO (horizontal 16:9) con la noticia completa; su teaser es {pair.get('teaser')}.")
        bud = (script.get("budget") or seo.get("budget") or {})
        if bud:
            note = "PRESUPUESTO DE DURACIÓN: " + (bud.get("reason") or "")
            note += f" Objetivo {bud.get('target_seconds')}s, tope {bud.get('max_seconds')}s"
            if bud.get("fallback"):
                note += " Fallback al rango 90–300s."
                if bud.get("fallback_reason"):
                    note += " " + str(bud.get("fallback_reason"))[:300]
            elif bud.get("extended"):
                note += ", vía 8 min."
            else:
                note += ", rango normal."
            info.append(note)
        if hold:
            info.insert(0, "RETENIDO: NO SE HA SUBIDO. Escucha estas líneas antes de publicarlo: " + str(hold.get("text") or ""))
        if warn:
            info.append("AVISOS (revisar antes de publicar): " + " | ".join(warn))
        (folder / f"{name}.txt").write_text(_sidecar(seo, info), encoding="utf-8-sig")
        files.append(folder / f"{name}.txt")
    with db.connect() as con:
        con.execute("INSERT OR REPLACE INTO exports(video_id,channel,path,exported_at) VALUES(?,?,?,?)",
                    (video_id, channel_slug, str(out), db.now()))
    return {"video_id": video_id, "file": str(out), "files": [str(f) for f in files]}


def export_pending(slugs: list[str] | None = None, st: dict | None = None) -> list[dict]:
    """Export every finished video that has not been exported yet. When a topic was rendered more
    than once only the newest render is exported; the older ones are marked as superseded."""
    with db.connect() as con:
        rows = con.execute("SELECT v.id, v.channel, v.opportunity_id, v.created_at FROM videos v "
                           "LEFT JOIN exports e ON e.video_id=v.id WHERE v.status='ready' AND e.video_id IS NULL "
                           "ORDER BY v.created_at DESC").fetchall()
        newest = {(r["channel"], r["opportunity_id"]): r["id"] for r in con.execute(
            "SELECT channel, opportunity_id, id FROM videos WHERE status='ready' ORDER BY created_at")}
    done = []
    for r in rows:
        if slugs and r["channel"] not in slugs:
            continue
        if r["opportunity_id"] is not None and newest.get((r["channel"], r["opportunity_id"])) != r["id"]:
            with db.connect() as con:
                con.execute("INSERT OR IGNORE INTO exports(video_id,channel,path,exported_at) VALUES(?,?,?,?)",
                            (r["id"], r["channel"], "", db.now()))
            continue
        try:
            done.append(export_video(r["channel"], r["id"], st))
        except (OSError, ValueError, RuntimeError) as e:
            done.append({"video_id": r["id"], "error": f"{type(e).__name__}: {e}"})
    return done
