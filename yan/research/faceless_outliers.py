"""Canales PEQUEÑOS y SIN PRESENTADOR (faceless) cuyos vídeos tienen muchísimas visitas.

04-12-2026 (dueño): «análisis de los canales con pocos seguidores que consiguen videos de millones de visitas»,
«tienen que ser canales faceless y mismo nicho».

Solo análisis: NO entra en la selección automática de temas y no crea tareas programadas.

Descubrimiento (sin cupo de la API): yt-dlp busca en YouTube (ytsearch) y lee la lista de subidas de cada canal.
Datos (YouTube Data API, 1 unidad por llamada y hasta 50 ids): videos.list (visitas, duración, fecha) y
channels.list (suscriptores, lista de subidas). search.list (100 unidades) solo si se pide --api-search y queda
cupo por debajo de --quota-budget.

Outlier: canal con < max_subs suscriptores Y (visitas >= min_ratio x suscriptores O visitas >= 1.000.000).
Faceless: detector de caras YuNet + reconocimiento SFace (OpenCV) sobre las miniaturas de las últimas ~10 subidas
y el avatar; una cara que se repite en varias miniaturas = presentador. Además, pistas de texto (vlog, reacción,
podcast, directo, «yo»...). Los casos dudosos se marcan «dudoso».
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..config import ROOT, data_dir

log = logging.getLogger("yan")

API = "https://www.googleapis.com/youtube/v3/"

NICHES: dict[str, list[str]] = {
    "historia": ["documental historia", "imperio romano documental", "civilizaciones antiguas documental",
                 "edad media documental", "historia de españa documental"],
    "naturaleza": ["documental naturaleza", "animales salvajes documental", "documental animales",
                   "vida salvaje documental español"],
    "ciencia": ["documental ciencia", "universo documental", "espacio documental español",
                "ciencia explicada", "física documental"],
    "politica": ["análisis político españa", "política española explicada", "geopolítica documental",
                 "geopolítica explicada"],
    "tech": ["inteligencia artificial documental", "tecnología explicada", "documental tecnología",
             "historia de la tecnología"],
    "motor": ["coches documental", "historia del automóvil", "documental motor", "coches historia"],
    "games": ["historia de los videojuegos", "videojuegos documental", "documental videojuegos retro"],
    "deportes": ["documental fútbol", "historia del fútbol documental", "documental deportes",
                 "leyendas del deporte documental"],
}

DEFAULTS = {
    "max_subs": 100_000,
    "min_ratio": 10.0,
    "big_views": 1_000_000,
    "days": 60,
    "per_query": 40,
    "quota_budget": 300,          # unidades de la API que puede gastar ESTA pasada
    "quota_daily_limit": 10_000,
    "quota_reserve": 300,         # no gastar si dejaría el día por encima de límite - reserva
    "thumbs_per_channel": 10,
    "max_channels_face": 220,
}


# ------------------------------------------------------------------ pure logic (tested)

def parse_iso_duration(s: str | None) -> float | None:
    if not s:
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", s)
    if not m:
        return None
    d, h, mi, se = (float(x) if x else 0.0 for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def outlier_metrics(views: int, subs: int | None, published_at: str | None, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    ratio = None
    if subs is not None:
        ratio = views / max(subs, 1)
    vpd = None
    if published_at:
        try:
            pub = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
            days = max((now - pub).total_seconds() / 86400, 1.0)
            vpd = views / days
        except ValueError:
            pass
    return {"ratio": None if ratio is None else round(ratio, 1),
            "views_per_day": None if vpd is None else round(vpd)}


def is_small(subs: int | None, max_subs: int = DEFAULTS["max_subs"]) -> bool:
    return subs is not None and subs < max_subs


def is_outlier(views: int, subs: int | None, max_subs: int = DEFAULTS["max_subs"],
               min_ratio: float = DEFAULTS["min_ratio"], big_views: int = DEFAULTS["big_views"]) -> bool:
    """Small channel AND (views >= min_ratio x subs OR views >= big_views). Hidden subscriber counts -> not a candidate."""
    if not is_small(subs, max_subs):
        return False
    return views >= big_views or views >= min_ratio * max(subs, 1)


def video_format(duration_s: float | None) -> str:
    if duration_s is None:
        return "?"
    return "Short" if duration_s <= 180 else "largo"


PRESENTER_TEXT = [
    r"\bvlogs?\b", r"\breacci[oó]n(es)?\b", r"\breacciono\b", r"\breaccionando\b", r"\breaction\b",
    r"\bpodcast\b", r"\bentrevista\b", r"\bdirecto\b", r"\ben vivo\b", r"\bstream(ing)?\b",
    r"\bstorytime\b", r"\bmi (vida|historia|experiencia|opini[oó]n)\b", r"\bhablando\b",
    r"\bpreguntas y respuestas\b", r"\bq&a\b", r"\bunboxing\b",
]
PRESENTER_RE = [re.compile(p, re.I) for p in PRESENTER_TEXT]

# words that mark content outside the niche (music, kids songs, religion-only, etc.)
OFF_NICHE = [r"\bremix\b", r"\blyrics?\b", r"\bletra\b", r"\bft\.?\b", r"\bfeat\.?\b", r"\bslowed\b",
             r"\bofficial (video|audio)\b", r"\bvideoclip\b", r"\bcover\b", r"\bmontagem\b", r"\bbeats?\b",
             r"\bm[uú]sica\b", r"\bcancion(es)?\b", r"\bcanción\b", r"\b(19[5-9]\d|20[0-2]\d) hd\b",
             r"\bpara ni[ñn]os\b", r"\binfantil\b"]
OFF_NICHE_RE = [re.compile(p, re.I) for p in OFF_NICHE]


def text_presenter_hints(texts: list[str]) -> list[str]:
    hits = []
    for t in texts:
        for rx in PRESENTER_RE:
            m = rx.search(t or "")
            if m:
                hits.append(m.group(0).lower())
    return sorted(set(hits))


def off_niche(title: str) -> bool:
    return any(rx.search(title or "") for rx in OFF_NICHE_RE)


def faceless_verdict(face_thumbs: int, analysed_thumbs: int, repeated_identity_thumbs: int,
                     avatar_face: bool, avatar_matches_repeated: bool, text_hints: list[str]) -> tuple[str, str]:
    """faceless | dudoso | presentador (automatic part; a human review of the contact sheets can override)."""
    if analysed_thumbs < 4:
        return "dudoso", f"solo {analysed_thumbs} miniaturas analizadas"
    rep = repeated_identity_thumbs
    frac = face_thumbs / analysed_thumbs
    if rep >= 4 and rep / analysed_thumbs >= 0.4:
        return "presentador", f"la misma cara sale en {rep}/{analysed_thumbs} miniaturas"
    if avatar_matches_repeated and rep >= 3:
        return "presentador", "el avatar es la misma cara que se repite en las miniaturas"
    if rep >= 3:
        return "dudoso", f"una cara se repite en {rep}/{analysed_thumbs} miniaturas"
    strong = [h for h in text_hints if h not in ("directo", "en vivo")]
    if strong:
        return "dudoso", f"pistas de texto: {', '.join(strong)}; caras en {face_thumbs}/{analysed_thumbs}"
    return "faceless", f"caras en {face_thumbs}/{analysed_thumbs} miniaturas, ninguna cara repetida en 3 o más"


ES_WORDS = set("""el la los las de del y en que un una por para con se su sus al es como más mas qué quien quién cómo
así asi era eran fue fueron no lo le años año historia documental españa este esta estos estas desde hasta entre
sobre cuando mundo vida antes después despues siglo real verdadero verdadera""".split())
EN_WORDS = set("""the of and to in is was were for on with that this from by an as at it how what who why
history documentary world life before after years you your we our are be""".split())
PT_WORDS = set("""não nao você voce uma são sao dos das pelo pela também tambem história muito um numa do ao
aos os suas seu seus isso esse essa foi ele ela eles elas que tinha eram""".split())
PT_STRONG = set("não nao você voce uma são sao dos das pelo pela também tambem um numa do ao os foi isso".split())


def title_language(title: str) -> str:
    t = (title or "").lower()
    words = re.findall(r"[a-záéíóúñüàâêôãõç]+", t)
    es = sum(w in ES_WORDS for w in words)
    en = sum(w in EN_WORDS for w in words)
    pt = sum(w in PT_WORDS for w in words)
    if re.search(r"[ñ¿¡]", t):
        es += 2
    if re.search(r"[ãõç]", t):
        pt += 2
    strong_pt = sum(w in PT_STRONG for w in words) + len(re.findall(r"\bmaior|cemit|\breciclam\b|\bhistória\b", t))
    if pt > es and pt > en:
        return "pt"
    if strong_pt >= 1 and pt >= es and not re.search(r"[ñ¿¡]", t):
        return "pt"
    if es > en:
        return "es"
    if en > es:
        return "en"
    return "?"


def spanish(v: dict) -> bool:
    """Spanish-language video. Audio language (API) decides when present, unless the title is clearly
    Portuguese/English; without audio language, the title decides. YouTube localises some titles to Spanish,
    so a Portuguese title with audio es is treated as Portuguese."""
    lang = (v.get("language") or "").lower()
    tl = v.get("title_lang")
    if tl in ("pt", "en") and lang.startswith("es") and tl == "pt":
        return False
    if lang:
        return lang.startswith("es")
    return tl == "es"


# ------------------------------------------------------------------ quota

def quota_state(budget: int = DEFAULTS["quota_budget"], daily_limit: int = DEFAULTS["quota_daily_limit"],
                reserve: int = DEFAULTS["quota_reserve"]) -> dict:
    from .. import db
    with db.connect() as con:
        used = db.usage_today(con, "youtube_data")
    allowed = max(0, min(budget, daily_limit - reserve - used))
    return {"used_today": used, "daily_limit": daily_limit, "reserve": reserve, "budget": budget, "allowed": allowed}


class Quota:
    def __init__(self, allowed: int):
        self.allowed = allowed
        self.spent = 0

    def charge(self, units: int) -> bool:
        if self.spent + units > self.allowed:
            return False
        self.spent += units
        from .. import db
        with db.connect() as con:
            db.add_usage(con, "youtube_data", units)
        return True


def _api(endpoint: str, **params) -> dict:
    key = os.environ.get("YAN_YT_API_KEY") or ""
    if not key:
        raise RuntimeError("YAN_YT_API_KEY no está en el entorno")
    params["key"] = key
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=40) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        body = body.replace(key, "***")
        raise RuntimeError(f"API {endpoint}: HTTP {e.code} {body[:300]}") from None


def api_videos(ids: list[str], q: Quota) -> dict[str, dict]:
    out = {}
    for i in range(0, len(ids), 50):
        if not q.charge(1):
            break
        d = _api("videos", part="snippet,statistics,contentDetails", id=",".join(ids[i:i + 50]))
        for v in d.get("items", []):
            out[v["id"]] = v
    return out


def api_channels(ids: list[str], q: Quota) -> dict[str, dict]:
    out = {}
    for i in range(0, len(ids), 50):
        if not q.charge(1):
            break
        d = _api("channels", part="snippet,statistics,contentDetails", id=",".join(ids[i:i + 50]))
        for c in d.get("items", []):
            out[c["id"]] = c
    return out


# ------------------------------------------------------------------ discovery (yt-dlp, no quota)

def ytdlp(args: list[str], timeout: int = 240) -> dict:
    r = subprocess.run([sys.executable, "-m", "yt_dlp", "--flat-playlist", "-J", "--no-warnings", *args],
                       capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or "")[-300:])
    return json.loads(r.stdout)


# YouTube results page filters: uploaded this month + sorted by view count
SP_THIS_MONTH_VIEWS = "CAMSBAgEEAE%253D"


def discover(query: str, n: int) -> list[dict]:
    url = ("https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
           + "&sp=" + SP_THIS_MONTH_VIEWS)
    try:
        d = ytdlp(["--playlist-end", str(n), url])
    except Exception:
        d = ytdlp([f"ytsearch{n}:{query}"])
    out = []
    for e in d.get("entries", []) or []:
        if e and e.get("id"):
            out.append({"id": e["id"], "title": e.get("title") or "", "channel_id": e.get("channel_id"),
                        "channel": e.get("channel") or e.get("uploader") or "", "views": e.get("view_count") or 0,
                        "duration": e.get("duration"), "query": query})
    return out


def channel_uploads(channel_id: str, n: int, tab: str = "videos") -> list[dict]:
    try:
        d = ytdlp(["--playlist-end", str(n), f"https://www.youtube.com/channel/{channel_id}/{tab}"], timeout=120)
    except Exception:
        return []
    return [{"id": e.get("id"), "title": e.get("title") or ""} for e in (d.get("entries") or []) if e and e.get("id")]


# ------------------------------------------------------------------ faces

class FaceModels:
    def __init__(self, folder: Path | None = None):
        import cv2
        folder = folder or ROOT / "models" / "faces"
        self.cv2 = cv2
        self.det = cv2.FaceDetectorYN_create(str(folder / "face_detection_yunet_2023mar.onnx"), "", (320, 320),
                                             score_threshold=0.75)
        self.rec = cv2.FaceRecognizerSF_create(str(folder / "face_recognition_sface_2021dec.onnx"), "")

    def faces(self, img) -> list[dict]:
        h, w = img.shape[:2]
        self.det.setInputSize((w, h))
        _, faces = self.det.detect(img)
        out = []
        if faces is None:
            return out
        for f in faces:
            x, y, fw, fh = [float(v) for v in f[:4]]
            if fw < 18 or fh < 18:
                continue
            try:
                aligned = self.rec.alignCrop(img, f)
                emb = self.rec.feature(aligned).flatten()
            except Exception:
                emb = None
            out.append({"box": (x, y, fw, fh), "area_frac": (fw * fh) / float(w * h), "score": float(f[-1]),
                        "emb": emb})
        return out


def _download_image(url: str, dest: Path) -> Path | None:
    if dest.exists() and dest.stat().st_size > 1000:
        return dest
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return dest
    except Exception:
        return None


def thumbnail_urls(video_id: str) -> list[str]:
    return [f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg", f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"]


def analyse_channel_faces(fm: FaceModels, channel_id: str, video_ids: list[str], avatar_url: str | None,
                          cache: Path, sim_threshold: float = 0.60, min_area: float = 0.008) -> dict:
    """Detect faces (YuNet) on each recent thumbnail and group them by identity (SFace cosine >= sim_threshold).

    Painted/illustrated faces (documentaries with historical art) match each other loosely, so the identity
    threshold is stricter (0.60) than SFace's default 0.363: on test channels a real presenter (IlloWanillo)
    still matched in 10/10 thumbnails while illustrated history channels dropped to 1-2."""
    cv2 = fm.cv2
    per_thumb = []
    recs: list[tuple[int, object]] = []
    for idx, vid in enumerate(video_ids):
        img = None
        for u in thumbnail_urls(vid):
            p = _download_image(u, cache / f"{vid}_{u.rsplit('/', 1)[-1]}")
            if p:
                img = cv2.imread(str(p))
                if img is not None and img.shape[1] >= 320:
                    break
        if img is None:
            continue
        faces = [f for f in fm.faces(img) if f["area_frac"] >= min_area]
        per_thumb.append({"video": vid, "faces": len(faces),
                          "big_faces": sum(1 for f in faces if f["area_frac"] >= 0.03)})
        for f in faces:
            if f["emb"] is not None:
                recs.append((idx, f["emb"]))

    def sim(a, b) -> float:
        return float(fm.rec.match(a.reshape(1, -1), b.reshape(1, -1), cv2.FaceRecognizerSF_FR_COSINE))

    repeated = 0
    for i, (ti, ei) in enumerate(recs):
        thumbs = {ti}
        for j, (tj, ej) in enumerate(recs):
            if i != j and tj != ti and sim(ei, ej) >= sim_threshold:
                thumbs.add(tj)
        repeated = max(repeated, len(thumbs))

    avatar_face = False
    avatar_matches = False
    if avatar_url:
        p = _download_image(avatar_url, cache / f"avatar_{channel_id}.jpg")
        img = cv2.imread(str(p)) if p else None
        if img is not None:
            af = [f for f in fm.faces(img) if f["area_frac"] >= 0.04]
            avatar_face = bool(af)
            for f in af:
                if f["emb"] is None:
                    continue
                thumbs = {tj for tj, ej in recs if sim(f["emb"], ej) >= sim_threshold}
                if len(thumbs) >= 3:
                    avatar_matches = True
    return {"analysed_thumbs": len(per_thumb),
            "face_thumbs": sum(1 for t in per_thumb if t["faces"] > 0),
            "big_face_thumbs": sum(1 for t in per_thumb if t["big_faces"] > 0),
            "repeated_identity_thumbs": repeated,
            "avatar_face": avatar_face, "avatar_matches_repeated": avatar_matches,
            "per_thumb": per_thumb}


# ------------------------------------------------------------------ pipeline

def run_analysis(niches: list[str] | None = None, queries_per_niche: int = 3, days: int = DEFAULTS["days"],
                 per_query: int = DEFAULTS["per_query"], quota_budget: int = DEFAULTS["quota_budget"],
                 face: bool = True, out_dir: Path | None = None) -> dict:
    niches = niches or list(NICHES)
    out_dir = out_dir or data_dir() / "research"
    cache = out_dir / "outliers_cache"
    cache.mkdir(parents=True, exist_ok=True)
    qs = quota_state(quota_budget)
    q = Quota(qs["allowed"])
    now = datetime.now(timezone.utc)
    after = now - timedelta(days=days)
    result = {"generated": now.astimezone().isoformat(timespec="minutes"), "days": days,
              "quota_before": qs, "discovery": "yt-dlp (sin cupo)", "niches": {}}

    # 1. discovery
    found: dict[str, dict[str, dict]] = {}
    for niche in niches:
        found[niche] = {}
        for query in NICHES[niche][:queries_per_niche]:
            try:
                vids = discover(query, per_query)
            except Exception as e:
                log.warning("yt-dlp %s: %s", query, e)
                continue
            for v in vids:
                found[niche].setdefault(v["id"], v)

    # 2. video details via API
    all_ids = sorted({vid for d in found.values() for vid in d})
    vinfo = api_videos(all_ids, q)

    # 3. channel details via API
    ch_ids = sorted({v["snippet"]["channelId"] for v in vinfo.values()})
    cinfo = api_channels(ch_ids, q)

    def subs_of(cid):
        c = cinfo.get(cid)
        if not c:
            return None
        st = c.get("statistics", {})
        if st.get("hiddenSubscriberCount"):
            return None
        return int(st["subscriberCount"]) if "subscriberCount" in st else None

    videos = []
    for niche, d in found.items():
        for vid, base in d.items():
            v = vinfo.get(vid)
            if not v:
                continue
            sn, st = v["snippet"], v.get("statistics", {})
            pub = sn.get("publishedAt")
            try:
                pdt = datetime.fromisoformat(pub.replace("Z", "+00:00"))
            except Exception:
                continue
            if pdt < after:
                continue
            views = int(st.get("viewCount", 0))
            cid = sn["channelId"]
            subs = subs_of(cid)
            dur = parse_iso_duration(v.get("contentDetails", {}).get("duration"))
            m = outlier_metrics(views, subs, pub, now)
            videos.append({
                "niche": niche, "video_id": vid, "title": sn.get("title", ""), "channel_id": cid,
                "channel": sn.get("channelTitle", ""), "views": views, "subs": subs,
                "published_at": pub, "duration_s": dur, "format": video_format(dur),
                "language": sn.get("defaultAudioLanguage") or sn.get("defaultLanguage"),
                "title_lang": title_language(sn.get("title", "")),
                "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "description": (sn.get("description") or "")[:600],
                "query": base.get("query"), **m,
                "outlier": is_outlier(views, subs),
                "off_niche": off_niche(sn.get("title", "")),
            })

    # 4. faces per candidate channel
    cand_channels = {}
    for v in videos:
        if v["outlier"] and not v["off_niche"]:
            cand_channels.setdefault(v["channel_id"], v["channel"])
    channel_face: dict[str, dict] = {}
    fm = FaceModels() if face else None
    upf = cache / "uploads.json"
    upc = json.loads(upf.read_text(encoding="utf-8")) if upf.exists() else {}
    for i, cid in enumerate(list(cand_channels)[:DEFAULTS["max_channels_face"]]):
        if cid in upc and upc[cid].get("uploads"):
            ups = upc[cid]["uploads"]
        else:
            ups = channel_uploads(cid, DEFAULTS["thumbs_per_channel"], "videos")
            if len(ups) < 4:
                ups += [u for u in channel_uploads(cid, DEFAULTS["thumbs_per_channel"], "shorts")
                        if u["id"] not in {x["id"] for x in ups}]
            ups = ups[:DEFAULTS["thumbs_per_channel"]]
            upc[cid] = {"uploads": ups}
            if i % 10 == 0:
                upf.write_text(json.dumps(upc, ensure_ascii=False), encoding="utf-8")
        avatar = None
        c = cinfo.get(cid)
        if c:
            th = c.get("snippet", {}).get("thumbnails", {})
            avatar = (th.get("high") or th.get("medium") or th.get("default") or {}).get("url")
        info = {"uploads": ups}
        if fm:
            try:
                info.update(analyse_channel_faces(fm, cid, [u["id"] for u in ups], avatar, cache / "thumbs"))
            except Exception as e:
                info["face_error"] = str(e)[:200]
        hints = text_presenter_hints([cand_channels[cid]] + [u["title"] for u in ups]
                                     + [v["title"] for v in videos if v["channel_id"] == cid])
        verdict, why = faceless_verdict(info.get("face_thumbs", 0), info.get("analysed_thumbs", 0),
                                        info.get("repeated_identity_thumbs", 0), info.get("avatar_face", False),
                                        info.get("avatar_matches_repeated", False), hints)
        info.update({"text_hints": hints, "faceless": verdict, "faceless_why": why})
        channel_face[cid] = info
    upf.write_text(json.dumps(upc, ensure_ascii=False), encoding="utf-8")

    for v in videos:
        cf = channel_face.get(v["channel_id"])
        if cf:
            v["faceless"] = cf["faceless"]
            v["faceless_why"] = cf["faceless_why"]
            v["face_stats"] = {k: cf.get(k) for k in ("analysed_thumbs", "face_thumbs", "repeated_identity_thumbs",
                                                       "avatar_face", "avatar_matches_repeated", "text_hints")}

    for niche in niches:
        vs = [v for v in videos if v["niche"] == niche]
        outs = [v for v in vs if v["outlier"]]
        result["niches"][niche] = {
            "found": len(found[niche]), "recent": len(vs), "outliers": len(outs),
            "videos": sorted(outs, key=lambda v: -(v["ratio"] or 0)),
            "spanish": sum(1 for v in vs if spanish(v)),
        }
    result["quota_spent"] = q.spent
    result["channels_face"] = {cid: {k: v for k, v in cf.items() if k != "uploads"} for cid, cf in channel_face.items()}
    return result


def apply_review(result: dict, review: dict) -> dict:
    """Apply a manual review (contact sheets) on top of the automatic faceless verdict.

    review = {"channels": {channel_id: {"faceless": "faceless|dudoso|presentador", "note": "..."}},
              "videos":   {video_id:   {"off_niche": true, "note": "..."}}}
    The automatic verdict is kept in faceless_auto.
    """
    chans = review.get("channels", {})
    vids = review.get("videos", {})
    for d in result["niches"].values():
        for v in d["videos"]:
            v.setdefault("faceless_auto", v.get("faceless"))
            v["title_lang"] = title_language(v.get("title", ""))
            c = chans.get(v["channel_id"])
            if c:
                v["faceless"] = c.get("faceless", v.get("faceless"))
                v["faceless_review"] = c.get("note", "revisión visual")
            x = vids.get(v["video_id"])
            if x and x.get("niche") and x["niche"] != v.get("niche"):
                x = None
            if x:
                if "off_niche" in x:
                    v["off_niche"] = bool(x["off_niche"])
                if x.get("note"):
                    v["review_note"] = x["note"]
    for cid, cf in (result.get("channels_face") or {}).items():
        cf.setdefault("faceless_auto", cf.get("faceless"))
        if cid in chans:
            cf["faceless"] = chans[cid].get("faceless", cf.get("faceless"))
            cf["review_note"] = chans[cid].get("note", "")
    return result


# ------------------------------------------------------------------ patterns + report

TITLE_FORMULAS = [
    ("pregunta (¿...?)", r"¿|\?"),
    ("«cómo / cómo se...»", r"\bc[oó]mo\b"),
    ("«por qué»", r"\bpor qu[eé]\b"),
    ("«así era / así vivían / así se...»", r"\bas[ií] (era|eran|viv|se|es|fue|constru)"),
    ("cifra en el título", r"\b\d{1,4}\b"),
    ("«la historia (de/completa)»", r"\bhistoria\b"),
    ("«documental»", r"\bdocumental"),
    ("«antes de / lo que no te contaron / la verdad»", r"\bantes de\b|no te (han )?contar|la verdad|lo que nadie"),
    ("palabra en MAYÚSCULAS de énfasis", r"\b[A-ZÁÉÍÓÚÑ]{4,}\b"),
    ("«explicado / explicada»", r"explicad"),
]


def title_formulas(titles: list[str]) -> list[tuple[str, int]]:
    out = []
    for name, rx in TITLE_FORMULAS:
        n = sum(1 for t in titles if re.search(rx, t or ""))
        if n:
            out.append((name, n))
    return sorted(out, key=lambda x: -x[1])


def fmt_int(n) -> str:
    if n is None:
        return "oculto"
    return f"{int(n):,}".replace(",", ".")


def fmt_dur(s) -> str:
    if s is None:
        return "?"
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def md_escape(t: str) -> str:
    return (t or "").replace("|", "\\|").replace("\n", " ")


def dedupe_channels(videos: list[dict], max_per_channel: int = 2) -> list[dict]:
    seen: dict[str, int] = {}
    out = []
    for v in videos:
        c = seen.get(v["channel_id"], 0)
        if c >= max_per_channel:
            continue
        seen[v["channel_id"]] = c + 1
        out.append(v)
    return out


def select_top(videos: list[dict], verdicts: tuple[str, ...] = ("faceless",), lang: str = "es",
               top: int = 10, min_views: int = 20_000) -> list[dict]:
    """Top outliers. min_views drops tiny videos whose ratio is huge only because the channel has a handful of subscribers."""
    vs = [v for v in videos if not v.get("off_niche") and v.get("faceless") in verdicts
          and (lang != "es" or spanish(v)) and v.get("views", 0) >= min_views]
    vs.sort(key=lambda v: -((v.get("ratio") or 0) * math.log10(max(v["views"], 10))))
    return dedupe_channels(vs)[:top]


def build_report(result: dict, ideas: dict[str, dict] | None = None, top: int = 10) -> str:
    ideas = ideas or {}
    for d in result["niches"].values():
        for v in d["videos"]:
            v["title_lang"] = title_language(v.get("title", ""))
    L = []
    date = result["generated"][:10]
    L.append(f"# Canales pequeños y faceless con vídeos muy por encima de sus suscriptores ({date})\n")
    L.append("Análisis pedido por el dueño (04-12-2026): canales **faceless** y de **los mismos nichos** que los nuestros. "
             "Solo análisis: no está conectado a la selección automática de temas.\n")
    qb = result.get("quota_before", {})
    L.append(f"- Descubrimiento: {result.get('discovery', 'yt-dlp')} (búsqueda de YouTube filtrada por «este mes» y ordenada por visitas).")
    L.append(f"- Datos: YouTube Data API `videos.list` + `channels.list` (1 unidad por llamada). Cupo gastado en esta pasada: "
             f"**{result.get('quota_spent', 0)} unidades** (antes: {qb.get('used_today', '?')}/{qb.get('daily_limit', '?')} del día PT).")
    L.append(f"- Ventana: vídeos publicados en los últimos {result.get('days', 60)} días.")
    L.append("- Outlier = canal con menos de 100.000 suscriptores **y** (visitas ≥ 10 × suscriptores **o** visitas ≥ 1.000.000). "
             "Ratio = visitas / suscriptores. Orden de la tabla: ratio ponderado por el tamaño (ratio × log10(visitas)), "
             "para que un canal de 20 suscriptores con 3.000 visitas no tape a uno de 2.000 con 1 millón.")
    L.append("- Faceless: detector de caras YuNet + reconocimiento SFace sobre las miniaturas de las últimas ~10 subidas del canal, "
             "más pistas de texto (reacción, vlog, podcast, directo...). Revisión visual de las hojas de miniaturas para los que entran en el informe. "
             "**faceless** = sin presentador repetido; **dudoso** = no se puede asegurar; **presentador** = la misma cara sale en varias miniaturas.\n")
    summary = result.get("summary") or {}
    if summary:
        L.append("## Resumen\n")
        for line in summary.get("lines", []):
            L.append(f"- {line}")
        L.append("")
    for niche, d in result["niches"].items():
        vs = d["videos"]
        top_es = select_top(vs, ("faceless",), "es", top)
        dud = select_top(vs, ("dudoso",), "es", 5)
        L.append(f"## {niche.capitalize()}\n")
        L.append(f"Encontrados {d['found']} vídeos, {d['recent']} recientes, {d.get('spanish', '?')} en español; "
                 f"outliers de canales pequeños: {d['outliers']}.\n")
        if top_es:
            L.append("| # | Título | Canal | Suscriptores | Visitas | Ratio | Visitas/día | Duración | Formato | Faceless |")
            L.append("|---|---|---|---|---|---|---|---|---|---|")
            for i, v in enumerate(top_es, 1):
                link = f"https://youtu.be/{v['video_id']}"
                ch = f"[{md_escape(v['channel'])}](https://www.youtube.com/channel/{v['channel_id']})"
                fl = v.get("faceless", "?")
                if v.get("faceless_review"):
                    fl += " (revisado)"
                L.append(f"| {i} | [{md_escape(v['title'])}]({link}) | {ch} | {fmt_int(v['subs'])} | {fmt_int(v['views'])} | "
                         f"{fmt_int(round(v['ratio'])) if v['ratio'] else '-'}× | {fmt_int(v.get('views_per_day'))} | "
                         f"{fmt_dur(v.get('duration_s'))} | {v['format']} | {fl} |")
            L.append("")
        else:
            L.append("_Sin outliers faceless en español suficientes._\n")
        if dud:
            L.append("Dudosos (en español), por si sirven de referencia:")
            for v in dud:
                L.append(f"- [{md_escape(v['title'])}](https://youtu.be/{v['video_id']}) — {md_escape(v['channel'])}, "
                         f"{fmt_int(v['subs'])} susc., {fmt_int(v['views'])} visitas, {fmt_int(round(v['ratio'])) if v['ratio'] else '-'}× "
                         f"({v.get('faceless_why', '')})")
            L.append("")
        en = select_top(vs, ("faceless",), "all", top)
        en = [v for v in en if not spanish(v)]
        if len(top_es) < 5 and en:
            L.append("**Referencia secundaria en inglés** (el español dio pocos resultados):")
            for v in en[:5]:
                L.append(f"- [{md_escape(v['title'])}](https://youtu.be/{v['video_id']}) — {md_escape(v['channel'])}, "
                         f"{fmt_int(v['subs'])} susc., {fmt_int(v['views'])} visitas, {fmt_int(round(v['ratio'])) if v['ratio'] else '-'}×")
            L.append("")
        base = top_es or dud
        f = title_formulas([v["title"] for v in base])
        if f:
            L.append("Fórmulas de título en estos outliers: " + "; ".join(f"{n} ({c})" for n, c in f) + ".\n")
        durs = [v["duration_s"] for v in base if v.get("duration_s")]
        if durs:
            durs.sort()
            L.append(f"Duración: mediana {fmt_dur(durs[len(durs)//2])}, de {fmt_dur(durs[0])} a {fmt_dur(durs[-1])}.\n")
        ni = ideas.get(niche) or {}
        if ni.get("patterns"):
            L.append("**Patrones observados**")
            for p in ni["patterns"]:
                L.append(f"- {p}")
            L.append("")
        if ni.get("ideas"):
            L.append("**Ideas para nuestro canal (inspiradas, no copiadas)**")
            for p in ni["ideas"]:
                L.append(f"- {p}")
            L.append("")
    if summary.get("general"):
        L.append("## Patrones generales\n")
        for p in summary["general"]:
            L.append(f"- {p}")
        L.append("")
    if summary.get("limits"):
        L.append("## Limitaciones\n")
        for p in summary["limits"]:
            L.append(f"- {p}")
        L.append("")
    return "\n".join(L)
