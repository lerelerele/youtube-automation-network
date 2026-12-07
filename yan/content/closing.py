"""03-12-2026 (dueño, análisis de YouTube Studio del canal): cierres de los Shorts.

1. El Short NO acaba con «la fuente está en la descripción» ni repitiendo el titular (avisa de que se acaba y
   rompe el bucle): acaba justo después del dato clave con una pregunta corta de opinión (el `cta`).
2. El comentario fijado lleva esa pregunta ARRIBA y las fuentes debajo.
3. CTA de suscripción solo si hay una serie o una novedad REAL: una fecha futura que el propio guion cita, o
   varios vídeos recientes del canal sobre el mismo tema. Si no, nada (nunca se promete una serie inventada).

Ajustes: `[closing]` en settings.toml (todos los canales) y `[closing]` en channel.toml (un canal).
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import unicodedata
from datetime import date, timedelta

log = logging.getLogger(__name__)

DEFAULTS = {"enabled": True, "series": True, "series_min_videos": 2, "series_days": 21, "series_max_extra_s": 6.0,
            "series_date_days": 30, "max_cta_words": 22}

# lo que el cta NO puede decir: mandar a la descripción / la fuente, pedir suscripción o «me gusta»
BAD = {
    "es": r"descripci[oó]n|\bfuentes?\b|enlazad|\benlace\b|suscr[ií]b|dale a|me gusta|en este v[ií]deo|hasta aqu[ií]|nos vemos",
    "en": r"description|\bsources?\b|linked|subscribe|like the video|see you",
    "pt": r"descri[cç][aã]o|\bfontes?\b|inscreva|curta",
    "de": r"beschreibung|\bquelle|abonnier|daumen",
    "it": r"descrizione|\bfonte|iscriviti|mi piace",
}
FALLBACK_ES = ["¿Y tú qué opinas? Te leo.", "¿Tú qué harías? Te leo.", "¿Te lo esperabas? Te leo.",
               "¿Estás de acuerdo? Te leo."]
STOP = set("""de la el los las un una unos unas y o en a que por para con sin sobre del al se su sus es son ha han
lo le les mi tu te nos como mas pero si no este esta estos estas ese esa eso muy ya the of and to in for""".split())
MONTHS = {m: i + 1 for i, m in enumerate("enero febrero marzo abril mayo junio julio agosto septiembre octubre "
                                         "noviembre diciembre".split())}
DATE_RE = re.compile(r"\b(\d{1,2}) de (" + "|".join(MONTHS) + r")\b", re.I)


def _fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _words(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", _fold(t)) if len(w) >= 3 and w not in STOP}


def cfg(channel=None, st: dict | None = None) -> dict:
    if st is None:
        from ..config import settings
        st = settings()
    c = {**DEFAULTS, **(st.get("closing") or {})}
    if channel is not None:
        try:
            c.update(channel.get("closing") or {})
        except Exception:
            pass
    return c


def enabled(channel, st: dict | None = None) -> bool:
    try:
        kind = (channel.get("format") or {}).get("kind", "short")
    except Exception:
        kind = "short"
    return kind == "short" and bool(cfg(channel, st)["enabled"])


def _sentences(t: str) -> list[str]:
    return [x.strip() for x in re.findall(r"[^.!?]*[.!?]+|[^.!?]+$", t or "") if x.strip()]


def cta_problems(cta: str, lang: str, hook: str = "", max_words: int = 22) -> list[str]:
    """What is wrong with a closing line (empty list = fine)."""
    out, t = [], (cta or "").strip()
    if not t:
        return ["vacío"]
    if re.search(BAD.get(lang, BAD["en"]), t, re.I):
        out.append("manda a la descripción/fuente o pide suscripción")
    if "?" not in t:
        out.append("no es una pregunta")
    if len(t.split()) > max_words:
        out.append("demasiado largo")
    if hook:
        a, b = _words(t), _words(hook)
        if a and b and len(a & b) / len(a | b) >= 0.6:
            out.append("repite el titular/gancho")
    return out


def _pick(options: list[str], key: str) -> str:
    return options[int(hashlib.sha1(key.encode("utf-8")).hexdigest()[:8], 16) % len(options)]


def fix_cta(s: dict, channel, st: dict | None = None) -> bool:
    """Keep the model's cta if it is a good closing question; else keep its good question sentence; else a
    neutral question. Also drops a last beat that points to the description. True if something changed."""
    if not enabled(channel, st):
        return False
    lang, c = channel.language, cfg(channel, st)
    changed = False
    beats = s.get("beats") or []
    bad = BAD.get(lang, BAD["en"])
    if len(beats) > 3 and re.search(bad, beats[-1].get("voice") or "", re.I):
        s.setdefault("closing_fix", []).append("quitado el último beat que remitía a la fuente/descripción: "
                                               + (beats[-1].get("voice") or "")[:100])
        beats.pop()
        changed = True
    hook = s.get("hook") or (s.get("hooks") or [""])[0]
    cta = (s.get("cta") or "").strip()
    mw = int(c["max_cta_words"])
    if cta_problems(cta, lang, hook, mw):
        keep = [x for x in _sentences(cta) if not cta_problems(x, lang, hook, mw)]
        new = keep[0] if keep else (_pick(FALLBACK_ES, hook or cta) if lang == "es" else cta)
        if new != cta:
            s.setdefault("closing_fix", []).append(f"cta «{cta[:100]}» -> «{new}»")
            log.info("cierre corregido: «%s» -> «%s»", cta[:100], new)
            s["cta"] = new
            changed = True
    return changed


def pinned_question(s: dict, lang: str = "es") -> str:
    """The question that goes above the sources in the pinned comment (the closing question, tied to the video)."""
    cta = (s.get("cta") or "").strip()
    qs = [x for x in _sentences(cta) if "?" in x and not re.search(BAD.get(lang, BAD["en"]), x, re.I)]
    return (qs[0] + " 👇") if qs else ""


# ------------------------------------------------------------------ series CTA
def _future_date(narration: list[str], today: date, days: int) -> tuple[int, str] | None:
    for line in narration:
        for m in DATE_RE.finditer(line):
            d, mon = int(m.group(1)), MONTHS[m.group(2).lower()]
            for y in (today.year, today.year + 1):
                try:
                    dt = date(y, mon, d)
                except ValueError:
                    continue
                if today < dt <= today + timedelta(days=days):
                    return d, m.group(2).lower()
    return None


def _recent_same_topic(channel, opp: dict, s: dict, days: int) -> int:
    """Earlier videos of this channel (last `days`) that share >= 2 significant words with this topic."""
    try:
        from .. import db
        mine = _words(" ".join([opp.get("topic", ""), s.get("title", "")]))
        if len(mine) < 2:
            return 0
        since = time.time() - days * 86400
        with db.connect() as con:
            rows = con.execute(
                "SELECT o.topic AS topic, v.title AS title FROM videos v JOIN opportunities o ON o.id = v.opportunity_id "
                "WHERE v.channel = ? AND v.created_at >= ? AND IFNULL(v.status,'') NOT IN ('failed','dropped') "
                "AND o.id != ?", (channel.slug, since, opp.get("id") or -1)).fetchall()
        return sum(1 for r in rows if len(mine & _words(f"{r['topic']} {r['title']}")) >= 2)
    except Exception as e:      # never cost a video
        log.warning("series check failed: %s", str(e)[:160])
        return 0


def series_line(channel, opp: dict, s: dict, st: dict | None = None, today: date | None = None) -> dict | None:
    """«Suscríbete…» line tied to something real, or None."""
    c = cfg(channel, st)
    if not (enabled(channel, st) and c["series"]) or channel.language != "es":
        return None
    today = today or date.today()
    try:                                       # 06-12-2026: numbered guided series (yan/guide.py) -> next episode
        from ..guide import series_info
        src = opp.get("sources")
        g = series_info(json.loads(src) if isinstance(src, str) else src)
    except Exception:
        g = None
    if g and g.get("episode"):
        return {"say": f"Episodio {g['episode']} de {g['serie']}: suscríbete y no te pierdas el {int(g['episode']) + 1}.",
                "big": "SUSCRÍBETE", "series": f"{g['serie']} #{g['episode']}"}
    try:                                       # 06-12-2026: second part of a hit (yan/research/sequels.py)
        from ..research.sequels import sequel_info
        src = opp.get("sources")
        sq = sequel_info(json.loads(src) if isinstance(src, str) else src)
    except Exception:
        sq = None
    if sq:
        return {"say": "Si te gustó la primera parte, suscríbete: esta historia sigue.",
                "big": "SUSCRÍBETE", "series": f"parte {sq['part']} de {sq['parent_title'][:40]}"}
    fut = _future_date(s.get("narration") or [], today, int(c["series_date_days"]))
    if fut:
        d, mon = fut
        return {"say": f"Todo esto se concreta el {d} de {mon}: suscríbete para no perdértelo.",
                "big": "SUSCRÍBETE", "series": f"fecha {d} de {mon}"}
    n = _recent_same_topic(channel, opp, s, int(c["series_days"]))
    if n + 1 >= int(c["series_min_videos"]):
        return {"say": f"Ya van {n + 1} vídeos sobre esto en el canal: suscríbete para seguir el hilo.",
                "big": "SUSCRÍBETE", "series": f"{n + 1} vídeos recientes del mismo tema"}
    return None


def apply_series(s: dict, channel, opp: dict, st: dict | None = None, today: date | None = None) -> dict | None:
    """Append the series line as the (only) subscribe ask of the Short, if there is real follow-up and it fits."""
    if not enabled(channel, st) or any("suscr" in _fold(o.get("say", "")) for o in s.get("outro") or []):
        return None
    line = series_line(channel, opp, s, st, today)
    if not line:
        return None
    from .script import WPS
    extra = len(line["say"].split()) / WPS.get(channel.language, 2.7)
    fmt = channel.get("format") or {}
    if float(s.get("estimated_seconds") or 0) + extra > float(fmt.get("max_seconds", 58)):
        return None
    s.setdefault("outro", []).append({"say": line["say"], "big": line["big"]})
    s.setdefault("narration", []).append(line["say"])
    s["estimated_seconds"] = round(float(s.get("estimated_seconds") or 0) + extra, 1)
    s["series_cta"] = line["series"]
    return line
