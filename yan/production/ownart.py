"""Fondos con contenido: imágenes PROPIAS (FLUX en ComfyUI) y carátulas originales de los juegos citados.

Decisión del dueño (23-11-2026): las fuentes se revisan solo como referencia (texto); las imágenes de fondo las
crea la fábrica. La única imagen ajena que se usa es la carátula oficial del juego nombrado, con su crédito.

Nunca lanza por un fallo de red o de ComfyUI: lo que no se consigue queda con el fondo de siempre.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import re
import subprocess
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from . import genclips as gc

log = logging.getLogger("yan.ownart")
UA = {"User-Agent": "YAN/1.0"}
STEAM_CDN = "https://shared.akamai.steamstatic.com/store_item_assets/"
NEGATIVE_DAYS = 7          # a title that was not found is looked up again after a week
# spoken short forms -> the official title
ALIASES = {"gta vi": "Grand Theft Auto VI", "gta 6": "Grand Theft Auto VI", "grand theft auto 6": "Grand Theft Auto VI"}
_TOKEN = r"(?:[A-ZÁÉÍÓÚÑ][\w'’]*|\d{1,4})"
_PHRASE = re.compile(rf"{_TOKEN}(?::?\s+(?:(?:of|the|and|de|del)\s+)?{_TOKEN})+")
# the article must BE a game ("is a 2026 action-adventure game developed by"), not a person, a saga or an award
_GAME = re.compile(r"\bis an?\b[^.]{0,120}\bgame (?:(?:being |originally )?(?:developed|published|created|directed|produced))\b", re.I)
_EDITION = re.compile(r"\b(deluxe|upgrade|soundtrack|edition|bundle|kit|pack|demo|dlc|season pass)\b", re.I)


def _get(url: str, timeout: int = 20) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def _json(url: str, **params):
    return json.loads(_get(url + ("?" + urllib.parse.urlencode(params) if params else "")))


def fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return " ".join(re.findall(r"[a-z0-9]+", t))


# ------------------------------------------------------------------ which games does a line name?
def evidence_text(signals: list[dict]) -> str:
    out = []
    for x in signals or []:
        ex = x.get("extra") or {}
        out.append(x.get("title") or "")
        out += [c if isinstance(c, str) else c.get("text", "") for c in ex.get("claims") or []]
    return "\n".join(out)


def whole_name(phrase: str, evidence: str) -> bool:
    """True if the sources use `phrase` as a complete name at least once: "The Game" only ever appears inside
    "The Game Awards", so it is not one. A subtitle (": ...") or a loose figure may follow."""
    for m in re.finditer(rf"(?<!\w){re.escape(phrase)}(?!\w)", evidence, re.I):
        before, after = evidence[:m.start()], evidence[m.end():]
        if re.search(r"[A-ZÁÉÍÓÚÑ][\w'’]*\s$", before) and not re.search(r"(?:^|[.!?:/«\"]\s*)\w+\s$", before):
            continue            # "Resident Evil Requiem" for "Evil Requiem"
        if re.match(r"\s+(?:(?:of|the|and)\s+)?[A-ZÁÉÍÓÚÑ]", after) or re.match(r"\s+\d+:", after):
            continue            # "The Game Awards" for "The Game"
        return True
    return False


def candidates(line: str, evidence: str) -> list[str]:
    """Possible game titles in a spoken line: 2+ capitalised/number tokens that the sources also name."""
    ev, found = f" {fold(evidence)} ", []
    for alias, title in ALIASES.items():
        if f" {alias} " in f" {fold(line)} ":
            found.append(title)
    for m in _PHRASE.finditer(line or ""):
        words = m.group(0).split()
        # the sentence's first word may be glued to the title ("Entre Control Resonant"): try every sub-phrase
        for a in range(len(words)):
            for b in range(len(words), a + 1, -1):
                p = " ".join(words[a:b]).strip(":")
                if fold(p) in ALIASES:
                    found.append(ALIASES[fold(p)])
                elif f" {fold(p)} " in ev and whole_name(p, evidence):
                    found.append(p)
    return sorted(dict.fromkeys(found), key=lambda p: -len(p))


def same_title(wanted: str, official: str) -> bool:
    w, o = fold(wanted), fold(official)
    if w == o:
        return True
    # "Ace Combat 8" -> "ACE COMBAT 8: WINGS OF THEVE" (numbered entry + subtitle), never an edition or DLC
    return bool(re.search(r"\d$", w)) and len(w.split()) >= 2 and o.startswith(w + " ") and ":" in official \
        and not _EDITION.search(official)


# ------------------------------------------------------------------ official covers
def _steam(title: str) -> dict | None:
    items = _json("https://store.steampowered.com/api/storesearch/", term=title, l="spanish", cc="ES").get("items") or []
    hit = next((i for i in items if i.get("type") == "app" and same_title(title, i.get("name", ""))), None)
    if not hit:
        return None
    req = {"ids": [{"appid": hit["id"]}], "context": {"language": "spanish", "country_code": "ES"},
           "data_request": {"include_assets": True, "include_basic_info": True}}
    item = _json("https://api.steampowered.com/IStoreBrowseService/GetItems/v1/",
                 input_json=json.dumps(req))["response"]["store_items"][0]
    a, info = item.get("assets") or {}, item.get("basic_info") or {}
    name = a.get("library_capsule_2x") or a.get("library_capsule") or a.get("header_2x") or a.get("header")
    if not name or not a.get("asset_url_format"):
        return None
    pub = ", ".join(p["name"] for p in (info.get("publishers") or [])[:1])
    return {"title": item["name"], "url": STEAM_CDN + a["asset_url_format"].replace("${FILENAME}", name),
            "about": info.get("short_description") or "",
            "credit": f"carátula de {item['name']} © {pub or 'su editora'} (Steam)"}


def _wikipedia(title: str) -> dict | None:
    d = _json("https://en.wikipedia.org/w/api.php", action="query", prop="pageimages|extracts", piprop="original",
              pilicense="any", exintro=1, explaintext=1, format="json", redirects=1, titles=title)
    page = next(iter(d["query"]["pages"].values()))
    intro = (page.get("extract") or "")[:300]
    if fold(page.get("title", "")) != fold(title) or not _GAME.search(intro) or not page.get("original") \
            or page["original"]["source"].split("?")[0].lower().endswith(".svg"):
        return None
    return {"title": page["title"], "url": page["original"]["source"].split("?")[0], "about": page["extract"][:500],
            "credit": f"carátula de {page['title']} © su editora (Wikipedia)"}


def find_cover(title: str, cache: Path) -> dict | None:
    """{title, path, about, credit} of the official cover, or None. Cached on disk (also the misses)."""
    cache.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1(fold(title).encode()).hexdigest()[:16]
    meta, img = cache / f"{h}.json", cache / f"{h}.img"
    if meta.exists():
        d = json.loads(meta.read_text(encoding="utf-8"))
        if d.get("miss"):
            if time.time() - d["miss"] < NEGATIVE_DAYS * 86400:
                return None
        elif img.exists():
            return {**d, "path": str(img)}
    found, errors = None, 0
    # Wikipedia only for the listed games that are not on Steam: it throttles mass lookups
    for source in (_steam, _wikipedia) if title in ALIASES.values() else (_steam,):
        try:
            found = source(title)
            if found:
                img.write_bytes(_get(found["url"], 60))
                Image.open(img).verify()
                break
        except Exception as e:
            errors += 1
            found = None
            log.warning("carátula %s (%s): %s", title, source.__name__, str(e)[:150])
    if not found:
        img.unlink(missing_ok=True)
        if not errors:        # a network failure is not a "this game has no cover"
            meta.write_text(json.dumps({"miss": time.time(), "title": title}), encoding="utf-8")
        return None
    meta.write_text(json.dumps(found, ensure_ascii=False), encoding="utf-8")
    return {**found, "path": str(img)}


def blurred(cover: Path, out: Path, size: tuple[int, int]) -> Path:
    """Backdrop when there is no generated image: the cover itself, out of focus."""
    if not out.exists():
        im = ImageOps.fit(Image.open(cover).convert("RGB"), size, Image.LANCZOS)
        ImageEnhance.Brightness(im.filter(ImageFilter.GaussianBlur(size[1] // 28))).enhance(0.8).save(out, quality=90)
    return out


# ------------------------------------------------------------------ our own images
ASK = """You design ORIGINAL background illustrations for a video. For each spoken line write ONE English image prompt
(15-40 words) showing a concrete place, object or action that fits what the line says. Use the REFERENCE only to learn
the setting, mood, era and genre. Write in ENGLISH. Rules: nothing that carries writing (screens, signs, posters, books,
boards, cards, packaging, shopfronts, arcade machines, neon streets); prefer nature, architecture, objects, stages,
vehicles and interiors without signs; no real people and no close-up faces; no names of games,
brands, studios or characters, and no recognisable characters, costumes, covers or scenes from them: invent new ones.
Every prompt must be different from the others (place, framing, colours).
Return JSON only: {"prompts": ["...", ...]} with exactly %d strings, same order as the lines."""


# FLUX paints gibberish letters on anything that usually carries writing (seen 23-11: shop signs, whiteboards)
_WRITING = re.compile(r"\b(?:digital |giant |large |multiple )*(?:screens?|monitors?|displays?|billboards?|signs?|signage|banners?|"
                      r"posters?|whiteboards?|blackboards?|chalkboards?|scoreboards?|notes|labels?|logos?|text|lettering)\b", re.I)
_SPANISH = re.compile(r"[áéíóúñ]|\b(?:una?|de|del|con|los|las|para|y|en)\b", re.I)


def scrub(prompt: str, names: list[str]) -> str:
    """Take titles, brands and writing surfaces out of a prompt, whatever the LLM did."""
    prompt = _WRITING.sub("glowing lights", prompt)
    for n in sorted({x for x in names if x}, key=len, reverse=True):
        prompt = re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", "", prompt, flags=re.I)
    return re.sub(r"\s+([,.])", r"\1", re.sub(r"\s{2,}", " ", prompt)).strip(" ,.")


def make_prompts(lines: list[str], refs: list[str], names: list[str], llm: Callable[[str], str] | None,
                 fallbacks: list[str] | None = None, chunk: int = 6) -> list[str]:
    """One prompt per line; refs[i] is that line's reference text. '' = no usable prompt for that line."""
    fallbacks = fallbacks or [""] * len(lines)
    out: list[str] = []
    for a in range(0, len(lines), chunk):
        part, got = lines[a:a + chunk], None
        if llm:
            payload = [{"line": x, "reference": r[:400]} for x, r in zip(part, refs[a:a + chunk])]
            for _ in range(2):
                try:
                    raw = llm(ASK % len(part) + "\n\n" + json.dumps(payload, ensure_ascii=False))
                    p = json.loads(raw[raw.index("{"): raw.rindex("}") + 1]).get("prompts")
                    if isinstance(p, list) and len(p) == len(part) and all(
                            isinstance(x, str) and x.strip() and not _SPANISH.search(x) for x in p):
                        got = p
                        break
                except (ValueError, AttributeError, OSError) as e:
                    log.warning("prompts de imagen no válidos: %s", str(e)[:120])
        out += [scrub(x, names) for x in (got or fallbacks[a:a + chunk])]
    return out


def generate_stills(prompts: list[str], cfg: gc.GenClipsConfig, outdir: Path, size: tuple[int, int],
                    budget: int = 900, client: gc.ComfyClient | None = None) -> tuple[list[Path | None], str]:
    """One image per prompt through the channel's still workflow. Resumable; returns (paths, problem)."""
    outdir.mkdir(parents=True, exist_ok=True)
    res: list[Path | None] = [None] * len(prompts)
    client = client or gc.ComfyClient(cfg.url)
    try:
        wf = gc.load_template(cfg.still_workflow)
        lic = gc.check_licenses(cfg, [wf])
        if lic:
            return res, "licencia: " + "; ".join(lic)
        client.system_stats()
    except (gc.GenClipsError, OSError, ValueError) as e:
        return res, str(e)
    problem, t0, fails = "", time.monotonic(), 0
    try:
        for i, p in enumerate(prompts):
            if not p:
                continue
            full = f"{p}, {cfg.style}, plain unmarked surfaces".strip(", ")
            key = hashlib.sha256(json.dumps([full, size, cfg.steps_still, wf], sort_keys=True).encode()).hexdigest()[:16]
            dst = outdir / f"{key}.png"
            if dst.exists() and dst.stat().st_size:
                res[i] = dst
                continue
            left = budget - (time.monotonic() - t0)
            if left < 10 or fails >= 3:
                problem = problem or "presupuesto de tiempo agotado"
                break
            try:
                pid = client.submit(gc.fill_template(wf, {
                    "prompt": full, "negative": cfg.negative, "seed": int(key[:8], 16), "width": size[0],
                    "height": size[1], "steps_still": cfg.steps_still, "prefix": f"yan/bg_{key}"}))
                imgs = gc.output_files(client.wait(pid, min(240, left)), (".png", ".jpg", ".webp"))
                if not imgs:
                    raise gc.GenClipsError("el workflow no devolvió ninguna imagen")
                res[i] = client.download(imgs[0], dst)
                fails = 0
            except (gc.GenClipsError, OSError, KeyError, ValueError) as e:
                fails += 1
                problem = str(e)
                log.warning("imagen %d falló: %s", i, e)
    finally:
        client.free()
    return res, problem


def thumbnail_still(script: dict, signals: list[dict], cfg: dict, gc_cfg: gc.GenClipsConfig,
                    llm: Callable[[str], str] | None, cache: Path, budget: int = 180,
                    frame: tuple[int, int] = (1280, 720), layout: str = "left") -> Path | None:
    """Generate a dedicated thumbnail image in the requested orientation, leaving room where
    visuals.thumbnail / short_thumbnail put the headline (Shorts: top; long: depends on `layout`)."""
    title = str(script.get("title") or "historia del vídeo")
    headline = str(script.get("thumbnail_text") or "")
    line = (f"Imagen editorial original para la miniatura de un vídeo sobre {title}. "
            f"Idea central: {headline}. Elige una sola escena u objeto que represente el tema con fuerza visual.")
    refs = evidence_text(signals)[:2400]
    base = "Cinematic editorial illustration of one striking scene representing a documentary story, "
    if frame[1] > frame[0]:
        direction = ("portrait 9:16 thumbnail composition, one big clear focal subject in the lower two thirds, "
                     "upper third darker sky or background, uncluttered, for a headline")
    elif layout == "band":
        direction = ("wide 16:9 thumbnail composition, one big clear focal subject in the upper half, "
                     "darker uncluttered ground in the lower part for a headline")
    elif layout == "center":
        direction = ("wide 16:9 thumbnail composition, dramatic wide scene, subjects at the left and right edges, "
                     "calmer middle area for a headline")
    else:
        direction = ("wide 16:9 thumbnail composition, one big clear focal subject on the right half, "
                     "leave the left half darker and uncluttered for a headline")
    fallback = base + direction
    names = list(cfg.get("banned_names") or [])
    prompt = make_prompts([line], [refs], names, llm, [fallback], chunk=1)[0]
    prompt = scrub(prompt + ", " + direction + ", vivid saturated colours, dramatic lighting, high contrast, "
                   "no text, no letters, no logo, no watermark", names)
    image_cfg = dataclasses.replace(gc_cfg, style=cfg.get("thumbnail_style") or cfg.get("style") or gc_cfg.style)
    paths, problem = generate_stills([prompt], image_cfg, cache, frame, budget)
    if problem:
        log.warning("miniatura dedicada: %s", problem[:180])
    return paths[0] if paths else None


def animate(stills: list[tuple[int, Path, str]], cfg: gc.GenClipsConfig, outdir: Path, landscape: bool, budget: int,
            steps: int = 16, client: gc.ComfyClient | None = None) -> dict[int, Path]:
    """{scene: clip} for (scene, still, prompt): each still moves for ~3.4 s and plays back and forth, so it never jumps.
    960x544 takes ~50 s on the RTX 5080 (1280x704 took 260 s); 832x480 falls apart. Resumable; what fails stays a still."""
    out: dict[int, Path] = {}
    outdir.mkdir(parents=True, exist_ok=True)
    client = client or gc.ComfyClient(cfg.url)
    w, h = (960, 544) if landscape else (544, 960)
    big = (1920, 1080) if landscape else (1080, 1920)
    try:
        wf = gc.load_template(cfg.video_workflow)
        if gc.check_licenses(cfg, [wf]):
            return out
        client.system_stats()
    except (gc.GenClipsError, OSError, ValueError) as e:
        log.warning("animación no disponible: %s", str(e)[:150])
        return out
    t0, fails = time.monotonic(), 0
    try:
        for i, still, prompt in stills:
            key = hashlib.sha256(json.dumps([still.name, prompt, w, h, steps, wf], sort_keys=True).encode()).hexdigest()[:16]
            dst = outdir / f"{key}.mp4"
            if dst.exists() and dst.stat().st_size:
                out[i] = dst
                continue
            left = budget - (time.monotonic() - t0)
            if left < 40 or fails >= 3:
                log.info("animaciones: %d de %d (tiempo agotado o ComfyUI falla); el resto, imagen con cámara", len(out), len(stills))
                break
            try:
                img = client.upload_image(still)
                pid = client.submit(gc.fill_template(wf, {
                    "prompt": prompt, "negative": cfg.negative, "seed": int(key[:8], 16), "width": w, "height": h,
                    "steps_video": steps, "steps_still": cfg.steps_still, "frames": 81, "fps": 24, "image": img, "prefix": f"yan/an_{key}"}))
                vids = gc.output_files(client.wait(pid, min(300, max(left, 60))), (".mp4", ".webm", ".mov"))
                if not vids:
                    raise gc.GenClipsError("el workflow no devolvió vídeo")
                raw = client.download(vids[0], outdir / f"{key}_raw{Path(vids[0]['filename']).suffix}")
                tmp = outdir / f"{key}.part.mp4"
                vf = (f"[0:v]scale={big[0]}:{big[1]}:force_original_aspect_ratio=increase:flags=lanczos,crop={big[0]}:{big[1]},fps=30,"
                      "setsar=1,split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]")
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw), "-filter_complex", vf, "-map", "[v]", "-an",
                                "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p", str(tmp)], check=True)
                tmp.replace(dst)
                raw.unlink(missing_ok=True)
                out[i] = dst
                fails = 0
            except (gc.GenClipsError, subprocess.CalledProcessError, OSError, KeyError, ValueError) as e:
                fails += 1
                log.warning("animación de la escena %d: %s", i, str(e)[:150])
    finally:
        client.free()
    return out


def pick_cover(hits: dict[str, dict], spec: dict) -> dict | None:
    """The cover for a scene: the game on its headline; else the line's only game. Several games and none on the
    headline ("GTA 6 8, Control Resonant 6...") = no cover, never the wrong one."""
    head = f" {fold(' '.join(str(spec.get(k) or '') for k in ('big', 'small', 'kicker')))} "
    for title, c in hits.items():
        names = [fold(title)] + [a for a, full in ALIASES.items() if full == title]
        if any(f" {x} " in head for x in names):
            return c
    return next(iter(hits.values())) if len(hits) == 1 else None


# ------------------------------------------------------------------ everything together
def build(lines: list[str], specs: list[dict], taken: set[int], signals: list[dict], cfg: dict,
          gc_cfg: gc.GenClipsConfig, llm: Callable[[str], str] | None, run_dir: Path, cache: Path,
          landscape: bool, client: gc.ComfyClient | None = None) -> tuple[list[dict | None], dict]:
    """One media entry (or None) per scene. `taken` = scenes that already have an AI clip."""
    n = len(specs)
    media: list[dict | None] = [None] * n
    size = (1344, 768) if landscape else (768, 1344)
    ev = evidence_text(signals)
    covers: dict[str, dict | None] = {}
    per_scene: dict[int, dict] = {}
    used: dict[str, int] = {}
    idx = [i for i in range(n) if i < len(lines) and not specs[i].get("_outro") and not specs[i].get("_loop")]
    if cfg.get("covers", True):
        for i in idx:
            hits: dict[str, dict] = {}
            for t in candidates(lines[i], ev):
                if t not in covers and len(covers) < int(cfg.get("max_lookups", 40)):
                    covers[t] = find_cover(t, cache)
                if covers.get(t):
                    hits[covers[t]["title"]] = covers[t]
            c = pick_cover(hits, specs[i])
            if c and used.get(c["title"], 0) < int(cfg.get("max_per_cover", 6)):
                per_scene[i] = c
                used[c["title"]] = used.get(c["title"], 0) + 1
    found = {c["title"]: c for c in covers.values() if c}
    names = list(found) + list(covers) + list(ALIASES) + list(cfg.get("banned_names", []))
    if cfg.get("style"):      # e.g. without the "neon" of the AI clips, which makes FLUX paint signs
        gc_cfg = dataclasses.replace(gc_cfg, style=cfg["style"])
    want = [i for i in idx if i not in taken][: int(cfg.get("max_images", 60))]
    paths, problem, prompts = [], "", []
    if cfg.get("images", True) and want:
        refs = [(per_scene.get(i) or {}).get("about", "") for i in want]
        prompts = make_prompts([lines[i] for i in want], refs, names, llm, [specs[i].get("query") or "" for i in want])
        paths, problem = generate_stills(prompts, gc_cfg, cache / "stills", size, int(cfg.get("budget", 900)), client)
    for i, p in zip(want, paths):
        if p:
            media[i] = {"kind": "image", "path": str(p), "provider": "ownart", "any_scene": True,
                        "credit": cfg.get("credit", "imágenes generadas con IA")}
    for i, c in per_scene.items():
        if i in taken:
            continue
        if media[i] is None:
            b = blurred(Path(c["path"]), cache / f"{Path(c['path']).stem}_{size[0]}.jpg", size)
            media[i] = {"kind": "image", "path": str(b), "provider": "ownart-cover", "any_scene": True, "credit": ""}
        media[i].update(cover=c["path"], cover_title=c["title"],
                        credit="; ".join(x for x in (media[i]["credit"], c["credit"]) if x))
    for i in range(1, n):      # the loop line repeats the opening picture
        if specs[i].get("_loop") and media[0] and i not in taken:
            media[i] = dict(media[0])
    report = {"images": sum(1 for p in paths if p), "wanted": len(want), "covers": sorted(found), "problem": problem,
              "cover_scenes": {i: c["title"] for i, c in per_scene.items()}, "prompts": dict(zip(want, prompts))}
    (run_dir / "ownart.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return media, report
