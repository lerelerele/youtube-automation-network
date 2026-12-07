"""Background media for scenes. All optional; with none configured, scenes use animated gradients.

| provider | cost | needs                     | licence / obligation                                         |
|----------|------|---------------------------|--------------------------------------------------------------|
| local    | 0 €  | files in assets/broll     | whatever you put there (your footage, licensed clips)        |
| pexels_video / pixabay_video | 0 € | same free keys as photos | stock VIDEO b-roll, credited in the description |
| pexels   | 0 €  | free key PEXELS_API_KEY   | Pexels licence: free use, credit appreciated (we credit)      |
| pixabay  | 0 €  | free key PIXABAY_API_KEY  | Pixabay Content Licence; API terms: download, don't hotlink   |
| comfyui  | 0 €  | local ComfyUI + GPU       | your own SDXL/Flux workflow; check the model's licence       |

Queries come from each beat's `visual.query` (English stock keywords). Results are cached on
disk by query, so re-runs and resumed runs do not spend API calls.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import time
import urllib.parse
import urllib.request
from pathlib import Path

UA = {"User-Agent": "YAN/1.0"}


def _get(url, headers=None, timeout=30) -> bytes:
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Provider:
    name = "base"

    def __init__(self, cfg: dict, cache: Path):
        self.cfg, self.cache = cfg, cache

    def available(self) -> tuple[bool, str]:
        return False, "n/a"

    def fetch(self, query: str, orientation: str, seed: int) -> dict | None:  # pragma: no cover
        raise NotImplementedError

    kind = "image"

    def _store(self, query, orientation, data: bytes, meta: dict) -> dict:
        h = hashlib.sha1(f"{self.name}|{query}|{orientation}|{meta.get('id')}".encode()).hexdigest()[:16]
        p = self.cache / f"{self.name}_{h}.{'mp4' if self.kind == 'video' else 'jpg'}"
        meta = {**meta, "kind": self.kind}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        meta = {**meta, "path": str(p), "provider": self.name, "query": query}
        p.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        return meta


class Pexels(Provider):
    name = "pexels"

    def available(self):
        return (True, "ok") if os.environ.get("PEXELS_API_KEY") else (False, "set PEXELS_API_KEY (free)")

    def parse(self, data: dict) -> list[dict]:
        return [{"id": p["id"], "url": p["src"].get("large2x") or p["src"]["original"], "page": p["url"],
                 "author": p.get("photographer", ""), "credit": f"Foto: {p.get('photographer', '')} (Pexels)"}
                for p in data.get("photos", [])]

    def fetch(self, query, orientation, seed):
        q = urllib.parse.urlencode({"query": query, "orientation": orientation, "per_page": 8})
        hits = self.parse(json.loads(_get(f"https://api.pexels.com/v1/search?{q}",
                                          {"Authorization": os.environ["PEXELS_API_KEY"]})))
        if not hits:
            return None
        h = random.Random(seed).choice(hits[:5])
        return self._store(query, orientation, _get(h["url"]), h)


class Pixabay(Provider):
    name = "pixabay"

    def available(self):
        return (True, "ok") if os.environ.get("PIXABAY_API_KEY") else (False, "set PIXABAY_API_KEY (free)")

    def parse(self, data: dict) -> list[dict]:
        return [{"id": h["id"], "url": h["largeImageURL"], "page": h["pageURL"], "author": h.get("user", ""),
                 "credit": f"Imagen: {h.get('user', '')} (Pixabay)"} for h in data.get("hits", [])]

    def fetch(self, query, orientation, seed):
        q = urllib.parse.urlencode({"key": os.environ["PIXABAY_API_KEY"], "q": query[:100], "image_type": "photo",
                                    "orientation": "vertical" if orientation == "portrait" else "horizontal",
                                    "safesearch": "true", "per_page": 10})
        hits = self.parse(json.loads(_get(f"https://pixabay.com/api/?{q}")))
        if not hits:
            return None
        h = random.Random(seed).choice(hits[:5])
        return self._store(query, orientation, _get(h["url"]), h)


def _pick_file(files: list[dict], orientation: str) -> dict | None:
    """Smallest file that still covers the frame (>=1280 on the long side), else the largest."""
    fs = [f for f in files if f.get("link") and (f.get("file_type") in (None, "video/mp4"))]
    if not fs:
        return None
    long_side = lambda f: max(f.get("width") or 0, f.get("height") or 0)
    ok = [f for f in fs if 1280 <= long_side(f) <= 2200]
    return min(ok, key=long_side) if ok else max(fs, key=long_side)


class PexelsVideo(Provider):
    """Stock video b-roll. Same free key as photos (200 requests/hour, 20,000/month by default)."""
    name, kind = "pexels_video", "video"

    def available(self):
        return (True, "ok") if os.environ.get("PEXELS_API_KEY") else (False, "set PEXELS_API_KEY (free)")

    def parse(self, data: dict, orientation: str) -> list[dict]:
        out = []
        for v in data.get("videos", []):
            f = _pick_file(v.get("video_files", []), orientation)
            if f and 4 <= (v.get("duration") or 0) <= 60:
                who = (v.get("user") or {}).get("name", "")
                out.append({"id": v["id"], "url": f["link"], "page": v.get("url", ""), "author": who,
                            "duration": v.get("duration"), "credit": f"Vídeo: {who} (Pexels)"})
        return out

    def fetch(self, query, orientation, seed):
        q = urllib.parse.urlencode({"query": query, "orientation": orientation, "per_page": 10, "size": "medium"})
        hits = self.parse(json.loads(_get(f"https://api.pexels.com/videos/search?{q}",
                                          {"Authorization": os.environ["PEXELS_API_KEY"]})), orientation)
        if not hits:
            return None
        h = random.Random(seed).choice(hits[:6])
        return self._store(query, orientation, _get(h["url"], timeout=120), h)


class PixabayVideo(Provider):
    name, kind = "pixabay_video", "video"

    def available(self):
        return (True, "ok") if os.environ.get("PIXABAY_API_KEY") else (False, "set PIXABAY_API_KEY (free)")

    def parse(self, data: dict) -> list[dict]:
        out = []
        for h in data.get("hits", []):
            vs = h.get("videos", {})
            f = vs.get("medium") or vs.get("large") or vs.get("small") or {}
            if f.get("url") and 4 <= (h.get("duration") or 0) <= 60:
                out.append({"id": h["id"], "url": f["url"], "page": h.get("pageURL", ""), "author": h.get("user", ""),
                            "duration": h.get("duration"), "credit": f"Vídeo: {h.get('user', '')} (Pixabay)"})
        return out

    def fetch(self, query, orientation, seed):
        q = urllib.parse.urlencode({"key": os.environ["PIXABAY_API_KEY"], "q": query[:100], "safesearch": "true", "per_page": 10})
        hits = self.parse(json.loads(_get(f"https://pixabay.com/api/videos/?{q}")))
        if not hits:
            return None
        h = random.Random(seed).choice(hits[:6])
        return self._store(query, orientation, _get(h["url"], timeout=120), h)


class LocalFolder(Provider):
    """Your own clips/photos: assets/broll/<anything>.mp4|jpg|png. A file is used when one of the query
    words appears in its name (e.g. 'data center servers' matches 'servers_blue.mp4')."""
    name = "local"

    def _dir(self):
        return Path(self.cfg.get("broll_dir", "assets/broll"))

    def available(self):
        d = self._dir()
        return (True, "ok") if d.is_dir() and any(d.iterdir()) else (False, f"no files in {d}")

    def fetch(self, query, orientation, seed):
        words = [w for w in query.lower().split() if len(w) > 2]
        hits = [p for p in sorted(self._dir().iterdir())
                if p.suffix.lower() in (".mp4", ".mov", ".webm", ".jpg", ".jpeg", ".png", ".webp")
                and any(w in p.stem.lower() for w in words)]
        if not hits:
            return None
        p = random.Random(seed).choice(hits)
        return {"id": p.name, "path": str(p), "provider": self.name, "query": query, "credit": "",
                "kind": "video" if p.suffix.lower() in (".mp4", ".mov", ".webm") else "image"}


class ComfyUI(Provider):
    """Runs YOUR ComfyUI API-format workflow (export with 'Save (API)'). Every string "%PROMPT%"
    is replaced by the query, every "%SEED%" by an integer seed, "%WIDTH%"/"%HEIGHT%" by the size."""
    name = "comfyui"

    def _url(self):
        return self.cfg.get("comfyui_url", "http://127.0.0.1:8188").rstrip("/")

    def available(self):
        wf = self.cfg.get("comfyui_workflow")
        if not wf or not Path(wf).exists():
            return False, "set [visuals] comfyui_workflow to an API-format workflow JSON"
        try:
            _get(self._url() + "/system_stats", timeout=3)
            return True, "ok"
        except OSError as e:
            return False, f"ComfyUI not reachable at {self._url()}: {e}"

    @staticmethod
    def fill(obj, values: dict):
        if isinstance(obj, dict):
            return {k: ComfyUI.fill(v, values) for k, v in obj.items()}
        if isinstance(obj, list):
            return [ComfyUI.fill(v, values) for v in obj]
        if isinstance(obj, str) and obj in values:
            return values[obj]
        if isinstance(obj, str):
            for k, v in values.items():
                obj = obj.replace(k, str(v))
        return obj

    def fetch(self, query, orientation, seed):
        w, h = (832, 1472) if orientation == "portrait" else (1472, 832)
        style = self.cfg.get("comfyui_style", "cinematic photo, dramatic light, high detail, no text, no logos")
        wf = json.loads(Path(self.cfg["comfyui_workflow"]).read_text(encoding="utf-8"))
        wf = self.fill(wf, {"%PROMPT%": f"{query}, {style}", "%SEED%": seed, "%WIDTH%": w, "%HEIGHT%": h})
        body = json.dumps({"prompt": wf}).encode()
        req = urllib.request.Request(self._url() + "/prompt", data=body, headers={"Content-Type": "application/json"})
        pid = json.loads(urllib.request.urlopen(req, timeout=30).read())["prompt_id"]
        t0 = time.time()
        while time.time() - t0 < int(self.cfg.get("comfyui_timeout", 600)):
            hist = json.loads(_get(f"{self._url()}/history/{pid}"))
            if pid in hist:
                for node in hist[pid].get("outputs", {}).values():
                    for im in node.get("images", []):
                        q = urllib.parse.urlencode({"filename": im["filename"], "subfolder": im.get("subfolder", ""),
                                                    "type": im.get("type", "output")})
                        data = _get(f"{self._url()}/view?{q}")
                        return self._store(query, orientation, data, {"id": f"{pid}", "credit": "",
                                                                      "author": "generated locally"})
                return None
            time.sleep(1.5)
        raise TimeoutError("ComfyUI did not finish in time")


PROVIDERS = {"local": LocalFolder, "pexels_video": PexelsVideo, "pixabay_video": PixabayVideo, "comfyui": ComfyUI,
             "pexels": Pexels, "pixabay": Pixabay}


def get_backgrounds(queries: list[str], providers: list[str], cfg: dict, cache: Path, orientation: str,
                    seed: int) -> tuple[list[dict | None], list[dict]]:
    """One background (or None) per query, trying providers in order. Returns (results, status)."""
    active, status = [], []
    for name in providers:
        if name not in PROVIDERS:
            status.append({"provider": name, "ok": False, "reason": "unknown provider"})
            continue
        p = PROVIDERS[name](cfg, cache)
        ok, why = p.available()
        status.append({"provider": name, "ok": ok, "reason": why})
        if ok:
            active.append(p)
    out = []
    for i, q in enumerate(queries):
        got = None
        if q:
            for p in active:
                try:
                    got = p.fetch(q, orientation, seed + i)
                except Exception as e:  # a failing provider must not stop the video
                    status.append({"provider": p.name, "ok": False, "reason": f"{q}: {type(e).__name__}: {e}"[:200]})
                    got = None
                if got:
                    break
        out.append(got)
    return out, status
