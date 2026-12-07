"""Multilingual adapter over the vendored yt-script/hookscore.py and yt-package/title.py.

The originals are English-only (verified: 'Nadie te cuenta por qué tu factura...' scores ADDRESS 26
because 'tu' is not in its regex). Their scoring functions read module-level lexicons, so we load a
private copy of each module per language and swap those lexicons. The scoring maths stays
exactly the upstream one (60% mean + 40% weakest property).
"""
from __future__ import annotations

import importlib.util
import re
from functools import lru_cache

from ..config import ROOT

SK = ROOT / "vendor" / "youtube_agent_skill" / "skills"

LEX = {
    "es": dict(
        FILLER={"básicamente", "literalmente", "realmente", "muy", "pues", "bueno", "hola", "bienvenidos",
                "hoy", "vídeo", "video", "suscríbete", "canal", "simplemente"},
        VAGUE={"increíble", "brutal", "loco", "locura", "enorme", "secreto", "poderoso", "definitivo",
               "mejor", "revolucionario", "alucinante", "épico", "perfecto", "impresionante"},
        YOU=r"\b(tú|tu|tus|te|ti|contigo|usted|vosotros|os|tuyo|tuya)\b",
        STAKE=r"\b(pierdes|perder|perdiste|pagas|pagar|cuesta|costar|riesgo|antes|deja|nunca|tirar|tiras|"
              r"caro|cara|estafa|error|multa)\b",
        CURIOSITY=r"(por qué|cómo|qué|cuál|hasta que|antes de|pero|nadie|casi|excepto|razón|en realidad|\?)",
        CLOSED=r"\b(porque|así que|lo que significa)\b"),
    "pt": dict(
        FILLER={"basicamente", "literalmente", "realmente", "muito", "então", "olá", "hoje", "vídeo", "canal"},
        VAGUE={"incrível", "insano", "enorme", "segredo", "poderoso", "melhor", "épico", "perfeito"},
        YOU=r"\b(você|voce|vocês|seu|sua|te|teu|tua)\b",
        STAKE=r"\b(perde|perder|paga|pagar|custa|risco|antes|nunca|caro|erro|golpe)\b",
        CURIOSITY=r"(por que|porque\?|como|qual|até|antes de|mas|ninguém|quase|exceto|razão|\?)",
        CLOSED=r"\b(porque|então|o que significa)\b"),
    "de": dict(
        FILLER={"eigentlich", "wirklich", "sehr", "also", "hallo", "heute", "video", "kanal", "abonniert"},
        VAGUE={"unglaublich", "krass", "riesig", "geheimnis", "mächtig", "beste", "ultimativ", "perfekt"},
        YOU=r"\b(du|dein|deine|dich|dir|ihr|euch|sie)\b",
        STAKE=r"\b(verlierst|verlieren|zahlst|zahlen|kostet|risiko|bevor|nie|teuer|fehler|abzocke)\b",
        CURIOSITY=r"(warum|wie|was|welche|bis|bevor|aber|niemand|fast|außer|grund|\?)",
        CLOSED=r"\b(weil|sodass|was bedeutet)\b"),
    "it": dict(
        FILLER={"praticamente", "letteralmente", "davvero", "molto", "ciao", "oggi", "video", "canale"},
        VAGUE={"incredibile", "pazzesco", "enorme", "segreto", "potente", "migliore", "epico", "perfetto"},
        YOU=r"\b(tu|tuo|tua|ti|te|voi|vi)\b",
        STAKE=r"\b(perdi|perdere|paghi|pagare|costa|rischio|prima|mai|caro|errore|truffa)\b",
        CURIOSITY=r"(perché|come|cosa|quale|finché|prima di|ma|nessuno|quasi|tranne|motivo|\?)",
        CLOSED=r"\b(perché|quindi|il che significa)\b"),
}


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _uwords(t):
    return re.findall(r"[\w'%$.]+", t.lower())


@lru_cache(maxsize=None)
def _hook_mod(lang: str):
    m = _load(SK / "yt-script" / "hookscore.py", f"hookscore_{lang}")
    if lang in LEX:
        L = LEX[lang]
        m.FILLER, m.VAGUE = L["FILLER"], L["VAGUE"]
        m.YOU = re.compile(L["YOU"], re.I)
        m.STAKE = re.compile(L["STAKE"], re.I)
        m.CURIOSITY = re.compile(L["CURIOSITY"], re.I)
        m.words = _uwords
        closed = re.compile(L["CLOSED"], re.I)

        def curiosity(t, _m=m, _c=closed):
            n = len(_m.CURIOSITY.findall(t))
            q = 18 if t.strip().endswith("?") else 0
            return max(0, min(100, 24 + n * 17 + q - (18 if _c.search(t) else 0)))
        m.curiosity = curiosity
        m.PROPS = [("SPECIFICITY", m.specificity), ("ADDRESS", m.address), ("STAKES", m.stakes),
                   ("CURIOSITY", curiosity), ("BREVITY", m.brevity)]
    return m


@lru_cache(maxsize=None)
def _title_mod(lang: str):
    m = _load(SK / "yt-package" / "title.py", f"title_{lang}")
    if lang in LEX:
        m.VAGUE = LEX[lang]["VAGUE"]
        m.STOP = m.STOP | {"el", "la", "los", "las", "un", "una", "de", "del", "y", "o", "en", "tu", "tus",
                           "que", "por", "para", "con", "es", "son", "o", "do", "da", "der", "die", "das",
                           "il", "lo", "di", "e", "você", "seu", "sua"}
        m.words = lambda t: re.findall(r"[\w']+", t.lower())
    return m


def _apply_hook_analytics(res: dict, text: str, formula: str, band_fn,
                          channel_slug: str | None, st: dict | None) -> dict:
    if channel_slug is None and st is None:
        return res
    try:
        from ..analytics.learner import analytics_hook_adjust
        adj = analytics_hook_adjust(formula, text, channel_slug=channel_slug, st=st)
    except Exception:
        return res
    if adj.get("active") and adj.get("points"):
        base = res.get("base_verdict", res["verdict"])      # the scorer's own, without pattern or Analytics points
        verdict = max(0, min(100, int(round(res["verdict"] + adj["points"]))))
        res = {**res, "base_verdict": base, "analytics_adjust": adj["points"],
               "analytics_why": adj["why"], "verdict": verdict}
        if band_fn is not None:
            res["band"] = band_fn(verdict)
    return res


# 03-12-2026 (dueño, YouTube Studio): two opening patterns that held the audience best. They only RANK
# (`verdict`, + PATTERN_BONUS) and never count towards the minimum: `base_verdict` stays the scorer's own score,
# and a weak hook (base < PATTERN_MIN_BASE) gets nothing. [hooks] pattern_bonus = 0 turns it off.
PATTERN_BONUS = 8
PATTERN_MIN_BASE = 40
_PRICE = re.compile(r"[€$£%]|\b\d[\d.,]*\b")
PATTERNS_ES = {
    # «Todos quieren el baile de Vicky, pero pocos saben cómo conseguirlo»
    "secreto_utilidad": re.compile(
        r"\b(todos|todo el mundo|mucha gente|la mayor[ií]a)\s+(quieren|buscan|esperan|sue[ñn]an con|piden|usan)\b.{3,90}?"
        r"\b(pero|y)\s+(pocos|muy pocos|casi nadie|apenas nadie|nadie)\s+(sabe|saben|conoce|conocen)\b.{0,15}?"
        r"\b(c[oó]mo|d[oó]nde|cu[aá]ndo|qu[eé])\b", re.I),
    # «¿Crees que la próxima consola cuesta más de 1.000 €?»
    "pregunta_dato": re.compile(
        r"^\s*¿?\s*(crees|piensas|sabes|adivinas|te imaginas|pagar[ií]as|pagar[aá]s|gastar[ií]as|cu[aá]nto|"
        r"cu[aá]ntos|cu[aá]ntas|merece|vale|cuesta)\b.*\d.*\?\s*$", re.I | re.S),
}


def hook_pattern(text: str, lang: str) -> str | None:
    t = (text or "").strip()
    if lang == "es":
        for name, rx in PATTERNS_ES.items():
            if rx.search(t):
                return name
        return None
    if lang != "zh" and t.endswith("?") and _PRICE.search(t) and len(t.split()) <= 24:
        return "pregunta_dato"
    return None


def _apply_pattern(res: dict, text: str, lang: str, m, st: dict | None) -> dict:
    try:
        if st is None:
            from ..config import settings
            st = settings()
        bonus = float((st.get("hooks") or {}).get("pattern_bonus", PATTERN_BONUS))
    except Exception:
        bonus = float(PATTERN_BONUS)
    name = hook_pattern(text, lang)
    base = res["verdict"]
    if not name or bonus <= 0 or base < PATTERN_MIN_BASE:
        return res
    verdict = int(min(100, round(base + bonus)))
    return {**res, "base_verdict": base, "verdict": verdict, "band": m.band(verdict),
            "pattern": name, "pattern_bonus": verdict - base}


def score_hook(text: str, lang: str, *, channel_slug: str | None = None, st: dict | None = None) -> dict:
    if lang == "zh":  # the lexicon approach does not transfer to Chinese; report length only
        n = len(re.sub(r"\s", "", text))
        b = 100 if 12 <= n <= 40 else max(20, 100 - abs(n - 26) * 4)
        res = {"hook": text, "properties": {"BREVITY": b}, "verdict": b, "band": "UNSCORED-ZH",
               "formula": "n/a", "note": "zh: only length is measured"}
        return _apply_hook_analytics(res, text, "n/a", None, channel_slug, st)
    m = _hook_mod(lang if lang in LEX else "en")
    parts, verdict, name, _ = m.score(text)
    res = {"hook": text, "properties": parts, "verdict": verdict, "band": m.band(verdict), "formula": name}
    res = _apply_pattern(res, text, lang, m, st)
    return _apply_hook_analytics(res, text, name, m.band, channel_slug, st)


def rank_hooks(hooks: list[str], lang: str, *, channel_slug: str | None = None, st: dict | None = None) -> list[dict]:
    return sorted((score_hook(h, lang, channel_slug=channel_slug, st=st) for h in hooks), key=lambda r: -r["verdict"])


def lint_title(title: str, thumb: str | None, lang: str, **kw) -> dict:
    """Lint a title (length, shouting, subject up front) and, for Shorts, apply the 03-12 title patterns."""
    m = _title_mod(lang if lang in LEX else "en")
    res = m.check(title, thumb)
    if kw:
        from . import titles as titlepat
        res = titlepat.apply_patterns(res, lang, **kw)
    return res
