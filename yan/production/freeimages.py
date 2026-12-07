"""Free-licence pictures of what each line talks about: the person, the spacecraft, the planet, the car...

Owner, 24-11-2026: «si hablas de una persona pon imágenes de uso libre de esa persona, si no pon animaciones... y así con
todo, no dejes fondos sosos». What has no free picture gets our own art (production/ownart.py), animated when there is time.

How a picture is tied to the right thing (searching by name finds namesakes: "Giuseppe Colombo" was also a politician):
  line -> the model names the subject as a Wikipedia title -> Wikipedia gives its description and Wikidata item -> the
  model confirms that description fits the story -> pictures from that item (P18), its article and its Commons category.

Licences (Wikimedia Commons, read per file):
  public domain, CC0, CC BY      used as a full background or a card, credited
  CC BY-SA                       only as an untouched card (no crop, no tint, no blur), credited
  anything else (NC, ND, fair use, unknown)   never
Never raises: what cannot be found is None.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from PIL import Image

from .ownart import blurred, fold

log = logging.getLogger("yan.freeimages")
UA = {"User-Agent": "YAN-factory/1.0 (personal video tool; low volume)"}
COMMONS = "https://commons.wikimedia.org/w/api.php"
MIN_SIDE = 480
# maps, logos, signatures... say nothing as a picture, and files about the subject's street, plaque or stamp are not the subject
_BAD_FILE = re.compile(r"logo|icon|map|mapa|diagram|chart|graph|signature|firma|coat of arms|flag|bandera|stamp|sello|plaque|targa|"
                       r"stolperstein|street|via |calle|locator|symbol|seal|\.svg$|\.pdf$|\.tiff?$|\.gif$|\.ogv$|\.webm$|screenshot|"
                       r"transparent|anaglyph|cover|poster|statue|grave|tomb|medal|coin|symposium|meeting|conference|"
                       r"magnetic field|heat ?flow|composition|topo|gravity anomal|spectr|plot|instruments|timeline|comparison|"
                       r"filters? \d|trajectory|issue|cutaway|cutway|schematic|drawing", re.I)


class Throttled(OSError):
    """Wikimedia asked us to slow down and kept asking: no more requests in this video."""


_state = {"last": 0.0, "hits": 0, "files": 0}
MAX_FILES = 50        # new pictures per video; the ones already on disk do not count
DOWNLOAD_GAP = 15.0   # picture files: ~8 every 2 minutes is what they allow an anonymous tool (measured 24-11)
GAP = 2.5            # seconds between requests: this is a guest on their servers


def reset() -> None:
    _state["hits"] = _state["files"] = 0


def _fetch(url: str, limit: int = 25_000_000, timeout: int = 60, gap: float = GAP) -> bytes:
    if _state["hits"] >= 3:
        raise Throttled("Wikimedia pide ir más despacio: no se pide nada más en este vídeo")
    for k in range(2):
        wait = gap - (time.monotonic() - _state["last"])
        if wait > 0:
            time.sleep(wait)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as resp:
                return resp.read(limit)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            _state["hits"] += 1
            if k or _state["hits"] >= 3:
                raise Throttled(f"429 de Wikimedia ({_state['hits']})") from None
            pause = e.headers.get("Retry-After") or ""
            # the wait they ask for, whole: asking again before it ends is what keeps the block going (24-11)
            time.sleep(min(300, max(20, int(pause) + 5 if pause.isdigit() else 60)))
        finally:
            _state["last"] = time.monotonic()
    raise Throttled("429 de Wikimedia")


def _json(url: str, **params) -> dict:
    q = urllib.parse.urlencode({"format": "json", "formatversion": "2", "maxlag": "5", **params})
    return json.loads(_fetch(f"{url}?{q}", timeout=40))


def licence_kind(short: str) -> str | None:
    """'free' (any use with credit), 'intact' (share-alike: only untouched) or None (not usable)."""
    s = (short or "").lower()
    if re.search(r"\bnc\b|\bnd\b|noncommercial|non-commercial|no ?deriv|fair use|all rights", s):
        return None
    if "public domain" in s or "cc0" in s or "no restrictions" in s or s.startswith("pd"):
        return "free"
    if re.match(r"cc[ -]by[ -]sa\b", s):
        return "intact"
    if re.match(r"cc[ -]by\b", s):
        return "free"
    return None


# ------------------------------------------------------------------ which thing is each line about?
ASK = """SUBJECTS
You choose what the viewer should SEE while each line of a Spanish video is spoken.
STORY: {title}

For every line list the concrete, photographable things it talks about, most important first, at most 3, each as the exact title
of its ENGLISH Wikipedia article: people by full name, spacecraft, rockets, planets, stars, places, buildings, vehicles, devices,
animals, products, games, artworks. ALWAYS include every person, planet, spacecraft or vehicle named in the line, even when it is
not the main topic. "the mission", "the probe", "he", "that planet" mean whatever the story and the lines before are about. Use the
full disambiguated title when the plain name is ambiguous ("Mercury (planet)", not "Mercury"). Never
list ideas, theories, techniques, institutions, countries, numbers or moments. An empty list if nothing can be photographed.
Return JSON only: {{"subjects": [["...", "..."], [], ...]}} with exactly {n} lists, same order.

LINES:
{lines}"""

CHECK = """RIGHT_SUBJECT
STORY: {title}
{lead}

Each item is a Wikipedia article (title, description) and the line of the video that mentions it. Is the article about the SAME
person, thing or place the line means? Say no only for namesakes (a politician instead of the scientist), for a film, song,
company, ship or disambiguation that merely shares the name, or for something the line does not mention at all.
{items}

Return JSON only: {{"ok": [numbers of the right ones]}}."""


def _ask(llm, prompt: str) -> dict:
    raw = llm(prompt)
    return json.loads(raw[raw.index("{"): raw.rindex("}") + 1])


def subjects_for(lines: list[str], title: str, llm: Callable[[str], str] | None, chunk: int = 12) -> list[list[str]]:
    out: list[list[str]] = []
    for a in range(0, len(lines), chunk):
        part, got = lines[a:a + chunk], None
        for _ in range(2):
            try:
                g = _ask(llm, ASK.format(title=title, n=len(part), lines="\n".join(
                    f"{k + 1}. {x}" for k, x in enumerate(part)))).get("subjects")
                if isinstance(g, list) and len(g) == len(part):
                    got = [[y.strip() for y in (x if isinstance(x, list) else [x]) if isinstance(y, str) and y.strip()][:3] for x in g]
                    break
            except Exception as e:
                log.warning("sujetos no válidos: %s", str(e)[:120])
        out += got or [[] for _ in part]
    return out


# ------------------------------------------------------------------ Wikipedia / Wikidata / Commons
def entity(title: str, cache: Path) -> dict | None:
    """{'title','desc','qid','article_images'} of an English Wikipedia article; None if it is not one."""
    f = cache / f"ent_{hashlib.sha1(title.lower().encode()).hexdigest()[:14]}.json"
    if f.exists() and time.time() - f.stat().st_mtime < 20 * 86400:
        return json.loads(f.read_text(encoding="utf-8"))
    r = _json("https://en.wikipedia.org/w/api.php", action="query", titles=title, redirects="1",
              prop="pageprops|description|images", imlimit="40")
    pages = (r.get("query") or {}).get("pages") or []
    p, out = (pages[0] if pages else {}), None
    pp = p.get("pageprops") or {}
    if p and not p.get("missing") and "disambiguation" not in pp and pp.get("wikibase_item"):
        out = {"title": p["title"], "desc": p.get("description") or "", "qid": pp["wikibase_item"],
               "article_images": [i["title"] for i in p.get("images") or []]}
    cache.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def _claims(qid: str) -> tuple[list[str], str]:
    """Files of P18 (image) and the Commons category (P373) of a Wikidata item."""
    ent = (_json("https://www.wikidata.org/w/api.php", action="wbgetentities", ids=qid, props="claims")
           .get("entities") or {}).get(qid) or {}
    val = lambda p: [c["mainsnak"]["datavalue"]["value"] for c in (ent.get("claims") or {}).get(p, [])  # noqa: E731
                     if c.get("mainsnak", {}).get("datavalue")]
    return [f"File:{x}" for x in val("P18")], (val("P373") or [""])[0]


def _files(titles: list[str]) -> list[dict]:
    """Size and licence of Commons files; only the usable ones, in the order asked."""
    out = {}
    for a in range(0, len(titles), 40):
        r = _json(COMMONS, action="query", titles="|".join(titles[a:a + 40]), prop="imageinfo", iiprop="url|size|mime|extmetadata",
                  iiextmetadatafilter="LicenseShortName|LicenseUrl|Artist|Credit|ImageDescription", iiurlwidth="1280")
        for p in (r.get("query") or {}).get("pages") or []:
            info = (p.get("imageinfo") or [None])[0]
            if not info or info.get("mime") not in ("image/jpeg", "image/png", "image/webp"):
                continue
            m = {k: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", str(v.get("value") or "")))).strip()
                 for k, v in (info.get("extmetadata") or {}).items()}
            kind = licence_kind(m.get("LicenseShortName", ""))
            if not kind or min(info["width"], info["height"]) < MIN_SIDE:
                continue
            out[p["title"]] = {"file": p["title"], "url": info.get("thumburl") or info["url"], "page": info.get("descriptionurl", ""),
                               "w": info["width"], "h": info["height"], "licence": m["LicenseShortName"], "kind": kind,
                               "author": (m.get("Artist") or m.get("Credit") or "Wikimedia Commons").replace(";", ",")[:70],
                               "desc": m.get("ImageDescription", "")[:200]}
    return [out[t] for t in titles if t in out]


def pictures(ent: dict, cache: Path, limit: int = 14) -> list[dict]:
    """Usable pictures of an entity: its own image first, then its article, then its Commons category."""
    f = cache / f"pics2_{ent['qid']}.json"
    if f.exists() and time.time() - f.stat().st_mtime < 20 * 86400:
        return json.loads(f.read_text(encoding="utf-8"))
    main, cat = _claims(ent["qid"])
    members = []
    if cat:
        r = _json(COMMONS, action="query", list="categorymembers", cmtitle=f"Category:{cat}", cmtype="file", cmlimit="60")
        members = [m["title"] for m in (r.get("query") or {}).get("categorymembers") or []]
    key = [w for w in fold(re.sub(r"\(.*?\)", "", ent["title"])).split() if len(w) > 2]
    article = [x for x in ent.get("article_images") or [] if not _BAD_FILE.search(x)]
    members = [x for x in members if not _BAD_FILE.search(x) and any(re.search(rf"\b{re.escape(w)}", fold(x)) for w in key)]
    titles = list(dict.fromkeys(main + article + members))
    got = _files(titles[:80])
    place = lambda g: (0 if g["file"] in main else 1 if g["file"] in article else 2,  # noqa: E731
                       0 if any(w in fold(g["file"]) for w in key) else 1)
    # inside each group: the free ones first, wide ones before tall ones (they fill the screen)
    got.sort(key=lambda g: (*place(g), g["kind"] != "free", not 1.15 <= g["w"] / g["h"] <= 2.4))
    out = got[:limit]
    f.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def download(pic: dict, cache: Path) -> Path | None:
    dst = cache / f"img_{hashlib.sha1(pic['url'].encode()).hexdigest()[:16]}.jpg"
    if dst.exists():
        return dst
    other = cache / f"img_{hashlib.sha1(pic['url'].replace('/1280px-', '/1920px-').encode()).hexdigest()[:16]}.jpg"
    if other.exists():            # already here in another size
        return other
    try:
        if _state["files"] >= MAX_FILES:
            raise Throttled("tope de descargas por vídeo")
        _state["files"] += 1
        data = _fetch(pic["url"], gap=DOWNLOAD_GAP)
        raw = dst.with_suffix(".raw")
        raw.write_bytes(data)
        im = Image.open(raw)
        if im.mode in ("RGBA", "LA", "P"):        # transparent drawings need something behind
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (12, 16, 34, 255))
            bg.alpha_composite(im)
            im = bg
        im.convert("RGB").save(dst, quality=92)
        raw.unlink(missing_ok=True)
        return dst
    except Throttled:
        raise
    except Exception as e:
        log.warning("imagen libre %s: %s", pic.get("file"), str(e)[:120])
        return None


VISION = (
    "This picture may be shown full screen in a professional documentary titled «{story}» while the narrator talks about {what}. "
    "File name: {file}. Look at it and answer JSON only: "
    '{{"main_thing": "what the picture mainly shows", "shows": true or false, "fits": true or false, "good": true or false}}. '
    '"shows" = its main thing IS {what}, or a part or close view of it (not a person visiting it, not a building, street, exhibition '
    'or object merely named after it). "fits" = a viewer would find it natural in that documentary (a holiday sunset or a landscape '
    'with the Sun is not natural in a film about a space probe). "good" = clear, sharp, attractive; false for text slides, charts, tables, '
    "maps, orbit diagrams, meetings, portraits of visitors, plaques, cables, detector test patterns, old engravings, blurred or almost empty pictures.")


def looks_drawn(path: Path) -> bool:
    """Charts, tables, maps on paper and line drawings: a lot of plain white. Photos of space or machines are not like that."""
    try:
        im = Image.open(path).convert("RGB").resize((96, 96))
    except OSError:
        return True
    raw = im.tobytes()
    px = list(zip(raw[::3], raw[1::3], raw[2::3]))
    return sum(1 for r, g, b in px if min(r, g, b) > 243) > 0.33 * len(px)


def vision_ok(path: Path, what: str, cfg: dict, story: str = "", file: str = "") -> bool:
    """A local vision model looks at the picture. No model = the file name filter is all there is."""
    if looks_drawn(path):
        return False
    model = cfg.get("vision_model", "")
    if not model:
        return True
    f = path.with_suffix(f".{hashlib.sha1((model + what + story + "2").encode()).hexdigest()[:8]}.vis")
    if f.exists():
        return f.read_text() == "1"
    try:
        im = Image.open(path).convert("RGB")
        im.thumbnail((768, 768))
        small = path.with_suffix(".small.jpg")
        im.save(small, quality=85)
        body = {"model": model, "stream": False, "format": "json", "keep_alive": "2m", "options": {"temperature": 0},
                "messages": [{"role": "user", "content": VISION.format(what=what, story=story, file=file), "images": [base64.b64encode(small.read_bytes()).decode()]}]}
        small.unlink(missing_ok=True)
        req = urllib.request.Request(cfg.get("ollama_url", "http://127.0.0.1:11434") + "/api/chat", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as r:
            ans = json.loads(json.loads(r.read())["message"]["content"])
        ok = all(ans.get(k) is True for k in ("shows", "fits", "good"))
    except Exception as e:
        log.warning("visión: %s", str(e)[:120])
        return True
    f.write_text("1" if ok else "0")
    return ok


def unload_vision(cfg: dict) -> None:
    if not cfg.get("vision_model"):
        return
    try:
        body = json.dumps({"model": cfg["vision_model"], "keep_alive": 0}).encode()
        urllib.request.urlopen(urllib.request.Request(cfg.get("ollama_url", "http://127.0.0.1:11434") + "/api/generate", data=body,
                                                      headers={"Content-Type": "application/json"}), timeout=30).read()
    except Exception:
        pass


def credit(pic: dict) -> str:
    if not re.match(r"cc[ -]by", pic["licence"], re.I):      # needs no attribution: one line for all of them
        return "imágenes de dominio público (NASA y otros, Wikimedia Commons)"
    name = pic["file"].removeprefix("File:").rsplit(".", 1)[0][:38].strip()
    return f"{name} – {pic['author'][:34].strip()}, {pic['licence']}".replace(";", ",")


# ------------------------------------------------------------------ everything together
def build(lines: list[str], specs: list[dict], title: str, lead: str, llm: Callable[[str], str] | None, cfg: dict,
          run_dir: Path, cache: Path, landscape: bool) -> tuple[list[dict | None], dict]:
    """One media entry (or None) per scene."""
    n = len(specs)
    media: list[dict | None] = [None] * n
    report: dict = {"subjects": {}, "scenes": {}, "rejected": []}
    idx = [i for i in range(n) if i < len(lines) and not specs[i].get("_outro") and not specs[i].get("_loop")]
    if llm is None or not idx:
        return media, report
    cache.mkdir(parents=True, exist_ok=True)
    wanted = dict(zip(idx, subjects_for([lines[i] for i in idx], title, llm)))
    ents: dict[str, dict] = {}
    reset()
    from collections import Counter
    often = Counter(x for xs in wanted.values() for x in xs)          # the most mentioned first, in case the limit is reached
    for s in [x for x, _ in often.most_common()][: int(cfg.get("max_subjects", 30))]:
        try:
            e = entity(s, cache)
        except Exception as err:
            log.warning("sujeto «%s»: %s", s, str(err)[:120])
            continue
        if e and not re.search(r"\b(agency|organi[sz]ation|company|corporation|institut|university|ministry|government|country|"
                               r"sovereign state|newspaper|website)", e["desc"], re.I):
            ents[s] = e
    if ents:
        names = list(ents)
        try:
            ok = _ask(llm, CHECK.format(title=title, lead=lead[:1200], items="\n".join(
                f"{k + 1}. {ents[s]['title']} — {ents[s]['desc'] or 'no description'} | LINE: "
                + next((lines[i][:200] for i in idx if s in wanted[i]), "") for k, s in enumerate(names)))).get("ok") or []
            good = {names[int(k) - 1] for k in ok if str(k).isdigit() and 1 <= int(k) <= len(names)}
        except Exception as err:
            log.warning("comprobación de sujetos: %s", str(err)[:120])
            good = set()                 # without the check a namesake could get in
        report["rejected"] = [f"{ents[s]['title']} ({ents[s]['desc']})" for s in names if s not in good]
        ents = {s: e for s, e in ents.items() if s in good}
    pics: dict[str, list[dict]] = {}
    for s, e in ents.items():
        try:
            pics[e["qid"]] = pictures(e, cache)
        except Exception as err:
            log.warning("imágenes de «%s»: %s", s, str(err)[:120])
        report["subjects"][e["title"]] = len(pics.get(e["qid"], []))
    used: dict[str, int] = {}
    per = int(cfg.get("per_scene", 3)) if landscape else 2
    size = (1344, 768) if landscape else (768, 1344)
    stop = [False]
    state = {i: {"full": [], "card": None, "chosen": [], "tried": set()} for i in idx}

    def take(i: int, quota: int) -> None:
        st = state[i]
        mine = [ents[s] for s in wanted[i] if s in ents and pics.get(ents[s]["qid"])]
        # one picture of each subject in turn, the least used ones first (sorted() keeps the curated order among equals)
        pools = [sorted((p for p in pics[e["qid"]] if used.get(p["file"], 0) < int(cfg.get("max_uses", 2)) and p["file"] not in st["tried"]),
                        key=lambda p: used.get(p["file"], 0)) for e in mine]
        turn = len(st["full"])
        while len(st["full"]) < quota and any(pools) and turn < 24:
            k = turn % len(pools)
            turn += 1
            if not pools[k]:
                continue
            p, e = pools[k].pop(0), mine[k]
            st["tried"].add(p["file"])
            try:
                path = download(p, cache)
            except Throttled as err:
                if not stop[0]:
                    log.warning("imágenes libres: %s", err)
                stop[0] = True
                st["tried"].discard(p["file"])
                continue
            if not path or not vision_ok(path, f"{e['title']} ({e['desc']})", cfg, title, p["file"][5:]):
                used[p["file"]] = 99                # not asked again for another scene
                continue
            ratio = p["w"] / p["h"]
            fits = (ratio >= 1.15 and p["w"] >= 1000) if landscape else (ratio <= 0.95 and p["h"] >= 1000)
            if p["kind"] == "free" and fits:
                st["full"].append(str(path))
                st["chosen"].append(p)
                used[p["file"]] = used.get(p["file"], 0) + 1
            elif st["card"] is None:
                st["card"] = (p, path, e)
                used[p["file"]] = used.get(p["file"], 0) + 1
                if quota == 1:
                    return                          # a card is already something to see; the next round may add more

    for quota in range(1, max(per, 1) + 1):
        for i in idx:
            if any(s in ents for s in wanted[i]):
                take(i, quota)
    for i in idx:
        mine = [ents[s] for s in wanted[i] if s in ents]
        full, card, chosen = state[i]["full"], state[i]["card"], state[i]["chosen"]
        if full:
            media[i] = {"kind": "image", "path": full[0], "more": full[1:], "provider": "freeimages", "any_scene": True}
        if card and not full:
            p, path, e = card
            chosen = [p]
            media[i] = {"provider": "freeimages", "any_scene": True, "cover": str(path), "cover_title": e["title"]}
            if p["kind"] == "free":                # share-alike pictures are never blurred or cropped: ownart puts the backdrop
                media[i].update(kind="image", path=str(blurred(path, cache / f"{path.stem}_{size[0]}.jpg", size)))
        elif card and full:                        # a portrait next to the full-screen pictures
            p, path, e = card
            media[i].update(cover=str(path), cover_title=e["title"])
            chosen.append(p)
        if media[i]:
            media[i]["credit"] = "; ".join(credit(p) for p in chosen)
            report["scenes"][i] = {"subject": [x["title"] for x in mine], "files": [p["file"] for p in chosen], "licences": [p["licence"] for p in chosen]}
    unload_vision(cfg)
    (run_dir / "freeimages.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return media, report
