"""Opportunity score 0-100.

Each factor is a value in [0,1] with a weight and an evidence label. A factor without data is
NOT silently scored high: it gets 0.5 and the label 'hypothesis', so the explanation shows
exactly how much of the score rests on guesses (`hypothesis_share`).
"""
from __future__ import annotations

import re
from datetime import date, datetime

from .base import Signal, jaccard, normalize

CJK = re.compile(r"[\u3000-\u9fff\uac00-\ud7af]")


def channel_keywords(channel_cfg: dict) -> list[str]:
    r = channel_cfg.get("research", {})
    kws = list(r.get("keywords", []))
    if not kws:  # fallback: words of the niche and the seed topics
        kws = normalize(channel_cfg.get("channel", {}).get("niche", "") + " " + " ".join(r.get("seed_topics", [])))
    return [k.lower() for k in kws if k]


# The shopping sections of the news sites. Their headlines often say no "oferta" at all («Un iPad por menos de 200 euros
# para leer...», applesfera.com/seleccion/, made as a tech-es video 30-11-2026): 117 topics came from /seleccion/ alone.
_SHOP_DIR = re.compile(r"/(?:seleccion|guias?-de-compra|ofertas?(?:-descuentos)?|chollos?|compras?|comprar|escaparate|"
                       r"black-friday|cyber-monday)/", re.I)
_SHOP_SLUG = re.compile(r"/(?:oferta|chollo)s?-[^/]*$|/[^/]*(?:black-friday|cyber-monday)[^/]*$", re.I)


def shopping_url(url: str) -> bool:
    from urllib.parse import urlparse
    path = urlparse(url).path or "/"
    return bool(_SHOP_DIR.search(path) or _SHOP_SLUG.search(path.rstrip("/")))


def niche_fit(topic: str, signals: list, channel_cfg: dict) -> dict:
    """Does the topic belong to this channel? A keyword in the topic itself is enough. Otherwise (bare
    Google Trends searches such as a person's name) the related headlines must back it: at least two of
    them, and at least half, must carry a keyword. Article sentences are not used: they mention everything.
    research.exclude_keywords is checked on the topic and all those headlines. Latin keywords match whole
    words (so 'ia' does not match 'italia'), multi-word keywords match as phrases, CJK as substrings."""
    titles = []
    for s in signals:
        d = s if isinstance(s, dict) else s.to_dict()
        ex = d.get("extra") or {}
        titles += [t for t in [d.get("title", "")] + [n.get("title", "") for n in ex.get("news", []) or []]
                   if t and normalize(t) != normalize(topic)]
    titles = list(dict.fromkeys(titles))
    urls = list(dict.fromkeys(u for s in signals for u in [(s if isinstance(s, dict) else s.to_dict()).get("url") or ""]
                              if u.startswith("http")))

    def found(keywords, text):
        toks = normalize(text)
        tokset, joined = set(toks), " " + " ".join(toks) + " "
        hits = []
        for k in keywords:
            if CJK.search(k):
                if k in text:
                    hits.append(k)
            else:
                nk = normalize(k)
                if not nk:
                    continue
                if (len(nk) == 1 and nk[0] in tokset) or (len(nk) > 1 and " " + " ".join(nk) + " " in joined):
                    hits.append(k)
        return sorted(set(hits))

    kws = channel_keywords(channel_cfg)
    hits = found(kws, topic)
    # evergreen articles were searched with the channel's own [research.evergreen] queries AND the local model said the
    # article is one subject of the niche (niche_ok, 30-11-2026). The query alone let «Marc Almond» into motor-es.
    ev_q = [(s if isinstance(s, dict) else s.to_dict()).get("extra", {}).get("query") for s in signals
            if (s if isinstance(s, dict) else s.to_dict()).get("collector") == "evergreen"
            and ((s if isinstance(s, dict) else s.to_dict()).get("extra") or {}).get("niche_ok")]
    allowed_q = {q.lower() for q in (channel_cfg.get("research", {}).get("evergreen", {}) or {}).get("queries", [])
                 or channel_cfg.get("research", {}).get("seed_topics", [])}
    if not hits and any(q and q.lower() in allowed_q for q in ev_q):
        hits = [f"evergreen:{q}" for q in ev_q if q][:3]
    if not hits:
        per_title = [found(kws, t) for t in titles]
        backing = [h for h in per_title if h]
        if len(backing) >= 2 and len(backing) * 2 >= len(per_title):
            hits = sorted({k for h in backing for k in h})
    # research.exclude_keywords: topics of a sibling channel (games in tech-es) or shopping deals are off-niche
    exc_kws = [k.lower() for k in channel_cfg.get("research", {}).get("exclude_keywords", []) if k]
    excluded = sorted({k for t in [topic] + titles for k in found(exc_kws, t)})   # per headline: no cross-title phrases
    deals = [u for u in urls if shopping_url(u)]
    if deals and len(deals) * 2 > len(urls):          # most of its pages are a shop window, whatever the headline says
        excluded.append("sección de compras: " + deals[0][:90])
    return {"ok": bool(hits) and not excluded, "matched": hits[:10], "excluded": excluded[:10]}


WEIGHTS = {
    "recency": 12, "growth": 12, "outlier": 14, "saturation": 8, "search": 10,
    "retention": 10, "production_ease": 10, "monetization": 8, "copyright_safety": 8, "sources": 8,
}
assert sum(WEIGHTS.values()) == 100

COPYRIGHT_RISK = re.compile(
    r"\b(trailer|tráiler|película|movie|film|serie|episode|episodio|song|canción|lyrics|letra|album|"
    r"álbum|concierto|concert|goal|gol|highlights|resumen del partido|clip|anime|manga|netflix|disney|"
    r"marvel|nfl|nba|uefa|liga|f1 onboard)\b", re.I)
HARD_TO_PRODUCE = re.compile(r"\b(live|en directo|crash|accidente|footage|vídeo filtrado|leaked video|"
                             r"cámara|bodycam|celebridad|celebrity)\b", re.I)


def _days_old(iso: str) -> float | None:
    try:
        return (date.today() - datetime.fromisoformat(iso[:10]).date()).days
    except (ValueError, TypeError):
        return None


def score(topic: str, signals: list[Signal], channel_cfg: dict, past_topics: list[str]) -> dict:
    f = {}

    ages = [a for a in (_days_old(s.published_at) for s in signals) if a is not None]
    if not ages and any(s.collector == "evergreen" for s in signals):
        f["recency"] = (0.6, "estimate", "tema atemporal: no caduca")
    elif ages:
        f["recency"] = (max(0.0, 1 - min(ages) / 30), "verified", f"newest evidence {min(ages)} days old")
    else:
        f["recency"] = (0.5, "hypothesis", "no dated evidence")

    if len(ages) >= 3:
        last7 = sum(1 for a in ages if a <= 7)
        f["growth"] = (min(1.0, last7 / max(1, len(ages)) * 1.5), "estimate",
                       f"{last7}/{len(ages)} dated signals in the last 7 days")
    else:
        traffic = [s.metrics.get("approx_traffic") for s in signals if s.metrics.get("approx_traffic")]
        if traffic:
            f["growth"] = (min(1.0, max(traffic) / 200000), "estimate", f"Google Trends ~{max(traffic)}+ searches")
        else:
            f["growth"] = (0.5, "hypothesis", "too few dated signals to measure velocity")

    small = [s for s in signals if s.collector == "outliers" and s.metrics.get("multiple")]
    mults = [s.metrics.get("multiple") for s in signals if s.metrics.get("multiple") and s.collector != "outliers"]
    if small:
        b = max(small, key=lambda s: s.metrics["multiple"])
        f["outlier"] = (min(1.0, 0.5 + b.metrics["multiple"] / 20), "estimate",
                        f"canal pequeño ({b.metrics.get('subs')} subs) con {b.metrics.get('views')} vistas "
                        f"({b.metrics['multiple']}x) en un vídeo del mismo tema")
    elif mults:
        f["outlier"] = (min(1.0, max(mults) / 10), "estimate", f"best competitor Short at {max(mults)}x its channel median")
    elif any(s.collector in ("news", "hackernews") for s in signals):
        nd = {s.source_domain for s in signals if s.collector in ("news", "hackernews") and s.source_domain}
        pts = max((s.metrics.get("points") or 0 for s in signals), default=0)
        val = max(min(1.0, len(nd) / 4), min(1.0, pts / 600)) if (len(nd) > 1 or pts) else 0.3
        f["outlier"] = (val, "estimate", f"story covered by {len(nd)} outlet(s)" + (f", {pts} Hacker News points" if pts else ""))
    else:
        f["outlier"] = (0.5, "hypothesis", "no competitor outlier data")

    comp = [s for s in signals if s.collector in ("competitors", "youtube_api", "scrapecreators")]
    if comp:
        f["saturation"] = (max(0.0, 1 - len(comp) / 40), "estimate", f"{len(comp)} competing videos seen")
    else:
        f["saturation"] = (0.5, "hypothesis", "competition not measured")

    if any(s.collector in ("google_trends", "youtube_api") for s in signals):
        f["search"] = (0.8, "verified", "appears in search-side data (Trends / YouTube search)")
    else:
        f["search"] = (0.5, "hypothesis", "no search-side data")

    text = topic + " " + " ".join(s.title for s in signals[:10])
    concrete = len(re.findall(r"\d", text)) > 0
    question = bool(re.search(r"\?|¿|por qué|why|how|cómo", text, re.I))
    f["retention"] = (0.4 + 0.3 * concrete + 0.3 * question, "hypothesis",
                      f"heuristic: concrete figures={concrete}, open question={question}")

    hard = bool(HARD_TO_PRODUCE.search(text))
    f["production_ease"] = (0.3 if hard else 0.9, "hypothesis",
                            "needs real footage" if hard else "explainable with generated graphics + narration")

    tier = channel_cfg.get("strategy", {}).get("monetization_tier", "medium")
    f["monetization"] = ({"low": 0.3, "medium": 0.6, "high": 0.9}.get(tier, 0.5), "estimate",
                         f"niche tier '{tier}' set in channel.toml (no revenue data yet)")

    risky = COPYRIGHT_RISK.search(text)
    f["copyright_safety"] = (0.2 if risky else 0.95, "hypothesis",
                             f"risk keyword '{risky.group(0)}'" if risky else "no third-party media needed")

    doms = {s.source_domain for s in signals if s.url and s.source_domain}
    f["sources"] = (min(1.0, len(doms) / 4), "verified", f"{len(doms)} distinct source domains with URLs")

    total = sum(WEIGHTS[k] * v[0] for k, v in f.items())

    fit = niche_fit(topic, signals, channel_cfg)

    dup = max((jaccard(topic, p) for p in past_topics), default=0.0)
    penalty = 0
    if dup >= 0.6:
        penalty = 100  # repetition: reject
    elif dup >= 0.35:
        penalty = 25
    hyp = sum(WEIGHTS[k] for k, v in f.items() if v[1] == "hypothesis")
    return {
        "topic": topic,
        "score": round(max(0.0, total - penalty), 1) if fit["ok"] else 0.0,
        "niche_fit": fit,
        "raw_score": round(total, 1),
        "repeat_similarity": round(dup, 2),
        "repeat_penalty": penalty,
        "hypothesis_share": hyp / 100,
        "factors": {k: {"value": round(v[0], 2), "weight": WEIGHTS[k], "points": round(WEIGHTS[k] * v[0], 1),
                        "evidence": v[1], "why": v[2]} for k, v in f.items()},
    }


def explain(result: dict) -> str:
    lines = [f"{result['topic']}: {result['score']}/100 "
             f"(raw {result['raw_score']}, {int(result['hypothesis_share']*100)}% of weight is hypothesis)"]
    for k, v in sorted(result["factors"].items(), key=lambda kv: -kv[1]["points"]):
        lines.append(f"  {k:<17}{v['points']:>5}/{v['weight']:<3} [{v['evidence']}] {v['why']}")
    nf = result.get("niche_fit", {})
    if nf.get("excluded"):
        lines.insert(1, f"  OFF-NICHE: excluded keyword ({', '.join(nf['excluded'])}) -> score 0 (research.exclude_keywords)")
    elif not nf.get("ok", True):
        lines.insert(1, "  OFF-NICHE: no channel keyword in topic/evidence -> score 0 (add keywords in channel.toml if wrong)")
    elif nf.get("matched"):
        lines.insert(1, f"  niche keywords: {', '.join(nf['matched'])}")
    ln = result.get("learned")
    if ln:
        if ln.get("reject"):
            lines.insert(1, f"  DESCARTADO por lo aprendido: {ln['why']}")
        else:
            lines.append(f"  aprendido {ln['points']:+} [{ln['evidence']}] {ln['why']}")
    if result["repeat_penalty"]:
        lines.append(f"  repeat penalty -{result['repeat_penalty']} (similarity {result['repeat_similarity']})")
    return "\n".join(lines)
