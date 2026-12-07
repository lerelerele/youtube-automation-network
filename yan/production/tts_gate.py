"""TTS gate (02-12-2026, owner: «Bloquear o rehacer los vídeos con líneas dudosas en el TTS»).

After synthesis, every line the Whisper/pronunciation check still flags is synthesised again (another seed,
`rescue_rounds` times, each round = the voice worker's own `max_attempts` takes). A line that is STILL
flagged holds the video: it is rendered and exported to listos/<canal>/Revisar voz/, marked in the database
(videos.hold) and in hold.json, and it is never uploaded (pipeline.publish refuses it) until reviewed.

Not every flag is a mispronunciation. Whisper writes a foreign name the way it hears it («Patryk» ->
«Patrick», «Lykawka» -> «Likauka», «Elroq» -> «Elrock»): the voice said it right. With
`ignore_name_spelling = true`, a «keyword mismatch» on a name of 4+ letters (no digits) whose heard form sounds
the same (phonetic similarity >= `name_similarity`) does not hold the video. Numbers, initials, units and
«similarity < threshold» flags always count.

settings.toml:
    [tts_gate]
    enabled = true
    rescue_rounds = 2
    block_upload = true
    ignore_name_spelling = true
    name_similarity = 0.6
"""
from __future__ import annotations

import difflib
import re
import unicodedata

DEFAULTS = {"enabled": True, "rescue_rounds": 2, "block_upload": True, "ignore_name_spelling": True,
            "name_similarity": 0.6}
HOLD_FOLDER = "Revisar voz"

_KW = re.compile(r"^keyword mismatch:\s*(.+?)\s*->\s*(.*)$", re.I)


def cfg(st: dict | None = None) -> dict:
    if st is None:
        from ..config import settings
        st = settings()
    return {**DEFAULTS, **(st.get("tts_gate") or {})}


def _fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def phonetic(t: str) -> str:
    """Rough Spanish-ear key: spelling differences that sound the same collapse."""
    t = re.sub(r"[^a-zñ]", "", _fold(t))
    for a, b in (("ph", "f"), ("ck", "k"), ("qu", "k"), ("q", "k"), ("c", "k"), ("w", "u"), ("y", "i"),
                 ("v", "b"), ("z", "s"), ("x", "s"), ("h", ""), ("j", "i"), ("gh", "g")):
        t = t.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", t)


def is_benign(line: dict, c: dict | None = None) -> bool:
    """A flag that is only Whisper spelling a name differently (see module doc)."""
    c = c or DEFAULTS
    if not c.get("ignore_name_spelling", True):
        return False
    m = _KW.match((line.get("flag_reason") or "").strip())
    if not m:
        return False
    want, heard = m.group(1), m.group(2)
    if any(ch.isdigit() for ch in want + heard) or len(re.sub(r"\W", "", want)) < 4:
        return False
    a, b = phonetic(want), phonetic(heard)
    if not a or not b:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= float(c.get("name_similarity", 0.6))


def severe(lines: list[dict], c: dict | None = None) -> list[int]:
    """Indexes of flagged lines that are real problems."""
    return [i for i, ln in enumerate(lines or []) if ln.get("flagged") and not is_benign(ln, c)]


def hold_for(tts: dict, c: dict | None = None) -> dict | None:
    """None, or why this video must not be uploaded before someone listens to it."""
    c = c or DEFAULTS
    if not c.get("enabled", True) or not c.get("block_upload", True):
        return None
    lines = tts.get("lines") or []
    bad = severe(lines, c)
    if not bad:
        return None
    return {"reason": "tts", "lines": bad,
            "detail": [{"line": i, "text": (lines[i].get("text") or "")[:160], "heard": (lines[i].get("heard") or "")[:160],
                        "why": lines[i].get("flag_reason") or f"score {lines[i].get('score')}"} for i in bad]}


def hold_text(hold: dict) -> str:
    return "voz dudosa en " + "; ".join(f"línea {d['line']}: {d['why']}" for d in hold.get("detail", []))[:480]
