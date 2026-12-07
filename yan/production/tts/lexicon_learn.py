"""Self-growing pronunciation lexicon.

When the speech-recognition check flags a line (the model said «Juagui» for «Huawei»), the suspect words
go to data/lexicon_review.jsonl. learn() then tries candidate respellings with the real voice model and
Whisper: each candidate is spoken inside two carrier sentences and kept only if Whisper writes the
ORIGINAL word back both times. The winner is written to assets/lexicon/<lang>.toml (atomic replace,
validated as TOML first), so every later video says it right.

    python -m yan lexicon-learn -c tech-es                    # pending words from the review file
    python -m yan lexicon-learn -c tech-es --words Huawei,SEAT
    python -m yan lexicon-learn -c tech-es --seed             # common brands found in the scripts
"""
from __future__ import annotations

import difflib
import json
import os
import re
import time
import tomllib
import unicodedata
from pathlib import Path

COMMON_ES = set("""el la los las un una unos unas de del al y o que en por para con sin se su sus es son lo le
les como pero mas más muy ya este esta estos estas ese esa eso hoy ahora qué que cómo cuándo dónde por qué si no
nos mi tu yo él ella ellos ellas sí también según tras entre sobre desde hasta cada todo toda todos todas otro
otra hay ha han fue era será sera puede pueden""".split())

CARRIERS = {"es": ["Hoy hablamos de {w}, y de lo que cambia.", "La novedad de {w} llega este mes."],
            "en": ["Today we talk about {w} and what changes.", "The news from {w} arrives this month."]}

SEED_BRANDS = ["Huawei", "Xiaomi", "Snapdragon", "Qualcomm", "Samsung", "Nvidia", "OpenAI", "ChatGPT", "Google",
               "Apple", "Microsoft", "Lenovo", "Foxconn", "Netflix", "PlayStation", "Nintendo", "Bitcoin", "Tesla",
               "SEAT", "CUPRA", "Wallapop", "DualSense", "Razr", "Pixel", "Gemini", "Jensen Huang"]


def _fold(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _tok(t: str) -> list[str]:
    return re.findall(r"[a-z0-9ñ]+", _fold(t))


def review_path() -> Path:
    from ...config import data_dir
    return data_dir() / "lexicon_review.jsonl"


def lexicon_path(lang: str) -> Path:
    from ...config import ROOT
    return ROOT / "assets" / "lexicon" / f"{lang}.toml"


# ------------------------------------------------------------------ suspects
def _name_like(w: str, first: bool) -> bool:
    if len(w) < 3 or _fold(w) in COMMON_ES:
        return False
    if any(c.isdigit() for c in w) and any(c.isalpha() for c in w):
        return True
    return w[:1].isupper() or w.isupper()


def suspects(display: str, heard: str) -> list[dict]:
    """Name-like words of the script that the recogniser heard as something else."""
    dw = re.findall(r"[^\W_][\w\-]*", display or "")
    hw = re.findall(r"[^\W_][\w\-]*", heard or "")
    a, b = [_fold(x) for x in dw], [_fold(x) for x in hw]
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if "".join(a[i1:i2]) and "".join(a[i1:i2]) == "".join(b[j1:j2]):      # "GTA 6" vs "GTA6"
            continue
        for k in range(i1, i2):
            w = dw[k]
            if _name_like(w, k == 0) and not w.isdigit():
                out.append({"word": w, "heard": " ".join(hw[j1:j2])})
    return out


def record(channel_slug: str, video_id: str, lines: list[dict], lang: str = "es") -> list[dict]:
    """Append the suspects of the flagged lines of one video to the review file."""
    found = []
    for ln in lines:
        if not ln.get("flagged"):
            continue
        for s in suspects(ln.get("text", ""), ln.get("heard") or ""):
            found.append({"word": s["word"], "heard": s["heard"], "line": ln.get("text"), "lang": lang,
                          "channel": channel_slug, "video": video_id, "status": "pending", "at": time.time()})
    if found:
        p = review_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            for r in found:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return found


def pending(lang: str = "es") -> list[str]:
    p = review_path()
    if not p.exists():
        return []
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    done = {r["word"] for r in rows if r.get("status") in ("learned", "failed", "ok")}
    out = []
    for r in rows:
        if r.get("lang", "es") == lang and r.get("status") == "pending" and r["word"] not in done and r["word"] not in out:
            out.append(r["word"])
    return out


def _mark(words: dict[str, str]):
    p = review_path()
    if not p.exists():
        return
    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    for r in rows:
        if r["word"] in words and r.get("status") == "pending":
            r["status"] = words[r["word"]]
    tmp = p.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, p)


# ------------------------------------------------------------------ candidates
_ACC = str.maketrans("aeiou", "áéíóú")


def _stress(s: str) -> list[str]:
    """The respelling with the accent on the last and on the second-to-last vowel group."""
    groups = [m for m in re.finditer(r"[aeiou]+", s)]
    out = []
    for g in groups[-2:]:
        v = g.group(0)
        k = 0 if len(v) == 1 else (len(v) - 1 if v[-1] in "aeo" else 0)
        acc = v[:k] + v[k].translate(_ACC) + v[k + 1:]
        out.append(s[:g.start()] + acc + s[g.end():])
    return out


RULES = [("hu", "ju"), ("hu", "u"), ("w", "gu"), ("w", "u"), ("ph", "f"), ("th", "z"), ("ck", "k"),
         ("x", "sh"), ("x", "ks"), ("y", "i"), ("ee", "i"), ("oo", "u"), ("ai", "ei"), ("ou", "au"), ("q", "k"),
         ("ea", "i"), ("v", "b"), ("j", "y"), ("ay", "ei"), ("igh", "ai")]


def candidates(word: str, lang: str = "es", current: str | None = None, limit: int = 10) -> list[str]:
    """Respellings to try: the current lexicon entry, the word as written, the letters (acronyms), then
    English-to-Spanish letter rules (one and two at a time), each with the stress marked on the last or
    second-to-last syllable."""
    out: list[str] = []

    def add(x):
        x = re.sub(r"\s+", " ", x).strip()
        if x and x not in out:
            out.append(x)
    if current:
        add(current)
    add(word)
    if lang != "es":
        return out[:limit]
    from .normalize import spell
    w = _fold(word)
    if word.isupper() and len(word) <= 5:
        add(spell(word, "es"))
    singles = [w.replace(a, b) for a, b in RULES if a in w]
    doubles = [x.replace(a, b) for x in singles for a, b in RULES if a in x and x.replace(a, b) not in singles]
    pool = []
    for x in _stress(w) + [y for x in singles for y in [x] + _stress(x)[::-1]] + \
            [y for x in doubles for y in _stress(x)[::-1]]:
        if x not in pool and x != w:
            pool.append(x)
    for x in pool:
        if len(out) >= limit:
            break
        add(x)
    return out[:limit]


# ------------------------------------------------------------------ verification with the real voice
def heard_ratio(word: str, heard: str) -> float:
    target = "".join(_tok(word))
    toks = _tok(heard)
    best = 0.0
    for n in range(1, len(word.split()) + 2):     # "GTA 6" may come back as "GTA6"; SEAT must not as "S E A T"
        for i in range(len(toks) - n + 1):
            best = max(best, difflib.SequenceMatcher(None, target, "".join(toks[i:i + n])).ratio())
    return round(best, 3)


def verify(words: dict[str, list[str]], voice_cfg: dict, outdir: Path, engine=None) -> dict:
    """words = {word: [candidate respellings]} -> {word: [{"spoken", "score", "heard": [...], "ok"}...]}.
    One worker call (one model load) for everything."""
    from . import ENGINES
    lang = voice_cfg.get("language", "es")
    carriers = CARRIERS.get(lang, CARRIERS["en"])
    texts, display, keys = [], [], []
    for w, cands in words.items():
        for c in cands:
            for k, tpl in enumerate(carriers):
                texts.append(tpl.format(w=c))
                display.append(tpl.format(w=w))
                keys.append((w, c, k))
    if not texts:
        return {}
    cfg = {**voice_cfg, "_lexicon": {}, "verify": {**(voice_cfg.get("verify") or {}), "enabled": True,
                                                    "max_attempts": 1, "threshold": 0.0}}
    if engine is None:
        name = next((n for n in voice_cfg.get("engines", []) if n in ("owner_voice", "qwen", "chatterbox")), "owner_voice")
        engine = ENGINES[name](cfg)
    chunks = engine.synth_batch(texts, outdir, display)
    res: dict[str, dict[str, dict]] = {}
    for (w, c, k), ch in zip(keys, chunks):
        h = (ch.meta or {}).get("heard") or ""
        r = res.setdefault(w, {}).setdefault(c, {"spoken": c, "heard": [], "ratios": []})
        r["heard"].append(h)
        r["ratios"].append(heard_ratio(w, h))
    out = {}
    for w, by in res.items():
        rows = []
        for c, r in by.items():
            r["score"] = round(sum(r["ratios"]) / len(r["ratios"]), 3)
            r["ok"] = min(r["ratios"]) >= 0.85
            rows.append(r)
        out[w] = rows
    return out


def pick(rows: list[dict]) -> dict | None:
    good = [r for r in rows if r["ok"]]
    return max(good, key=lambda r: r["score"]) if good else None      # max() keeps the first on ties


# ------------------------------------------------------------------ writing the lexicon
def _key_line(word: str, spoken: str, note: str) -> str:
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
    return f'"{esc(word)}" = "{esc(spoken)}"   # {note}'


def update_lexicon(word: str, spoken: str, lang: str = "es", path: Path | None = None, note: str = "auto") -> bool:
    """Set word = spoken in the lexicon file. Atomic, and only if the result is valid TOML."""
    p = path or lexicon_path(lang)
    text = p.read_text(encoding="utf-8") if p.exists() else "[words]\n"
    pat = re.compile(r'^\s*"' + re.escape(word) + r'"\s*=.*$', re.M)
    line = _key_line(word, spoken, note)
    if pat.search(text):
        old = pat.search(text).group(0)
        # Owner-confirmed pronunciations stay; auto-learn must not overwrite them
        # (02-12: it had replaced SUV «súf» with «ese-u-uve»).
        if re.search(r"#.*dueño", old, re.I):
            return False
        new = pat.sub(lambda m: line, text, count=1)
    else:
        new = text.rstrip("\n") + "\n" + line + "\n"
    tomllib.loads(new)
    if new == text:
        return False
    tmp = p.with_suffix(".toml.tmp")
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, p)
    return True


def learn(words: list[str], voice_cfg: dict, lang: str = "es", outdir: Path | None = None, engine=None,
          write: bool = True, max_candidates: int = 8) -> list[dict]:
    from ...config import data_dir
    from .normalize import load_lexicon
    from ...config import ROOT
    lex = load_lexicon(lang, ROOT, voice_cfg.get("lexicon"))
    outdir = outdir or data_dir() / "lexicon_learn" / time.strftime("%Y%m%d-%H%M%S")
    outdir.mkdir(parents=True, exist_ok=True)
    plan = {w: candidates(w, lang, lex.get(w), limit=max_candidates) for w in words}
    res = verify(plan, voice_cfg, outdir / "audio", engine=engine)
    report, marks = [], {}
    for w in words:
        rows = res.get(w, [])
        win = pick(rows)
        cur = lex.get(w)
        entry = {"word": w, "current": cur, "tried": rows, "winner": win["spoken"] if win else None}
        if win and write and win["spoken"] != cur and not (cur is None and win["spoken"] == w):
            entry["written"] = update_lexicon(w, win["spoken"], lang, note=f"auto {time.strftime('%Y-%m-%d')} "
                                              f"(Whisper {win['score']})")
        marks[w] = ("ok" if win["spoken"] == (cur or w) else "learned") if win else "failed"
        report.append(entry)
    (outdir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    _mark(marks)
    return report


def brands_in_scripts(min_count: int = 3, lang: str = "es") -> list[str]:
    """Capitalised names that appear often in the narration of past videos (seed candidates)."""
    from collections import Counter
    from ...config import data_dir
    cnt = Counter()
    for p in (data_dir() / "runs").glob("*/*/script.json"):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for line in s.get("narration", []):
            for w in re.findall(r"[^\W_][\w\-]*", line)[1:]:
                if _name_like(w, False) and not w.isupper():
                    cnt[w] += 1
    return [w for w, n in cnt.most_common() if n >= min_count]
