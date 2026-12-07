"""Guided series with the owner's own gameplay clips (06-12-2026, dueño: «serie de dónde encontrar los coches de
GTA VI y qué coche son en la vida real»).

The factory has no real game footage (stock, Wikipedia and AI pictures would show the wrong place or the wrong car),
so the owner records the clips and the factory does the rest: script, voice, captions, cut to the narration,
the real car's free-licence photo, thumbnail from a frame of the clips, episode number and the subscribe ask.

One folder per episode, anywhere (default: guias/<serie>/<episodio>/):

    01-zentorno/
        nota.txt          clave: valor, one per line (any other line is kept as an extra fact)
        clip1.mp4 ...     2-8 short clips in the order to show them (mp4/mov/mkv/webm)

    nota.txt
        serie: Coches de GTA VI
        coche: Pegassi Zentorno
        real: Lamborghini Sesto Elemento     (optional: the real car it is based on)
        donde: aparcamiento de Vice Beach, de noche
        consejo: aparece más a menudo los fines de semana del juego   (optional)
        encuadre: completo | recorte   (optional: «completo» = whole 16:9 frame over a blurred fill, default;
                                        «recorte» = fill the vertical screen, cuts the sides)

    python -m yan guia -c games-es guias/coches/01-zentorno [--subir]

Facts: only what the note says and the real car's Spanish Wikipedia summary. Without --subir the Short stays in
listos/ for review; with it, it goes to the upload queue (private, paced) like any other video.
"""
from __future__ import annotations

import copy
import json
import logging
import re
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

from .config import ROOT, Channel, data_dir

log = logging.getLogger(__name__)
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
UA = {"User-Agent": "YAN/1.0 (guided series; local)"}
KEYS = {"serie": "serie", "coche": "coche", "juego": "coche", "real": "real", "vida real": "real", "donde": "donde",
        "dónde": "donde", "ubicacion": "donde", "ubicación": "donde", "consejo": "consejo", "titulo": "titulo",
        "título": "titulo", "encuadre": "encuadre"}


# ------------------------------------------------------------------ input
def read_note(folder: Path) -> dict:
    p = next((folder / n for n in ("nota.txt", "nota.md", "note.txt") if (folder / n).exists()), None)
    if p is None:
        raise FileNotFoundError(f"falta nota.txt en {folder}")
    note, extra = {}, []
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        k, sep, v = line.partition(":")
        key = KEYS.get(k.strip().lower()) if sep else None
        if key and v.strip():
            note[key] = re.sub(r"\s+", " ", v.strip())
        else:
            extra.append(line)
    note["extra"] = extra
    for need in ("coche", "donde"):
        if not note.get(need):
            raise ValueError(f"nota.txt: falta «{need}:»")
    note.setdefault("serie", "Coches de GTA VI")
    return note


def clips(folder: Path) -> list[Path]:
    out = sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXT)
    if not out:
        raise FileNotFoundError(f"no hay clips de vídeo en {folder}")
    return out


def _duration(path: Path) -> float:
    import subprocess
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip() or 0)
    except Exception:
        return 0.0


# ------------------------------------------------------------------ series numbering
def _series_file() -> Path:
    return data_dir() / "series.json"


def episode_number(serie: str, folder: Path) -> int:
    """Stable number per episode folder: the same folder keeps its number when it is made again."""
    f = _series_file()
    reg = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    eps = reg.setdefault(serie, [])
    key = str(folder.resolve())
    if key not in eps:
        eps.append(key)
        f.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
    return eps.index(key) + 1


# ------------------------------------------------------------------ the real car: facts + free photo
def _get_json(url: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def wiki_facts(name: str) -> dict | None:
    """Spanish Wikipedia summary of the real car: {'title','url','sentences'}; None when there is no article."""
    try:
        q = _get_json("https://es.wikipedia.org/w/api.php?" + urllib.parse.urlencode(
            {"action": "query", "list": "search", "srsearch": name, "srlimit": 1, "format": "json"}))
        hits = (q.get("query") or {}).get("search") or []
        if not hits:
            return None
        title = hits[0]["title"]
        sm = _get_json("https://es.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_")))
        text = sm.get("extract") or ""
        sents = [x.strip() for x in re.split(r"(?<=[.!?])\s+", text) if len(x.strip()) > 25][:8]
        return {"title": title, "url": (sm.get("content_urls") or {}).get("desktop", {}).get("page", ""),
                "sentences": sents} if sents else None
    except Exception as e:
        log.warning("wikipedia %s: %s", name, str(e)[:150])
        return None


def real_photo(name: str) -> dict | None:
    """A free-licence photo of the real car (Wikimedia Commons, credited); None if there is no good one."""
    from .production import freeimages as fi
    cache = data_dir() / "cache" / "freeimages"
    try:
        ent = fi.entity(name, cache)
        if not ent:
            return None
        for pic in fi.pictures(ent, cache, limit=6):
            path = fi.download(pic, cache)
            if path:
                return {"kind": "image", "path": str(path), "provider": "wikimedia", "credit": fi.credit(pic),
                        "any_scene": True}
    except Exception as e:
        log.warning("foto real %s: %s", name, str(e)[:150])
    return None


# ------------------------------------------------------------------ media per scene
def media_for(guide: dict, narration: list[str], n: int) -> list[dict | None]:
    """The owner's clips in order across the scenes (each scene continues where the clip was), and the real car's
    photo on the lines that talk about the real car."""
    clips_ = [c for c in guide.get("clips") or [] if Path(c["path"]).exists()]
    photo = guide.get("photo")
    real_words = [w for w in re.findall(r"[a-záéíóúñ0-9]+", (guide.get("real") or "").lower()) if len(w) > 2]
    out: list[dict | None] = []
    k, pos = 0, 0.0
    for i in range(n):
        line = (narration[i] if i < len(narration) else "").lower()
        if photo and i > 0 and (("vida real" in line) or any(w in line for w in real_words)):
            out.append(dict(photo))
            continue
        if not clips_:
            out.append(None)
            continue
        c = clips_[k % len(clips_)]
        out.append({"kind": "video", "path": c["path"], "provider": "propio", "credit": "", "any_scene": True,
                    "play": {"start": round(pos, 2), "bright": True, "full": True, "fit": guide.get("fit", "blur")}})
        pos += 3.5                                   # next scene: later in the same clip, then the next clip
        if not c.get("seconds") or pos >= c["seconds"] - 1.5:
            k, pos = k + 1, 0.0
    return out


# ------------------------------------------------------------------ channel and opportunity
def guide_channel(ch: Channel) -> Channel:
    """The channel's Short with nothing generated or downloaded for the pictures: the clips are the pictures."""
    from .teaser import short_channel
    c = copy.deepcopy(short_channel(ch).cfg)
    c.setdefault("genclips", {})["enabled"] = False
    c.setdefault("ownart", {})["enabled"] = False
    c.setdefault("freeimages", {})["enabled"] = False
    c.setdefault("style", {})["backgrounds"] = []
    c["style"]["first_frame_from_thumbnail"] = False     # the first scene is already the first clip
    return Channel(ch.slug, ch.dir, c)


def signals_for(note: dict, n: int, wiki: dict | None) -> list[dict]:
    claims = [f"En GTA VI, el {note['coche']} se encuentra en: {note['donde']}."]
    if note.get("real"):
        claims.append(f"El {note['coche']} de GTA VI está inspirado en el {note['real']} de la vida real.")
    if note.get("consejo"):
        claims.append(note["consejo"])
    claims += note.get("extra") or []
    sig = {"collector": "guia", "topic": f"Dónde encontrar el {note['coche']} en GTA VI",
           "title": f"{note['serie']} #{n}: {note['coche']}", "url": "", "evidence": "verified",
           "published_at": date.today().isoformat(), "metrics": {}, "source_domain": "",
           "extra": {"guide": {k: note.get(k) for k in ("serie", "coche", "real", "donde", "consejo")} | {"episode": n},
                     "claims": claims, "niche_ok": True}}
    out = [sig]
    if wiki:
        out.append({"collector": "guia", "topic": wiki["title"], "title": wiki["title"], "url": wiki["url"],
                    "evidence": "verified", "published_at": "", "metrics": {}, "source_domain": "es.wikipedia.org",
                    "extra": {"claims": wiki["sentences"], "niche_ok": True}})
    return out


GUIDE_ADDENDUM = (
    "\nGUIDED SERIES EPISODE: this is episode {n} of the series «{serie}», a GTA VI guide shown over the viewer's own "
    "gameplay. Structure: (1) hook that names the car and promises exactly where it is; (2) the exact location, "
    "said clearly and concretely, word for word from the facts (do not invent streets, times or conditions); "
    "(3) {real_part}(4) one practical tip if the facts give one. Facts ONLY from the evidence: no invented prices, "
    "speeds or stats of the game car. Title format: «Dónde encontrar el {coche} en GTA VI{title_real}». "
    "thumbnail_text: the car name in 2-4 words. Do not say «suscríbete»: the closing line is added for you.")


def guide_addendum(signals: list[dict]) -> str:
    g = next(((x.get("extra") or {}).get("guide") for x in signals or [] if (x.get("extra") or {}).get("guide")), None)
    if not g:
        return ""
    real = g.get("real")
    return GUIDE_ADDENDUM.format(
        n=g.get("episode", 1), serie=g.get("serie", ""), coche=g.get("coche", ""),
        real_part=(f"what real car it is ({real}) and 1-2 surprising facts about the real one from the evidence; "
                   if real else ""),
        title_real=(f" (es un {real} real)" if real and len(g.get("coche", "")) + len(real) < 34 else ""))


def series_info(signals) -> dict | None:
    for x in signals or []:
        g = (x.get("extra") or {}).get("guide")
        if g:
            return g
    return None


# ------------------------------------------------------------------ all together
def make_episode(ch: Channel, folder: Path, llm_cfg: dict | None = None, upload: bool = False) -> dict:
    from . import pipeline
    folder = folder if folder.is_absolute() else (ROOT / folder)
    note = read_note(folder)
    cl = [{"path": str(p), "seconds": round(_duration(p), 2)} for p in clips(folder)]
    n = episode_number(note["serie"], folder)
    wiki = wiki_facts(note["real"]) if note.get("real") else None
    photo = real_photo(wiki["title"] if wiki else note["real"]) if note.get("real") else None
    gch = guide_channel(ch)
    slug = re.sub(r"[^a-z0-9]+", "", note["coche"].lower())[:10] or "ep"
    sigs = signals_for(note, n, wiki)
    opp = pipeline._opportunity_for(gch, sigs[0]["topic"], f"{note['serie']} #{n}", sigs,
                                    {"score": 80, "guide": sigs[0]["extra"]["guide"]}, f"guia:{folder.resolve()}")
    prev = sorted((data_dir() / "runs" / gch.slug).glob(f"*-{ch.slug}-guia{n:02d}{slug}-S"))
    video_id = prev[-1].name if prev else f"{date.today():%Y%m%d}-{ch.slug}-guia{n:02d}{slug}-S"   # same folder, same video
    run = pipeline.Run(gch, video_id)
    run.dir.mkdir(parents=True, exist_ok=True)
    fit = "cover" if (note.get("encuadre") or "").lower().startswith(("recort", "zoom", "lleno")) else "blur"
    run.write("guide.json", {"folder": str(folder), "note": note, "episode": n, "clips": cl, "photo": photo,
                             "real": note.get("real"), "wiki": wiki, "fit": fit})
    log.info("[%s] guía: %s #%d, %d clips, foto real: %s", video_id, note["serie"], n, len(cl), bool(photo))
    pipeline.make(gch, opp, llm_cfg, video_id=video_id)
    res = {"video_id": video_id, "episode": n, "dir": str(run.dir), "held": pipeline.held(run.dir)}
    if upload and not res["held"]:
        res["publish"] = pipeline.publish(gch, video_id, dry_run=False)
    return res
