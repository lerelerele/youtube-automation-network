"""Extra script gates: figures only from the evidence, no repeated lines, Spanish titles,
a hook built on a specific fact, inverted punctuation, and enough chapters on long videos.

These catch failures the original fact gate missed (a model could invent «un 50%» and hang it
from a real source URL, so the figure looked «sourced»).
"""
from __future__ import annotations

import re
import unicodedata

# current year is context, not a claim (same rule as script.finalize)
from datetime import date

from .script import NUM, _fold, _nums, _evidence_texts, _WORD

GENERIC_NAMES = {
    "windows", "microsoft", "google", "apple", "samsung", "amazon", "meta", "facebook", "tesla",
    "nvidia", "intel", "amd", "huawei", "xiaomi", "sony", "ibm", "oracle", "openai", "android",
    "iphone", "ipad", "mac", "linux", "youtube", "tiktok", "instagram", "whatsapp", "chatgpt",
    "ia", "ai", "pc", "ram", "gpu", "cpu", "app", "apps", "internet", "wifi", "software",
    "hardware", "online", "españa", "europa", "eeuu", "china",
}

SPANISH_CUES = re.compile(
    r"[áéíóúüñ¡¿]|\b(el|la|los|las|un|una|unos|unas|de|del|al|que|qué|como|cómo|por|para|con|sin|"
    r"tu|tú|su|sus|es|en|no|sí|más|mas|año|años|quién|quien|está|esta|esto|este|hay|muy|ya|pero|"
    r"también|después|antes|ahora|aquí|así|todo|toda|todos|todas|nuevo|nueva|lo|le|se|te|me|"
    r"está|están|tiene|tienen|hace|puede|pueden|si|sí|o|y|e|tu|tus|detecta|llega|avisa|ayuda|"
    r"ayudará|seguridad|función|funciones|programa|sistema|usuario|usuarios|según|desde|"
    r"contra|durante|entre|sobre|cuando|porque|aunque|mientras|vulnerabilidad|vulnerabilidades)\b",
    re.I,
)

# Titles like «Windows 11 detecta vulnerabilidades» have no articles/accents but are Spanish.
SPANISH_MORPH = re.compile(
    r"(ción|sión|ciones|siones|idad|idades|mente|iendo|ando|ables|ible|ibles|"
    r"encia|encias|iente|ientes|amiento|amientos|ista|istas)\b",
    re.I,
)

VAGUE_HOOK = re.compile(
    r"^(¿\s*)?(sabias que|te has preguntado|hoy te (traigo|cuento|hablo|explico)|en este video|"
    r"atencion[,:]|escucha[,:]|mira[,:]|lo nuevo de|una nueva (funcion|función|caracteristica|"
    r"característica|herramienta)|te (cuento|traigo|explico) )\b",
    re.I,
)

# English function/content words that mark a "Emerging Risks:" style prefix
EN_PREFIX_WORDS = {
    "the", "a", "an", "of", "and", "or", "for", "to", "in", "on", "with", "from", "vs", "versus",
    "new", "how", "why", "what", "when", "who", "best", "top", "update", "breaking", "review",
    "risks", "emerging", "guide", "explained", "report", "live", "special", "exclusive", "watch",
    "intro", "preview", "leak", "leaked", "full", "story", "news",
}


# "2027-28" is a year span, not the figure 28. Only treat the two-digit tail as a
# year suffix when it is the same year or the next one or two years.
_YEAR_SPAN = re.compile(r"\b((?:19|20)\d{2})\s*[-–/]\s*(\d{2})\b")


def _strip_year_span_suffixes(text: str) -> str:
    def repl(m: re.Match) -> str:
        year, tail = m.group(1), m.group(2)
        y = int(year) % 100
        t = int(tail)
        if t in {y, (y + 1) % 100, (y + 2) % 100}:
            return year
        return m.group(0)
    return _YEAR_SPAN.sub(repl, text or "")


def evidence_figures(signals: list[dict], extra_year: bool = True) -> set[str]:
    """Every number that actually appears in the evidence (titles + fact list), not in the model's claims."""
    nums: set[str] = set()
    if extra_year:
        nums.add(str(date.today().year))
    for t in _evidence_texts(signals):
        nums |= _nums(t)
    return nums


def unsourced_figures(text: str, allowed: set[str]) -> list[str]:
    """Figures in `text` that are not in the evidence set. Single digits 0-9 are ignored (same as finalize)."""
    return sorted(n for n in _nums(_strip_year_span_suffixes(text)) - allowed if len(n) > 1 or n not in "0123456789")


def unsourced_figure_lines(lines: list[str], allowed: set[str]) -> list[tuple[str, list[str]]]:
    out = []
    for ln in lines:
        bad = unsourced_figures(ln, allowed)
        if bad:
            out.append((ln, bad))
    return out


def claims_with_invented_figures(claims: list[dict], allowed: set[str]) -> list[dict]:
    """Model-written claims that introduce a number the evidence never stated (the «50%» case)."""
    return [c for c in claims if unsourced_figures(c.get("text") or "", allowed)]


# ------------------------------------------------------------------ repeated lines
def _line_tokens(t: str) -> list[str]:
    return _WORD.findall(_fold(t or ""))


def _near_dup(a: list[str], b: list[str]) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    sa, sb = set(a), set(b)
    # one line is almost contained in the other (paraphrase that only adds a tail)
    shorter, longer = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    if len(shorter) >= 4 and len(shorter & longer) / len(shorter) >= 0.8:
        return True
    inter = len(sa & sb)
    if inter / min(len(sa), len(sb)) >= 0.75 and inter / max(len(sa), len(sb)) >= 0.5:
        return True
    # shared word 4-grams
    if len(a) >= 4 and len(b) >= 4:
        ga = {tuple(a[i:i + 4]) for i in range(len(a) - 3)}
        gb = {tuple(b[i:i + 4]) for i in range(len(b) - 3)}
        if ga and gb and len(ga & gb) / min(len(ga), len(gb)) >= 0.5:
            return True
    return False


def duplicate_pairs(narration: list[str], skip: list[str] | None = None) -> list[tuple[int, int, str, str]]:
    """Index pairs of spoken lines that say (almost) the same thing. `skip` = fixed outro lines."""
    skip_f = {_fold(x) for x in (skip or []) if x}
    toks = []
    for i, ln in enumerate(narration):
        if _fold(ln) in skip_f or len(_line_tokens(ln)) < 3:
            toks.append(None)
        else:
            toks.append(_line_tokens(ln))
    out = []
    for i, a in enumerate(toks):
        if not a:
            continue
        for j in range(i + 1, len(toks)):
            b = toks[j]
            if b and _near_dup(a, b):
                out.append((i, j, narration[i], narration[j]))
    return out


# ------------------------------------------------------------------ the language of the channel
# words that only exist in the other language: a Catalan headline (lavanguardia.com also publishes in Catalan) made the
# writer mix both languages in one script (24-11-2026)
_CATALAN = re.compile(r"(?<!\w)(?:amb|aquest|aquesta|aquests|aquestes|els|dels|als|pels|és|però|perquè|seva|seves|seu|seus|més|només|"
                      r"també|anys|després|fins|estat|molt|sense|així|segons|avui|tots|arriba|arriben|va (?:ser|fer|permetre)|i|"
                      r"[ldsn]['’](?=[a-zà-ú]))(?!\w)|(?<!\w)[ldsn]['’](?=[a-zà-ú])", re.I)
_ENGLISH = re.compile(r"(?<!\w)(?:is|are|was|were|with|that|this|these|have|has|which|from|will|would|they|their|been|because|into|when)(?!\w)", re.I)
_SPANISH_ONLY = re.compile(r"(?<!\w)(?:el|los|las|con|este|esta|estos|estas|pero|una|uno|del|al|que|por|para|su|sus|más|y|también|años|sin|"
                           r"como|después|hasta|fue|muy|según|hoy|lo|se)(?!\w)", re.I)


def foreign_lines(lines: list[str], lang: str, least: int = 3) -> list[str]:
    """Lines of a Spanish script that are really written in Catalan or English. Titles of games or firms do not count:
    it takes several grammar words of the other language, more than the Spanish ones."""
    if lang != "es":
        return []
    out = []
    for x in lines:
        es = len(_SPANISH_ONLY.findall(x or ""))
        for other in (_CATALAN, _ENGLISH):
            n = len(other.findall(x or ""))
            if (n >= least and n >= es) or (other is _CATALAN and n >= 2 and n > es):
                out.append(x)
                break
    return out


# ------------------------------------------------------------------ Spanish titles
def looks_spanish(text: str) -> bool:
    t = text or ""
    if re.search(r"[áéíóúüñ¡¿]", t, re.I):
        return True
    folded = _fold(t)
    if SPANISH_CUES.search(folded) or SPANISH_MORPH.search(folded):
        return True
    # leftover content words after dropping generic brand tokens
    rest = [w for w in _WORD.findall(t) if _fold(w) not in GENERIC_NAMES and not w.isdigit()]
    return bool(rest) and all(SPANISH_MORPH.search(_fold(w)) or SPANISH_CUES.search(_fold(w)) for w in rest)


def _prefix_is_english(prefix: str) -> bool:
    """True for 'Emerging Risks' / 'Breaking Update'; false for 'Windows 11' or 'RAM +369% en un año'."""
    if looks_spanish(prefix):
        return False
    words = re.findall(r"[A-Za-z]+", prefix)
    if not words:
        return False
    low = [w.lower() for w in words]
    if any(w in EN_PREFIX_WORDS for w in low):
        return True
    # two or more alphabetic tokens, all ASCII, none is a single-letter acronym we keep
    if len(words) >= 2 and all(w.isascii() and w.isalpha() for w in words):
        # a lone brand + filler like "Windows Update" still has an English word; already caught
        # "Intel Arc" has no EN_PREFIX_WORDS — two Title Case English-looking words: strip
        return True
    return False


def strip_english_prefix(title: str) -> str:
    """Drop a leading English label ('Emerging Risks: …') and keep the Spanish rest."""
    t = (title or "").strip()
    m = re.match(r"^(.{1,40}?)(\s*[:—–\-]\s+)(.+)$", t)
    if not m:
        return t
    if _prefix_is_english(m.group(1)):
        return m.group(3).strip()
    return t


def polish_titles(titles: list[str], lang: str) -> list[str]:
    if lang != "es":
        return titles
    out, bad = [], []
    for t in titles:
        short = strip_english_prefix(t)
        if len(short.split()) >= 4 or not looks_spanish(short):
            t = short                # else "The Game Awards 2026: Lista Completa" became «Lista Completa», which says nothing
        elif short != t:
            out.append(t)
            continue
        (out if looks_spanish(t) else bad).append(t)
    if not out:   # only fail when NO title is Spanish; a non-Spanish alternative is just dropped (23-11)
        raise ValueError(f"title is not in Spanish (remove English, write it in Spanish): {bad[0] if bad else ''}")
    return out


# ------------------------------------------------------------------ hook
def evidence_specifics(signals: list[dict]) -> set[str]:
    """Distinctive terms and figures the hook can hang on (not generic brand names)."""
    specs: set[str] = set()
    for t in _evidence_texts(signals):
        specs |= {n for n in _nums(t) if len(n) > 1 or n not in "0123456789"}
        for w in _WORD.findall(t):
            if len(w) < 4:
                continue
            fl = _fold(w)
            if fl in GENERIC_NAMES:
                continue
            if w[0].isupper() or w.isupper() or any(c.isdigit() for c in w):
                specs.add(fl)
        # multi-word proper names (Emerging Risks)
        for m in re.finditer(r"\b([A-ZÁÉÍÓÚÑ][\w+\-]*(?:\s+[A-ZÁÉÍÓÚÑ][\w+\-]*)+)\b", t):
            specs.add(_fold(m.group(1)))
    return specs


def hook_problems(hook: str, signals: list[dict], lang: str) -> str | None:
    if lang != "es":
        return None
    h = hook or ""
    if VAGUE_HOOK.search(_fold(h).lstrip("¿¡ ")):
        return ("the hook is a generic opener ('¿sabías que…', 'hoy te traigo…', 'lo nuevo de…'); "
                "rewrite it around a specific figure or named fact from the EVIDENCE")
    specs = evidence_specifics(signals)
    if not specs:
        return None
    folded = _fold(h)
    # figures must match as numbers (so "15" counts; "15" as a substring of "150" must not)
    allowed = evidence_figures(signals)
    fig_hit = any(n in allowed and (len(n) > 1 or n not in "0123456789") for n in _nums(h))
    name_hit = any(s in folded for s in specs if len(s) >= 3 and not s.isdigit())
    if not fig_hit and not name_hit:
        return ("the hook must use a specific figure or named fact from the EVIDENCE "
                f"(for example: {', '.join(sorted(specs, key=len, reverse=True)[:5])})")
    return None


# ------------------------------------------------------------------ punctuation
def punctuation_problems(narration: list[str], lang: str) -> str | None:
    if lang != "es":
        return None
    text = " ".join(narration)
    missing = []
    for ln in narration:
        if re.search(r"\?$", ln.strip()) and "¿" not in ln:
            missing.append(ln)
        if re.search(r"!$", ln.strip()) and "¡" not in ln:
            missing.append(ln)
    if missing:
        return ("Spanish questions/exclamations need ¿…? and ¡…! (the voice reads them with more colour): "
                + missing[0][:120])
    if "¿" not in text and "¡" not in text:
        return ("add at least one natural ¿…? or ¡…! in the spoken lines "
                "(a question to the viewer or a short exclamation; the voice is expressive)")
    return None


# ------------------------------------------------------------------ chapters (script side)
def chapter_problems(script: dict, kind: str, duration_s: float | None = None) -> str | None:
    if kind != "long":
        return None
    from .budget import min_chapters
    outline = script.get("longform_outline") or []
    if outline:
        need = max(3, min(12, len(outline)))
    else:
        need = min_chapters(duration_s) if duration_s else 3
    titles = [b.get("chapter") for b in script.get("beats") or [] if (b.get("chapter") or "").strip()]
    uniq = []
    for t in titles:
        k = _fold(t)
        if k not in {_fold(u) for u in uniq}:
            uniq.append(t)
    if len(uniq) < need:
        return (f"a long video of ~{int(duration_s or 0)} s needs at least {need} different chapter titles "
                f"(now {len(uniq)}: {uniq or 'none'}); put \"chapter\" on the first beat of each section")
    return None
