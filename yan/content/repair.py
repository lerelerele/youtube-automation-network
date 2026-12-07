"""Automatic repairs that run BEFORE the quality gates (finalize / check_chapter).

The gates are unchanged and still strict. These helpers only fix things that can be fixed
without inventing content, so a draft is not thrown away for a cosmetic or local problem:

  - empty thumbnail_text      -> built from the best title (no new facts)
  - missing ¿ / ¡             -> inserted; if the script has none at all, one plain viewer
                                 question is added to the CTA (no figure, no claim)
  - figure / year not in any source -> the sentence that says it is removed
                                 (on-screen texts lose the figure; invented claims are dropped)
  - sentence too similar to a source (claims, titles AND article text) -> paraphrased by the LLM;
                                 if it is still too similar, the sentence is removed
  - two beats that open with the same words -> only those beats get a new opening (LLM)
  - a beat that restates another one -> the later beat is removed if enough beats remain

Every change is listed in s["repairs"] so the video notes can say what was touched.
"""
from __future__ import annotations

import difflib
import json
import logging
import re

log = logging.getLogger(__name__)

# not after an initial or abbreviation inside a name: "Mouse: P.I. For Hire", "Manni L. Perez", "Warner Bros. Pictures"
_SENT_SPLIT = re.compile(r"(?<=[.!?…])(?<![\s.][A-Z]\.)(?<!Bros\.)(?<!\bvs\.)(?<!\bJr\.)(?<!\bDr\.)(?<!\bSr\.)\s+(?=[¿¡\"«(A-ZÁÉÍÓÚÑ0-9])")
SIM_RATIO = 0.72          # SequenceMatcher ratio on word lists that counts as "too similar"
SIM_RUN = 8               # or this many consecutive words shared with one source sentence
SIM_MIN_WORDS = 7         # shorter sentences are not compared (names, short facts)


def _note(s: dict, kind: str, detail: str) -> None:
    s.setdefault("repairs", []).append({"kind": kind, "detail": detail[:240]})


def split_sentences(text: str) -> list[str]:
    t = (text or "").strip()
    if not t:
        return []
    return [p.strip() for p in _SENT_SPLIT.split(t) if p.strip()]


def _join(sents: list[str]) -> str:
    return " ".join(x.strip() for x in sents if x and x.strip()).strip()


# ------------------------------------------------------------------ thumbnail
_THUMB_STOP = {"el", "la", "los", "las", "un", "una", "de", "del", "al", "y", "en", "por", "para",
               "que", "con", "su", "sus", "the", "a", "of", "and", "to", "in", "es", "lo", "se"}


def thumbnail_from_title(title: str, max_words: int = 3) -> str:
    """Short thumbnail text from a title: keep a figure if there is one, then the strongest words."""
    words = re.findall(r"[+\-]?\d[\d.,]*\s?%?|[^\W_]+(?:[-'’][^\W_]+)*", title or "")
    nums = [w for w in words if re.match(r"[+\-]?\d", w)]
    rest = [w for w in words if not re.match(r"[+\-]?\d", w) and w.lower() not in _THUMB_STOP]
    pick = (nums[:1] + rest)[:max_words] if nums else rest[:max_words]
    out = " ".join(pick).strip()
    return out.upper() if out else (title or "").strip()[:24].upper()


def fill_thumbnail(s: dict) -> None:
    if (s.get("thumbnail_text") or "").strip():
        return
    titles = [t for t in (s.get("titles") or []) if (t or "").strip()]
    if not titles and s.get("title"):
        titles = [s["title"]]
    if not titles:
        return
    s["thumbnail_text"] = thumbnail_from_title(titles[0])
    _note(s, "thumbnail", f"thumbnail_text vacío -> «{s['thumbnail_text']}» desde el título")


# ------------------------------------------------------------------ ¿ ¡
def _mark_sentence(sent: str) -> str:
    t = sent.strip()
    if t.endswith("?") and "¿" not in t:
        lead = re.match(r"^([\"«(\s]*)", t).group(1)
        t = lead + "¿" + t[len(lead):]
    if t.endswith("!") and "¡" not in t:
        lead = re.match(r"^([\"«(\s]*)", t).group(1)
        t = lead + "¡" + t[len(lead):]
    return t


def mark_text(text: str) -> str:
    sents = split_sentences(text)
    if not sents:
        return text
    return _join(_mark_sentence(x) for x in sents)


VIEWER_QUESTION = {"es": "¿Y tú qué opinas?"}


def fix_spanish_marks(s: dict, lang: str) -> None:
    if lang != "es":
        return
    changed = False
    for b in s.get("beats") or []:
        v = b.get("voice") or ""
        nv = mark_text(v)
        if nv != v:
            b["voice"], changed = nv, True
    hooks = s.get("hooks") or []
    for i, h in enumerate(hooks):
        nh = mark_text(h)
        if nh != h:
            hooks[i], changed = nh, True
    for k in ("cta", "loop_line"):
        if s.get(k):
            nv = mark_text(s[k])
            if nv != s[k]:
                s[k], changed = nv, True
    if changed:
        _note(s, "punctuation", "añadidos ¿/¡ que faltaban al inicio de preguntas/exclamaciones")
    spoken = " ".join([b.get("voice") or "" for b in s.get("beats") or []] + [s.get("cta") or ""])
    if "¿" not in spoken and "¡" not in spoken:
        q = VIEWER_QUESTION["es"]
        cta = (s.get("cta") or "").strip()
        s["cta"] = (cta + (" " if cta else "") + q).strip()
        _note(s, "punctuation", f"sin ningún ¿…? ni ¡…!: se añade al CTA «{q}»")


# ------------------------------------------------------------------ removing a sentence without orphans
# a sentence that leans on the one before it: without that one it makes no sense (23-11: «Su interpretación añade…»)
_LEANS = re.compile(
    r"^[¿¡\"«(]*(?:su|sus|este|esta|estos|estas|ese|esa|esos|esas|aquel|aquella|esto|eso|él|ella|ellos|ellas|"
    r"ambos|ambas|dicho|dicha|dichos|dichas|por eso|por ello|por tanto|por lo tanto|de ahí|así que|de esta forma|"
    r"de este modo|con ello|con esto|gracias a (?:ello|esto|eso)|lo mismo|ahí|allí|entonces|el otro|la otra|"
    r"el mismo|la misma|le siguen?|les sigue|lo acompañan?|la acompañan?|se trata de|no es casualidad|"
    r"es decir|o sea|en otras palabras)\b", re.I)
# "este año", "esta edición"... point at the calendar or the topic, not at the sentence before
_POINTS_AWAY = re.compile(
    r"^[¿¡\"«(]*(?:este|esta|estos|estas|ese|esa)\s+(?:año|mes|semana|temporada|edición|noche|vez|vídeo|"
    r"lunes|martes|miércoles|jueves|viernes|sábado|domingo|otoño|invierno|verano|primavera|diciembre|noviembre)\b", re.I)
_LINK = re.compile(r"^(además|también|asimismo|sin embargo|no obstante|de hecho|pero|aun así|por su parte|"
                   r"en cambio|al mismo tiempo|por otro lado|por otra parte)\b,?\s+", re.I)


def leans_on_previous(sent: str) -> bool:
    return bool(_LEANS.match(sent or "")) and not _POINTS_AWAY.match(sent or "")


def detach(sent: str) -> str | None:
    """The sentence as it can stand once the one before it is gone; None if it cannot."""
    m = _LINK.match(sent)
    if m:
        sent = sent[m.end():]
        sent = sent[:1].upper() + sent[1:]
    return None if leans_on_previous(sent) or len(sent.split()) < 3 else sent


def remove_sentences(beats: list[dict], changes: dict[tuple[int, int], str | None], s: dict | None = None) -> list[dict]:
    """New beats after replacing (text) or removing (None) sentences by (beat, sentence) index. What leaned on a
    removed sentence goes with it, also at the start of the next beat of the same chapter."""
    out, gone = [], False
    for bi, b in enumerate(beats):
        if (b.get("chapter") or "").strip():
            gone = False
        sents, keep = split_sentences(b.get("voice") or ""), []
        touched = False
        for si, x in enumerate(sents):
            if (bi, si) in changes:
                new = changes[(bi, si)]
                touched, gone = True, not new
                if new:
                    keep.append(new)
                continue
            if gone:
                y = detach(x)
                if y is None:
                    touched = True
                    if s is not None:
                        _note(s, "orphan", f"frase quitada porque dependía de la anterior: «{x}»")
                    continue                # still gone: the next one may lean on this one
                touched, x = touched or y != x, y
            gone = False
            keep.append(x)
        out.append(dict(b, voice=_join(keep)) if touched else b)
    return out


# ------------------------------------------------------------------ the same words twice in a row
def echo_fix(prev: str, sent: str) -> str | None:
    """`sent` without what `prev` has just said («…que la maniobra tuvo éxito. La maniobra tuvo éxito, aunque X» -> «Eso sí, X»).
    None = it only repeats; the same text = nothing to do."""
    a, b = _toks(prev), _toks(sent)
    if len(b) < 4:
        return sent
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    if m.size < 4 or m.b != 0:
        return sent
    head = re.match(r"^([^,;:]+)[,;:]\s+(.+)$", sent)
    if head and len(_toks(head.group(1))) <= m.size + 1 and len(_toks(head.group(2))) >= 4:
        rest = head.group(2)
        link = re.match(r"^(aunque|pero|si bien|y|mientras que)\s+", rest, re.I)
        if link:
            rest = rest[link.end():]
            return ("Eso sí, " + rest) if link.group(1).lower() in ("aunque", "pero", "si bien") else rest[:1].upper() + rest[1:]
        return rest[:1].upper() + rest[1:]
    return None if m.size >= 0.6 * len(b) else sent


def drop_echoes(s: dict) -> None:
    beats, prev = s.get("beats") or [], ""
    changes: dict = {}
    for bi, b in enumerate(beats):
        for si, x in enumerate(split_sentences(b.get("voice") or "")):
            y = echo_fix(prev, x) if prev else x
            if y != x:
                changes[(bi, si)] = y
                _note(s, "echo", f"repetía la frase anterior: «{x}»" + (f" -> «{y}»" if y else ""))
            prev = y or prev
    if changes:
        new = remove_sentences(beats, changes, s)
        s["beats"] = [b for b in new if (b.get("voice") or "").strip()] or beats


# ------------------------------------------------------------------ figures
def strip_unsourced_figures(s: dict, signals: list[dict], min_beats: int = 1) -> None:
    """Remove every sentence that states a figure/year that no source states."""
    from .quality import evidence_figures, unsourced_figures
    allowed = evidence_figures(signals)
    beats = s.get("beats") or []
    keep = []
    drop: dict = {}
    for bi, b in enumerate(beats):
        for si, x in enumerate(split_sentences(b.get("voice") or "")):
            bad = unsourced_figures(x, allowed)
            if bad:
                drop[(bi, si)] = None
                _note(s, "figure", f"frase quitada por cifra sin fuente {bad}: «{x}»")
    beats = remove_sentences(beats, drop, s)
    for b in beats:
        for key in ("on_screen",):
            if b.get(key) and unsourced_figures(b[key], allowed):
                _note(s, "figure", f"{key} sin cifra inventada: «{b[key]}»")
                b[key] = ""
        vis = b.get("visual") if isinstance(b.get("visual"), dict) else None
        if vis:
            for key in ("big", "small"):
                if vis.get(key) and unsourced_figures(vis[key], allowed):
                    _note(s, "figure", f"visual.{key} sin cifra inventada: «{vis[key]}»")
                    vis[key] = ""
            items = vis.get("items")
            if isinstance(items, list):
                vis["items"] = [i for i in items if not unsourced_figures(str(i), allowed)]
        if b["voice"]:
            keep.append(b)
    if len(keep) >= min_beats:
        s["beats"] = keep
    hooks = s.get("hooks") or []
    clean_hooks = [h for h in hooks if not unsourced_figures(h or "", allowed)]
    if len(clean_hooks) < len(hooks):
        _note(s, "figure", f"{len(hooks) - len(clean_hooks)} ganchos descartados por cifra sin fuente")
        if clean_hooks:
            s["hooks"] = clean_hooks
    titles = s.get("titles") or []
    clean_titles = [t for t in titles if not unsourced_figures(t or "", allowed)]
    if len(clean_titles) < len(titles):
        _note(s, "figure", f"{len(titles) - len(clean_titles)} títulos descartados por cifra sin fuente")
        if clean_titles:
            s["titles"] = clean_titles
    for k in ("cta", "description", "loop_line"):
        if s.get(k):
            sents = split_sentences(s[k]) if k != "description" else re.split(r"(?<=[.!?])\s+", s[k])
            good = [x for x in sents if not unsourced_figures(x, allowed)]
            if len(good) < len(sents):
                _note(s, "figure", f"{k}: quitadas frases con cifra sin fuente")
                s[k] = _join(good)
    if s.get("thumbnail_text") and unsourced_figures(s["thumbnail_text"], allowed):
        _note(s, "figure", f"thumbnail_text con cifra sin fuente «{s['thumbnail_text']}» -> se rehace")
        s["thumbnail_text"] = ""
    if s.get("thumbnail_sub") and unsourced_figures(s["thumbnail_sub"], allowed):
        _note(s, "figure", f"thumbnail_sub con cifra sin fuente «{s['thumbnail_sub']}» -> se quita")
        s["thumbnail_sub"] = ""
    claims = s.get("claims") or []
    s["claims"] = [c for c in claims if not (isinstance(c, dict) and unsourced_figures(c.get("text") or "", allowed))]


# ------------------------------------------------------------------ copying
def _toks(t: str) -> list[str]:
    from .script import _WORD, _fold
    return _WORD.findall(_fold(t or ""))


def source_sentences(signals: list[dict]) -> list[list[str]]:
    """Tokenised sentences from claims, titles and the article text of every source."""
    from .script import _evidence_texts
    from .budget import _article_text
    from ..research.news import is_list_fact
    texts = list(_evidence_texts(signals))
    for sig in signals:
        art = _article_text(sig)
        if art:
            texts += [x for ln in art.split("\n") if not is_list_fact(ln.strip())
                      for x in re.split(r"(?<=[.!?])\s+", ln)]
    out, seen = [], set()
    for t in texts:
        if is_list_fact(t):
            continue
        w = _toks(t)
        if len(w) < SIM_MIN_WORDS:
            continue
        k = " ".join(w)
        if k in seen:
            continue
        seen.add(k)
        out.append(w)
    return out


def _longest_run(a: list[str], b: list[str]) -> int:
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    return m.size


def too_similar(sentence: str, src: list[list[str]], ratio: float = SIM_RATIO, run: int = SIM_RUN) -> bool:
    w = _toks(sentence)
    if len(w) < SIM_MIN_WORDS:
        return False
    sw = set(w)
    for s2 in src:
        inter = len(sw & set(s2))
        if inter < min(len(sw), len(s2)) * 0.45 and inter < run:
            continue
        if _longest_run(w, s2) >= run:
            return True
        if difflib.SequenceMatcher(None, w, s2, autojunk=False).ratio() >= ratio:
            return True
    return False


PARAPHRASE_PROMPT = """PARAPHRASE_SENTENCES
Rewrite each sentence below in {lang_name}, in your own words, for a spoken YouTube video.
Keep exactly the same facts, names and figures (same digits). Do not add any fact or number.
Change the sentence structure and the wording; do not reuse runs of 5 or more words from the original.
Return JSON only: {{"rewrites": ["...", "..."]}} with one rewrite per sentence, same order.

SENTENCES:
{items}
"""


def paraphrase(llm, sentences: list[str], lang: str) -> list[str]:
    from .llm import extract_json
    from .script import LANG_NAME
    if not sentences:
        return []
    items = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(sentences))
    raw = extract_json(llm.complete(PARAPHRASE_PROMPT.format(lang_name=LANG_NAME.get(lang, lang), items=items),
                                    "You rewrite sentences. Output JSON only."))
    rew = raw.get("rewrites") if isinstance(raw, dict) else raw
    if not isinstance(rew, list):
        raise ValueError("paraphrase JSON must have a 'rewrites' list")
    out = []
    for i, x in enumerate(sentences):
        r = rew[i] if i < len(rew) and isinstance(rew[i], str) and rew[i].strip() else x
        out.append(r.strip())
    return out


def repair_copies(s: dict, signals: list[dict], llm, lang: str) -> None:
    """Paraphrase sentences too close to a source; drop the ones that stay too close."""
    src = source_sentences(signals)
    if not src:
        return
    flagged = []          # (beat index, sentence index, text)
    for bi, b in enumerate(s.get("beats") or []):
        for si, x in enumerate(split_sentences(b.get("voice") or "")):
            if too_similar(x, src):
                flagged.append((bi, si, x))
    if not flagged:
        return
    rewrites = [x for _, _, x in flagged]
    if llm is not None:
        try:
            rewrites = paraphrase(llm, rewrites, lang)
        except Exception as e:          # the LLM step may fail; then we only drop
            log.warning("paraphrase failed: %s", str(e)[:200])
    from .quality import evidence_figures, unsourced_figures
    allowed = evidence_figures(signals)
    changes: dict[tuple[int, int], str | None] = {}
    for (bi, si, orig), new in zip(flagged, rewrites):
        ok = new and new != orig and not too_similar(new, src) and not unsourced_figures(new, allowed)
        if ok:
            _note(s, "copy", f"parafraseada: «{orig}» -> «{new}»")
        else:
            _note(s, "copy", f"frase demasiado parecida a la fuente, quitada: «{orig}»")
        changes[(bi, si)] = new if ok else None
    beats = remove_sentences(s.get("beats") or [], changes, s)
    s["beats"] = [b for b in beats if (b.get("voice") or "").strip()]


# ------------------------------------------------------------------ openers / repeated ideas
def opener_conflicts(lines: list[str], prev: list[str] | None = None) -> list[int]:
    """Indices (in `lines`) whose opening repeats the previous line or a 2-word opener used 3+ times."""
    from collections import Counter
    from .budget import opener_tokens
    from .script import _WORD, _fold
    prev = list(prev or [])[-4:]
    trail = prev + list(lines)
    keys = [opener_tokens(x, 3) if len(_WORD.findall(_fold(x))) >= 4 else None for x in trail]
    bad = set()
    for i in range(1, len(keys)):
        a, b = keys[i - 1], keys[i]
        if a and b and a[:2] == b[:2] and i >= len(prev):
            bad.add(i - len(prev))
    counts = Counter(k[:2] for k in keys if k and len(k) >= 2)
    for op, n in counts.items():
        if n >= 3:
            idxs = [i for i, k in enumerate(keys) if k and k[:2] == op and i >= len(prev)]
            # keep the first use, re-open the others
            first_global = min(i for i, k in enumerate(keys) if k and k[:2] == op)
            bad |= {i - len(prev) for i in idxs if i != first_global}
    return sorted(i for i in bad if 0 <= i < len(lines))


REOPEN_PROMPT = """REOPEN_LINES
Each line below starts with words that are already used by a nearby line ({banned}).
Rewrite ONLY the opening of each line so it starts differently (different first two words), in {lang_name}.
Keep every fact, name and figure; do not add facts; keep the rest of the line as close as possible.
Return JSON only: {{"lines": ["...", "..."]}} in the same order.

LINES:
{items}
"""


def reopen_lines(llm, lines: list[str], banned: list[str], lang: str) -> list[str]:
    from .llm import extract_json
    from .script import LANG_NAME
    items = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(lines))
    raw = extract_json(llm.complete(
        REOPEN_PROMPT.format(banned=", ".join(f"«{b}»" for b in banned[:20]) or "-",
                             lang_name=LANG_NAME.get(lang, lang), items=items),
        "You edit the first words of sentences. Output JSON only."))
    out = raw.get("lines") if isinstance(raw, dict) else raw
    if not isinstance(out, list):
        raise ValueError("reopen JSON must have a 'lines' list")
    return [(out[i].strip() if i < len(out) and isinstance(out[i], str) and out[i].strip() else x)
            for i, x in enumerate(lines)]


def repair_openers(beats: list[dict], llm, lang: str, prev: list[str] | None = None,
                   s: dict | None = None) -> list[dict]:
    from .budget import opener_tokens
    lines = [(b.get("voice") or "").strip() for b in beats]
    bad = opener_conflicts(lines, prev)
    if not bad or llm is None:
        return beats
    banned = sorted({" ".join(opener_tokens(x, 3)[:2]) for x in list(prev or [])[-4:] + lines if x})
    try:
        new = reopen_lines(llm, [lines[i] for i in bad], banned, lang)
    except Exception as e:
        log.warning("reopen failed: %s", str(e)[:200])
        return beats
    for i, nl in zip(bad, new):
        if nl and nl != lines[i]:
            if s is not None:
                _note(s, "opener", f"nuevo inicio: «{lines[i][:60]}» -> «{nl[:60]}»")
            beats[i]["voice"] = nl
    return beats


def drop_repeated_beats(beats: list[dict], min_beats: int, s: dict | None = None,
                        others: list[str] | None = None) -> list[dict]:
    """Remove a later beat that restates an earlier one (or a line in `others`), if enough beats remain."""
    from .quality import duplicate_pairs
    out = list(beats)
    changed = True
    while changed and len(out) > min_beats:
        changed = False
        lines = list(others or []) + [(b.get("voice") or "") for b in out]
        off = len(others or [])
        for i, j, a, b in duplicate_pairs(lines):
            jj = j - off
            if 0 <= jj < len(out):
                if s is not None:
                    _note(s, "repeat", f"beat quitado por repetir idea: «{b[:80]}»")
                out.pop(jj)
                changed = True
                break
    return out


# ------------------------------------------------------------------ whole script
def repair_gate_copies(s: dict, signals: list[dict], llm, lang: str, min_beats: int = 1) -> None:
    """Fix what finalize()'s originality gate (script.copied_lines) would reject, in hooks, CTA and beats.

    repair_copies() only looks at beats with its own similarity test; on 23-11 the 8-min script died
    because a HOOK copied the source. Uses the gate's own test so a repaired script cannot fail it.
    """
    from .script import copied_lines
    gate = lambda t: bool(t and copied_lines([t], signals, lang))  # noqa: E731
    hooks = [h for h in (s.get("hooks") or []) if isinstance(h, str)]
    bad_hooks = [h for h in hooks if gate(h)]
    if bad_hooks:
        new = bad_hooks
        if llm is not None:
            try:
                new = paraphrase(llm, bad_hooks, lang)
            except Exception as e:
                log.warning("paraphrase hooks failed: %s", str(e)[:200])
        fixed = dict(zip(bad_hooks, new))
        out = []
        for h in hooks:
            if h not in fixed:
                out.append(h)
                continue
            r = fixed[h]
            if r and r != h and not gate(r):
                _note(s, "copy", f"gancho parafraseado: «{h}» -> «{r}»")
                out.append(r)
            else:
                _note(s, "copy", f"gancho quitado por copiar la fuente: «{h}»")
        if len(out) >= 3:
            s["hooks"] = out
    cta = s.get("cta")
    if isinstance(cta, str) and gate(cta):
        _note(s, "copy", f"CTA cambiado por copiar la fuente: «{cta}»")
        s["cta"] = "¿Y tú qué opinas? Te leo en los comentarios."
    beats = s.get("beats") or []
    flagged = [(bi, si, x) for bi, b in enumerate(beats)
               for si, x in enumerate(split_sentences(b.get("voice") or "")) if gate(x)]
    # a run of copied words across two sentences (23-11: it cost a whole 9-minute attempt): rewrite the second one
    hit = {bi for bi, _, _ in flagged}
    for bi, b in enumerate(beats):
        sents = split_sentences(b.get("voice") or "")
        if bi not in hit:
            flagged += [(bi, si, sents[si]) for si in range(1, len(sents)) if gate(f"{sents[si - 1]} {sents[si]}")]
    if not flagged:
        return
    rewrites = [x for _, _, x in flagged]
    if llm is not None:
        try:
            rewrites = paraphrase(llm, rewrites, lang)
        except Exception as e:
            log.warning("paraphrase failed: %s", str(e)[:200])
    from .quality import evidence_figures, unsourced_figures
    allowed = evidence_figures(signals)
    changes: dict[tuple[int, int], str | None] = {}
    for (bi, si, orig), new in zip(flagged, rewrites):
        ok = bool(new) and new != orig and not gate(new) and not unsourced_figures(new, allowed)
        _note(s, "copy", f"parafraseada: «{orig}» -> «{new}»" if ok else f"frase copiada quitada: «{orig}»")
        changes[(bi, si)] = new if ok else None
    new_beats = remove_sentences(beats, changes, s)
    for k, b in enumerate(new_beats):           # still copied as a whole: drop its last sentences
        sents = split_sentences(b.get("voice") or "")
        while len(sents) > 1 and gate(_join(sents)):
            _note(s, "copy", f"frase quitada por copiar la fuente junto a la anterior: «{sents.pop()}»")
        new_beats[k] = dict(b, voice=_join(sents))
    kept = [b for b in new_beats if (b.get("voice") or "").strip()]
    s["beats"] = kept if len(kept) >= min_beats else new_beats


def strip_ungrounded_names(s: dict, channel, signals: list[dict], lang: str, min_beats: int = 1) -> None:
    """Drop spoken sentences (hooks, beats) naming something that is in no source.

    Same test as finalize()'s grounding gate; like strip_unsourced_figures, a sentence with an
    invented name goes away instead of killing the whole (8-min) script (23-11).
    """
    from .script import extra_known, ungrounded_names
    known = extra_known(channel)
    bad = lambda t: bool(t and ungrounded_names([t], signals, known, lang))  # noqa: E731
    tol = int(channel.get("strategy", "max_ungrounded_names", 3)) if hasattr(channel, "get") else 3
    spoken = [h for h in (s.get("hooks") or []) if isinstance(h, str)] + [b.get("voice") or "" for b in s.get("beats") or []]
    if tol < 0 or len(ungrounded_names(spoken, signals, known, lang)) <= tol:
        return   # within what the grounding gate tolerates: keep the script as written
    hooks = [h for h in (s.get("hooks") or []) if isinstance(h, str)]
    good = [h for h in hooks if not bad(h)]
    if len(good) >= 3 and len(good) < len(hooks):
        for h in hooks:
            if h not in good:
                _note(s, "name", f"gancho quitado por nombre sin fuente: «{h}»")
        s["hooks"] = good
    beats = s.get("beats") or []
    drop: dict = {}
    for bi, b in enumerate(beats):
        for si, x in enumerate(split_sentences(b.get("voice") or "")):
            if bad(x):
                drop[(bi, si)] = None
                _note(s, "name", f"frase quitada por nombre sin fuente: «{x}»")
    new_beats = remove_sentences(beats, drop, s)
    kept = [b for b in new_beats if (b.get("voice") or "").strip()]
    if len(kept) >= min_beats:
        s["beats"] = kept


def repair_script(s: dict, channel, signals: list[dict], llm=None) -> dict:
    """Run every repair on a draft before finalize(). Never raises for content."""
    from .script import BEATS, sanitize
    if not isinstance(s, dict):
        return s
    sanitize(s)
    lang = getattr(channel, "language", None) or "es"
    kind = (channel.get("format") or {}).get("kind", "short") if hasattr(channel, "get") else "short"
    lo = BEATS["long" if kind == "long" else "short"][0]
    fill_thumbnail(s)
    strip_unsourced_figures(s, signals, min_beats=lo)
    fill_thumbnail(s)
    try:
        repair_copies(s, signals, llm, lang)
    except Exception as e:
        log.warning("repair_copies failed: %s", str(e)[:200])
    beats = s.get("beats") or []
    if len(beats) > lo:
        s["beats"] = drop_repeated_beats(beats, lo, s)
    # hook vs beat: if every hook restates a beat, drop the restating beat (keeps the hook)
    try:
        from .quality import duplicate_pairs
        hooks = s.get("hooks") or []
        voices = [b.get("voice") or "" for b in s.get("beats") or []]
        if hooks and voices and all(any(duplicate_pairs([h, v]) for v in voices) for h in hooks):
            h = hooks[0]
            keep = [b for b in s["beats"] if not duplicate_pairs([h, b.get("voice") or ""])]
            if len(keep) >= lo:
                _note(s, "repeat", "beat quitado porque repetía el gancho")
                s["beats"] = keep
    except Exception:
        pass
    s["beats"] = repair_openers(s.get("beats") or [], llm, lang, s=s)
    try:
        repair_gate_copies(s, signals, llm, lang, min_beats=lo)
    except Exception as e:
        log.warning("repair_gate_copies failed: %s", str(e)[:200])
    drop_echoes(s)
    try:
        repair_stale_dates(s, signals, llm, lang)
    except Exception as e:
        log.warning("repair_stale_dates failed: %s", str(e)[:200])
    fix_spanish_marks(s, lang)
    return s


def _stale_line(text: str, today=None) -> bool:
    from .longform import stale_future, _RELATIVE
    t = text or ""
    return bool(stale_future(t, today=today) or _RELATIVE.search(t))


def _rewrite_stale(llm, sentences: list[str], lang: str, today) -> dict[str, str]:
    """Map old sentence -> past-tense rewrite. Empty if the model does not cooperate."""
    from .llm import extract_json
    if not llm or not sentences:
        return {}
    numbered = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(sentences))
    prompt = (
        f"Today is {today.isoformat()}. Language: {lang}.\n"
        "Each numbered sentence talks about a date that has ALREADY passed, but it still uses the future "
        "or a relative word (próximo, este jueves, mañana, se espera, pasará). "
        "Rewrite each one in the past tense, same facts, same length or shorter. "
        "Say the calendar date (el 19 de noviembre), never «próximo» / «pasará» / «este jueves» / «mañana» "
        "for that date. If the sentence has no remaining fact once the date is past, omit it.\n\n"
        f"{numbered}\n\nReturn JSON only: {{\"1\": \"rewritten sentence\", ...}}"
    )
    try:
        raw = extract_json(llm.complete(prompt, "You fix dates in a Spanish voice-over. Output JSON only."))
    except Exception as e:
        log.warning("stale-date rewrite failed: %s", str(e)[:200])
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for i, old in enumerate(sentences):
        v = raw.get(str(i + 1)) or raw.get(i + 1)
        if isinstance(v, str) and v.strip() and not _stale_line(v, today):
            out[old] = v.strip()
    return out


def repair_stale_dates(s: dict, signals: list[dict], llm=None, lang: str = "es", today=None) -> dict:
    """If the script mentions a date that is already past with future tense or «próximo», rewrite that
    line in the past (or drop it). Owner, 25-11-2026: «pasará el 19 de noviembre» published on the 25th."""
    from datetime import date as _date
    today = today or _date.today()
    stale_sents = []
    for b in s.get("beats") or []:
        for sent in split_sentences(b.get("voice") or ""):
            if _stale_line(sent, today):
                stale_sents.append(sent)
    for field in ("hook", "cta", "loop_line", "description"):
        t = s.get(field)
        if isinstance(t, str) and _stale_line(t, today):
            stale_sents.extend(split_sentences(t))
    for h in s.get("hooks") or []:
        if isinstance(h, str) and _stale_line(h, today):
            stale_sents.extend(split_sentences(h))
    seen, uniq = set(), []
    for x in stale_sents:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    rewrites = _rewrite_stale(llm, uniq, lang, today) if uniq else {}

    def apply_text(text: str) -> str | None:
        if not text:
            return text
        parts = split_sentences(text)
        kept, changed = [], False
        for sent in parts:
            if not _stale_line(sent, today):
                kept.append(sent)
                continue
            nxt = rewrites.get(sent)
            if nxt and not _stale_line(nxt, today):
                kept.append(nxt)
                changed = True
            else:
                changed = True
        if not changed:
            return text
        if not kept:
            return None
        return _join(kept)

    for b in s.get("beats") or []:
        newv = apply_text(b.get("voice") or "")
        if newv is None:
            _note(s, "stale-date", "frase de fecha pasada en futuro, quitada")
            b["voice"] = ""
        elif newv != (b.get("voice") or ""):
            _note(s, "stale-date", f"pasado: «{(b.get('voice') or '')[:120]}» -> «{newv[:120]}»")
            b["voice"] = newv
    s["beats"] = [b for b in (s.get("beats") or []) if (b.get("voice") or "").strip()]
    if isinstance(s.get("hooks"), list):
        new_hooks = []
        for h in s["hooks"]:
            if not isinstance(h, str):
                continue
            t = apply_text(h)
            if t:
                new_hooks.append(t)
        if new_hooks:
            s["hooks"] = new_hooks
    hook = s.get("hook")
    if isinstance(hook, str) and _stale_line(hook, today):
        t = apply_text(hook)
        if t:
            s["hook"] = t
        elif any(isinstance(h, str) and not _stale_line(h, today) for h in (s.get("hooks") or [])):
            s["hook"] = next(h for h in s["hooks"] if isinstance(h, str) and not _stale_line(h, today))
            _note(s, "stale-date", "gancho sustituido: fecha pasada en futuro")
    for field in ("cta", "loop_line", "description"):
        t = s.get(field)
        if isinstance(t, str) and _stale_line(t, today):
            nxt = apply_text(t)
            if nxt:
                s[field] = nxt
            elif field != "description":
                s[field] = ""
    return s
