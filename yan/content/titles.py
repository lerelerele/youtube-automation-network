"""03-12-2026 (dueño, análisis de 95 Shorts atípicos del canal): tres patrones de título.

Puntos SOLO de orden (`score`, + pattern_bonus); `base_score` sigue siendo la nota del linter
(límite de 60/100 caracteres, sujeto al frente, no gritar). [titles] pattern_bonus = 0 lo apaga.
No se fuerzan: si no encajan, no hay bonus. No se tocan títulos ya publicados.

1. Pregunta directa de curiosidad o hipótesis («¿Por qué…?», «¿Qué pasaría si…?», «¿Sabían los romanos…?»).
2. Hecho insólito o hallazgo inesperado, dicho en claro y con verdad (tiene que sostenerlo el guion/las fuentes;
   sin clickbait falso ni MAYÚSCULAS abusivas).
3. Promesa visual / demostración («Así es como…», «Observa cómo…», «Filmó el Sol durante 3 años»): SOLO si el
   vídeo tiene un plano real del proceso (clip o b-roll de vídeo, no foto fija ni imagen/plano generados con IA).
   Si no hay plano real, el título se descarta (o se penaliza si era el único).
"""
from __future__ import annotations

import logging
import re
import unicodedata

log = logging.getLogger(__name__)

DEFAULTS = {"pattern_bonus": 30, "pattern_min_base": 40, "visual_penalty": 30}
# proveedores / orígenes que NO cuentan como plano real del proceso
AI_SOURCES = {"genclips", "comfyui", "ownart"}
AI_CREDIT = re.compile(r"\b(ia|inteligencia artificial|generad|generated|ai[- ]?(generated|shot|clip|image))\b", re.I)

# 1. pregunta de curiosidad / hipótesis (lenguaje sencillo)
Q_ES = re.compile(
    r"^\s*¿\s*(por qu[eé]|qu[eé] pasar[ií]a si|y si|sab[ií]an|sab[ií]as|conoc[ií]an|conoc[ií]as|"
    r"se imaginaban|se imaginaba|c[oó]mo es que|qu[eé] habr[ií]a pasado)\b.*\?\s*$", re.I | re.S)
Q_EN = re.compile(
    r"^\s*(why|what if|what happens if|did \w+|were the \w+|do we really)\b.*\?\s*$", re.I | re.S)

# 3. promesa visual / demostración
V_ES = re.compile(
    r"^\s*(as[ií] es como|as[ií] es lo que|as[ií] funcionaba|as[ií] se\b|observa c[oó]mo|"
    r"mira c[oó]mo|f[ií]jate c[oó]mo|film[oó]\b|grab[oó]\b|esto es lo que|este es el aspecto)\b", re.I)
V_EN = re.compile(
    r"^\s*(this is (how|what)|watch how|observe how|filmed\b|he filmed|she filmed)\b", re.I)

# 2. hecho insólito / hallazgo (declarativo, sin interrogación)
FACT_ES = re.compile(
    r"\b(m[aá]s (antiguo|antigua|grandes?|peque[nñ]os?|r[aá]pidos?|largo|cara|caro|profundo|alto|lejano)|"
    r"el [uú]nico|la [uú]nica|por primera vez|nunca antes|el primer|la primera|"
    r"se descubri[oó]|descubrieron|se encontr[oó]|encontraron|hallaron|hallazgo|"
    r"se revel[oó]|apareci[oó]|devor[oó]|no (eran|era|es|son) humanos?)\b", re.I)
FACT_EN = re.compile(
    r"\b(oldest|discovered|discovery|never before|for the first time|not human|"
    r"succeeded by|found in)\b", re.I)

SHOUT_MAX = 2   # the upstream linter already flags more than two ALL-CAPS words
STOP = set("""de la el los las un una unos unas y o en a que por para con sin sobre del al se su sus
es son ha han lo le les mi tu te nos como mas pero si no este esta estos estas ese esa eso muy ya
the of and to in for a an or is are with your you this that it how what why was were been""".split())


def _fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _words(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", _fold(t)) if len(w) >= 4 and w not in STOP}


def cfg(st: dict | None = None) -> dict:
    if st is None:
        try:
            from ..config import settings
            st = settings()
        except Exception:
            st = {}
    return {**DEFAULTS, **(st.get("titles") or {})}


def title_pattern(title: str, lang: str = "es") -> str | None:
    """Which of the three patterns a title follows, or None. Curiosity wins over the others if both match."""
    t = (title or "").strip()
    if not t:
        return None
    if lang == "es":
        if Q_ES.search(t):
            return "curiosidad"
        if V_ES.search(t):
            return "promesa_visual"
        if "?" not in t and FACT_ES.search(t):
            return "hecho_insolito"
        return None
    if Q_EN.search(t):
        return "curiosidad"
    if V_EN.search(t):
        return "promesa_visual"
    if "?" not in t and FACT_EN.search(t):
        return "hecho_insolito"
    return None


def shouting(title: str) -> bool:
    caps = [w for w in (title or "").split() if len(w) > 2 and w.isupper()]
    return len(caps) > SHOUT_MAX


def evidence_texts(evidence) -> list[str]:
    """Plain sentences from signals and/or a script dict."""
    out: list[str] = []
    if not evidence:
        return out
    if isinstance(evidence, dict):
        out += [evidence.get("title") or "", evidence.get("hook") or ""]
        out += list(evidence.get("narration") or [])
        out += [(b.get("voice") or "") for b in (evidence.get("beats") or [])]
        for c in evidence.get("claims") or []:
            if isinstance(c, dict):
                out.append(c.get("text") or "")
            elif isinstance(c, str):
                out.append(c)
        evidence = evidence.get("signals") or evidence.get("sources") or []
    if isinstance(evidence, list):
        for x in evidence:
            if isinstance(x, str):
                out.append(x)
                continue
            if not isinstance(x, dict):
                continue
            out.append(x.get("title") or "")
            ex = x.get("extra") or {}
            for c in ex.get("claims") or []:
                out.append(c if isinstance(c, str) else (c.get("text") or ""))
    return [t for t in out if t and t.strip()]


def fact_supported(title: str, evidence) -> bool:
    """True if the unusual-fact title is grounded in the script/sources (no invented clickbait)."""
    texts = evidence_texts(evidence)
    if not texts:          # no evidence handed in: do not block (the fact gate of finalize() still runs)
        return True
    tw = _words(title)
    if not tw:
        return False
    ew = set()
    for t in texts:
        ew |= _words(t)
    # at least two distinctive words (or one if the title is very short) must appear in the evidence
    need = 1 if len(tw) <= 3 else 2
    return len(tw & ew) >= need


def has_real_footage(visuals) -> bool:
    """True when visuals.json (or a media list) has a real process clip/b-roll, not a still or an AI shot."""
    if not visuals:
        return False
    media = visuals.get("media") if isinstance(visuals, dict) else visuals
    for m in media or []:
        if not isinstance(m, dict):
            continue
        if (m.get("kind") or "").lower() != "video":
            continue
        src = (m.get("source") or m.get("provider") or "").lower()
        credit = m.get("credit") or ""
        if src in AI_SOURCES or AI_CREDIT.search(credit):
            continue
        path = (m.get("path") or "").lower()
        if "genclips" in path or "/ownart/" in path.replace("\\", "/") or "\\ownart\\" in path:
            continue
        return True     # local / pexels_video / pixabay_video (real video, not generated)
    return False


def apply_patterns(res: dict, lang: str, *, st: dict | None = None, has_real_footage: bool | None = None,
                   evidence=None) -> dict:
    """Add ranking points (and maybe discard) to a lint_title / title.check result. Length rules stay."""
    title = res.get("title") or ""
    c = cfg(st)
    bonus = float(c.get("pattern_bonus", DEFAULTS["pattern_bonus"]))
    min_base = float(c.get("pattern_min_base", DEFAULTS["pattern_min_base"]))
    penalty = int(c.get("visual_penalty", DEFAULTS["visual_penalty"]))
    base = int(res.get("base_score", res.get("score", 0)) or 0)
    out = {**res, "base_score": base, "score": base}
    name = title_pattern(title, lang)
    if not name or bonus <= 0:
        return out
    if shouting(title):
        out["pattern"] = name
        out["pattern_rejected"] = "mayúsculas abusivas"
        return out
    if name == "hecho_insolito" and evidence is not None and not fact_supported(title, evidence):
        out["pattern"] = name
        out["pattern_rejected"] = "no lo sostienen el guion ni las fuentes"
        return out
    if name == "promesa_visual":
        if has_real_footage is False or has_real_footage is None:
            # unknown (script time) or known-absent: do not reward; discard only when we KNOW there is no clip
            out["pattern"] = name
            if has_real_footage is False:
                out["discarded"] = True
                out["pattern_rejected"] = "no hay plano real del proceso"
                out["score"] = max(0, base - penalty)
            return out
    if base < min_base:
        out["pattern"] = name
        return out
    scored = int(min(100, round(base + bonus)))
    out.update(pattern=name, pattern_bonus=scored - base, score=scored)
    return out


def rank_titles(titles: list[str], thumb: str | None, lang: str, **kw) -> list[dict]:
    from .hooks import lint_title
    rows = [lint_title(t, thumb, lang, **kw) for t in titles if (t or "").strip()]
    usable = [r for r in rows if not r.get("discarded")]
    rest = [r for r in rows if r.get("discarded")]
    # tie-break: a detected pattern outranks a plain title with the same score (order-only)
    key = lambda r: (-r["score"], 0 if r.get("pattern") and not r.get("discarded") else 1)
    return sorted(usable, key=key) + sorted(rest, key=key)


def pick_title(s: dict, lang: str, **kw) -> dict | None:
    """Best usable title from a script (candidates in `titles`, fallback `title`)."""
    cands = list(s.get("titles") or [])
    if s.get("title") and s["title"] not in cands:
        cands.append(s["title"])
    if not cands:
        return None
    ranked = rank_titles(cands, s.get("thumbnail_text"), lang, **kw)
    return ranked[0] if ranked else None
