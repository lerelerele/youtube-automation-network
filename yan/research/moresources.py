"""The same story in more sites, before deciding the format (a long video needs 3 independent sources).

23-11-2026: 1519 of 1539 topics came from ONE site, so almost none could be long. Only sources that allow it:

  1. feed pool   the RSS/Atom feeds publishers offer (every channel's feeds + settings [more_sources] feeds +
                 the list below), kept for `keep_days`, plus the stories already in the database;
  2. primary     links inside the article to other sites (press release, paper, agency), read once each.

Google News and Bing News are not used: their terms forbid it. robots.txt is honoured for every page.
The model only answers "is it the same subject?"; facts come from the pages. Nothing here can stop a video.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import re
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path

from . import news
from .base import domain, normalize

log = logging.getLogger(__name__)

# alive and allowed by robots.txt on 23-11-2026
FEEDS = """
https://www.xataka.com/feedburner.xml https://www.genbeta.com/feedburner.xml https://www.applesfera.com/feedburner.xml
https://www.xatakamovil.com/feedburner.xml https://www.espinof.com/feedburner.xml https://hipertextual.com/feed
https://computerhoy.20minutos.es/rss https://www.adslzone.net/feed/ https://www.redeszone.net/feed/
https://elchapuzasinformatico.com/feed/ https://www.elespanol.com/rss/omicrono/ https://www.microsiervos.com/index.xml
https://rss.elconfidencial.com/tecnologia/ https://www.hobbyconsolas.com/rss https://es.ign.com/feed.xml
https://www.nintenderos.com/feed/ https://www.gamereactor.es/rss/rss.php?texttype=4 https://www.alfabetajuega.com/feed
https://es.motor1.com/rss/news/all/ https://www.caranddriver.com/es/rss/all.xml/ https://www.periodismodelmotor.com/feed/
https://www.highmotor.com/feed https://www.autocar.co.uk/rss https://feeds.bbci.co.uk/mundo/rss.xml
https://rss.dw.com/xml/rss-sp-all https://www.eldiario.es/rss/ https://www.europapress.es/rss/rss.aspx
https://www.infobae.com/arc/outboundfeeds/rss/ https://www.ecoticias.com/feed https://www.ambientum.com/feed
https://es.mongabay.com/feed/ https://theconversation.com/es/articles.atom
https://e00-elmundo.uecdn.es/elmundo/rss/ciencia.xml https://www.nasa.gov/feed/ https://phys.org/rss-feed/
https://www.sciencedaily.com/rss/all.xml https://www.livescience.com/feeds/all https://www.space.com/feeds/all
https://arstechnica.com/feed/ https://www.theverge.com/rss/index.xml https://techcrunch.com/feed/
https://www.engadget.com/rss.xml https://www.gematsu.com/feed https://www.videogameschronicle.com/feed/
https://archaeologymag.com/feed/ https://blog.google/rss/ https://blog.playstation.com/feed/ https://news.xbox.com/en-us/feed/
""".split()

DEFAULTS = {"enabled": True, "feeds": [], "refresh_minutes": 60, "keep_days": 14, "window_days": 10,
            "max_new": 6, "max_primary": 3}
LINK_SKIP = news.SKIP_DOMAINS + ("amazon.", "amzn.", "aliexpress", "google.", "apple.com", "whatsapp", "t.me", "linkedin",
                                 "pinterest", "bsky.app", "threads.", "twitch.tv", "spotify", "bit.ly", "awin", "tradedoubler",
                                 "pccomponentes", "mediamarkt", "elcorteingles", "wikipedia.org", "steampowered")


def cfg() -> dict:
    from ..config import settings
    return {**DEFAULTS, **(settings().get("more_sources") or {})}


def site(url: str) -> str:
    from ..content.budget import _domain
    return _domain(url)


# ------------------------------------------------------------------ the pool
def _pool_path() -> Path:
    from ..config import data_dir
    return data_dir() / "cache" / "feedpool.json"


def all_feeds(c: dict) -> list[str]:
    from ..config import list_channels, load_channel
    out = list(FEEDS) + list(c.get("feeds") or [])
    for slug in list_channels():
        try:
            ch = load_channel(slug)
            if ch.language == "es":
                out += (ch.get("research", "news", {}) or {}).get("feeds") or []
        except Exception:
            continue
    return list(dict.fromkeys(out))


def _db_items(since: str) -> list[dict]:
    from .. import db
    out = []
    with db.connect() as con:
        rows = con.execute("SELECT sources FROM opportunities").fetchall()
    for (src,) in rows:
        try:
            sigs = json.loads(src)
        except (TypeError, ValueError):
            continue
        for s in sigs:
            if s.get("collector") == "news" and s.get("url") and (s.get("published_at") or "") >= since:
                lead = " ".join(str(x) for x in ((s.get("extra") or {}).get("claims") or [])[:2])
                out.append({"title": s.get("title") or "", "url": s["url"], "published": s["published_at"], "lead": lead[:400]})
    return out


def load_pool(c: dict | None = None, path: Path | None = None, get=None, with_db: bool = True) -> list[dict]:
    """Everything the feeds published in the last `keep_days` (feeds only show hours: the pool remembers)."""
    c = c or cfg()
    path = path or _pool_path()
    since = (date.today() - timedelta(days=int(c["keep_days"]))).isoformat()
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {"at": 0, "items": []}
    items = {i["url"]: i for i in saved["items"] if (i.get("published") or "9") >= since}
    if time.time() - float(saved.get("at") or 0) >= 60 * float(c["refresh_minutes"]):
        get = get or (lambda u: news._get(u, timeout=15))

        def one(feed):
            try:
                return news.parse_feed(get(feed))
            except Exception as e:      # a dead feed is not a problem
                log.debug("feed %s: %s", feed, e)
                return []
        with ThreadPoolExecutor(8) as ex:
            for got in ex.map(one, all_feeds(c)):
                for i in got:
                    pub = i["published"] or date.today().isoformat()
                    if pub >= since:
                        items[i["url"]] = {"title": i["title"], "url": i["url"], "published": pub, "lead": (i["text"] or "")[:400]}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"at": time.time(), "items": list(items.values())}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    if with_db:
        try:
            for i in _db_items(since):
                items.setdefault(i["url"], i)
        except Exception as e:
            log.debug("db items: %s", e)
    return list(items.values())


# ------------------------------------------------------------------ candidates
def _days(a: str, b: str) -> int:
    try:
        return abs((date.fromisoformat(a[:10]) - date.fromisoformat(b[:10])).days)
    except ValueError:
        return 0


def candidates(topic: str, signals: list[dict], pool: list[dict], window_days: int = 10, limit: int = 14) -> list[dict]:
    """Stories of OTHER sites that share rare words with this one, best first."""
    have = {site(s.get("url") or "") for s in signals}
    urls = {s.get("url") for s in signals}
    when = next((s["published_at"] for s in signals if s.get("published_at")), date.today().isoformat())
    words = [set(normalize(f"{i['title']} {i['lead']}")) for i in pool]
    df = Counter(w for ws in words for w in ws)
    n = max(len(pool), 1)
    idf = lambda w: math.log((n + 1) / (df[w] + 1))  # noqa: E731
    own = {w: 1.0 for s in [{"title": topic}, *signals[:3]] for w in normalize(s.get("title") or "")}
    for s in signals[:2]:
        for c in ((s.get("extra") or {}).get("claims") or [])[:2]:
            for w in normalize(c if isinstance(c, str) else c.get("text", "")):
                own.setdefault(w, 0.4)
    # a word seen in no other story cannot match anything; numbers alone prove little
    weight = {w: k * idf(w) * (0.5 if w.isdigit() else 1) for w, k in own.items() if len(w) > 2 and df[w]}
    total = sum(sorted(weight.values(), reverse=True)[:10]) or 1
    rare = math.log((n + 1) / (max(3, 0.004 * n) + 1))
    scored = []
    for i, ws in zip(pool, words):
        if i["url"] in urls or site(i["url"]) in have or _days(i["published"], when) > window_days:
            continue
        shared = [w for w in weight if w in ws]
        strong = [w for w in shared if idf(w) >= rare and not w.isdigit()]
        if len(shared) < 2 or not strong:
            continue
        scored.append((sum(weight[w] for w in shared) / total, i))
    scored.sort(key=lambda x: -x[0])
    out, per = [], Counter()
    for sc, i in scored:
        if sc < 0.15 or len(out) >= limit:
            break
        if per[site(i["url"])] >= 2:
            continue
        per[site(i["url"])] += 1
        out.append({**i, "score": round(sc, 3)})
    return out


JUDGE = """SAME_EVENT
A video will tell STORY. Decide whether PAGE reports the same thing, so that figures of PAGE can be told as part of STORY.

STORY: {title}
{lead}

PAGE: {ptitle}
{pfacts}

First write in one short sentence what each one reports: which study, discovery, mission, product, event or decision, by whom.
Then answer:
"same" = PAGE reports that very study, discovery, mission, product, event or decision (also its antecedents or its reactions);
"other" = PAGE reports ANOTHER study, discovery, product, case or event, even if it is in the same field, about the same place,
planet, company, animal, instrument or disease, or it is even cited by both.
Two different scientific studies are always "other". A shopping deal is always "other". If STORY is a list, comparison or guide,
only a page about that very list is "same".

Return JSON only: {{"story": "...", "page": "...", "answer": "same" or "other"}}"""


def _claims(s: dict, n: int) -> list[str]:
    return [c if isinstance(c, str) else c.get("text", "") for c in ((s.get("extra") or {}).get("claims") or [])][:n]


def same_event(topic: str, signals: list[dict], title: str, facts: list[str], llm) -> bool:
    """Does this ONE page report the same event? Asked page by page and after saying what each one reports: in a single
    question about 14 headlines the model took another study about Neptune for the same story, and a long video mixed the
    figures of both (24-11-2026). Measured: 60 of 60 real pairs right. An answer that fails is a no."""
    lead = "\n".join("- " + x[:260] for s in signals[:2] for x in _claims(s, 7))[:2600]
    try:
        from ..content.llm import extract_json
        raw = extract_json(llm.complete(JUDGE.format(title=topic, lead=lead, ptitle=title, pfacts="\n".join(
            "- " + x[:260] for x in facts[:14])[:3200]), "You compare news stories. Output JSON only."))
        ok = str(raw.get("answer") or "").strip().lower() == "same"
        if not ok:
            log.info("más fuentes: otra noticia: %s | %s", title[:90], str(raw.get("page") or "")[:120])
        return ok
    except Exception as e:
        log.warning("same-event check failed: %s", str(e)[:160])
        return False


def confirm(topic: str, signals: list[dict], cands: list[dict], llm, limit: int = 9) -> list[dict]:
    """The candidates that report the same event, judged one by one. Without a model: only the very close ones."""
    if llm is None:
        return [c for c in cands if c["score"] >= 0.5]
    return [c for c in cands[:limit] if same_event(topic, signals, c["title"], [c["lead"]], llm)]


FILTER = """FACTS_ABOUT_STORY
STORY: {title}
{lead}

Below are sentences from another page. Give the numbers of those that are ABOUT THE SUBJECT OF THE STORY (the same product,
discovery, mission, event, person or decision: what it is, what happened, its figures, its history, what comes next).
Leave out the results, figures, methods or simulations of ANOTHER study, and sentences about other products, other versions, other missions or places, how a page or test works in general,
instructions, author notes and anything that would be off topic in a video about STORY. The sentences may be in English.
{items}

Return JSON only: {{"about": [numbers]}} (an empty list if none)."""


def about_story(topic: str, signals: list[dict], facts: list[str], llm) -> list[str]:
    """Only the facts about this story. A page where most facts are about something else is not a source: []."""
    if llm is None or not facts:
        return facts
    lead = " ".join(str(c) for s in signals[:1] for c in ((s.get("extra") or {}).get("claims") or [])[:4])[:900]
    items = "\n".join(f"{k + 1}. {f[:300]}" for k, f in enumerate(facts))
    try:
        from ..content.llm import extract_json
        raw = extract_json(llm.complete(FILTER.format(title=topic, lead=lead, items=items),
                                        "You filter facts. Output JSON only."))
        nums = {int(x) for x in raw.get("about") or [] if str(x).strip().isdigit()}
    except Exception as e:
        log.warning("fact filter failed: %s", str(e)[:160])
        return []                # unchecked facts of another site are not worth the risk
    keep = [f for k, f in enumerate(facts) if k + 1 in nums]
    return keep if len(keep) >= max(2, 0.4 * len(facts)) else []


# "Después dejó correr ESAS órbitas en el ordenador": out of its page nobody knows whose they are, and the writer gave them
# to the study of the video
_LOOSE = re.compile(r"^(?:después|luego|entonces|a continuación|y|pero|sin embargo|además|también|por eso|así)\b.*\b(?:es[ao]s?|ese|aquel(?:l[ao]s?)?|dich[ao]s?)\s+\w"
                    r"|^(?:es[ao]s?|ese|aquel(?:l[ao]s?)?|dich[ao]s?|el otro|la otra|ambos|ambas|ellos|ellas|él|ella)\s+\w", re.I)


def loose(fact: str) -> bool:
    from ..content.repair import leans_on_previous
    return bool(_LOOSE.match(fact)) or leans_on_previous(fact)


# ------------------------------------------------------------------ primary sources linked by the article
class _Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.p, self.skip, self.out = 0, 0, []

    def handle_starttag(self, tag, attrs):
        if tag in ("aside", "nav", "footer", "header"):
            self.skip += 1
        if tag == "p":
            self.p = 1
        if tag == "a" and self.p and not self.skip:
            d = dict(attrs)
            href, rel = d.get("href") or "", d.get("rel") or ""
            if href.startswith("http") and "sponsored" not in rel:
                self.out.append(href)

    def handle_endtag(self, tag):
        if tag in ("aside", "nav", "footer", "header") and self.skip:
            self.skip -= 1
        if tag == "p":
            self.p = 0


def outbound_links(html: str, own: str) -> list[str]:
    p = _Links()
    try:
        p.feed(html)
    except Exception:
        pass
    out, seen = [], set()
    for u in p.out:
        u = u.split("#")[0]
        d = domain(u)
        path = urllib.parse.urlsplit(u).path.strip("/")
        if not path or site(u) == site(own) or any(x in d for x in LINK_SKIP) or site(u) in seen or \
                re.search(r"\.(?:jpe?g|png|webp|gif|mp4|zip)$", path, re.I):
            continue
        seen.add(site(u))
        out.append(u)
    return out


def _same_words(text: str, topic: str, signals: list[dict]) -> bool:
    """Does a page talk about this story? Two distinctive names/figures of it must be there."""
    key = set(normalize(topic))
    for s in signals[:1]:
        for c in ((s.get("extra") or {}).get("claims") or [])[:4]:
            c = c if isinstance(c, str) else c.get("text", "")
            key |= {normalize(w)[0] for w in re.findall(r"(?<=\s)[A-ZÁÉÍÓÚÑ][\wáéíóúñ-]{3,}", c) if normalize(w)}
    names = {normalize(w)[0] for w in re.findall(r"[A-ZÁÉÍÓÚÑ][\wáéíóúñ-]{3,}", topic + " " + " ".join(
        str(c) for s in signals[:1] for c in ((s.get("extra") or {}).get("claims") or [])[:4])) if normalize(w)}
    words = set(normalize(text))
    return len(names & key & words) >= 2


def _page(url: str, get_html=None) -> str:
    raw = (get_html or (lambda u: news._get(u, limit=2_500_000)))(url)
    return news.decode_page(raw) if isinstance(raw, bytes) else raw


# ------------------------------------------------------------------ one fact, once
MERGE = """MERGE_FACTS
STORY: {title}
Today is {today}. The numbered FACTS below come from several newspapers, so many say the same thing in other words.

1. "same": groups of numbers whose information is the same or where one is contained in another (same event, same figure, same
   person's role...), even if worded differently or in another language. A fact that adds its own figure, date or name that the
   others lack is NOT the same.
2. "old": numbers of facts that announce as future something dated before today, or that another fact says has already
   happened, or that another, newer fact corrects.
3. "noise": numbers that say nothing concrete about the story (opinions, suspense, rhetorical lines, broken sentences).

FACTS:
{items}

Return JSON only: {{"same": [[1, 8, 20], [3, 4]], "old": [5], "noise": [7]}}"""


def _adds(fact: str, kept: str) -> bool:
    """Does `fact` carry a figure, or several names or words, that `kept` lacks? Then it is not a repetition, whatever the model says."""
    from ..content.script import _fold
    figs = lambda t: {x.rstrip(".,").replace(".", "").replace(",", "") for x in re.findall(r"\d[\d.,]*", t)}  # noqa: E731
    if figs(fact) - figs(kept):
        return True
    names = {_fold(w) for w in re.findall(r"(?<=\s)[A-ZÁÉÍÓÚÑ][\wáéíóúñ-]{2,}", fact)}
    low = _fold(kept)
    if len([n for n in names if n not in low]) >= 2:
        return True
    words = {w[:6] for w in normalize(fact) if len(w) > 3}
    other = {w[:6] for w in normalize(kept) if len(w) > 3}
    return len(words & other) < 0.3 * len(words)


def merge_facts(topic: str, signals: list[dict], llm, limit: int = 75) -> tuple[list[dict], str]:
    """Drop from the claims what another site already says, what is out of date and what says nothing, so the length is
    planned on what there really is and no chapter tells it twice. Lists ("Mejor RPG: A; B; C.") are never touched."""
    from ..content.budget import _unique_facts
    facts = [f for f in _unique_facts(signals) if not news.is_list_fact(f)][:limit]
    if llm is None or len(facts) < 8:
        return signals, ""
    items = "\n".join(f"{k + 1}. {f[:260]}" for k, f in enumerate(facts))
    try:
        from ..content.llm import extract_json
        raw = extract_json(llm.complete(MERGE.format(title=topic, today=date.today().isoformat(), items=items),
                                        "You merge facts. Output JSON only."))
        num = lambda xs: [int(x) for x in xs if str(x).strip().isdigit() and 1 <= int(x) <= len(facts)]  # noqa: E731
        drop: dict[int, str] = {}
        for g in raw.get("same") or []:
            g = sorted(set(num(g))) if isinstance(g, list) else []
            # richest first; each of the others goes unless it adds something to what the group already keeps
            g.sort(key=lambda n: (-sum(c.isdigit() for c in facts[n - 1]), -len(facts[n - 1])))
            told = facts[g[0] - 1] if g else ""
            for n in g[1:]:
                if _adds(facts[n - 1], told):
                    told += " " + facts[n - 1]
                else:
                    drop[n] = "repetido"
        for key, why in (("old", "caducado"), ("noise", "sin contenido")):
            # a sentence with a figure is not noise
            drop.update({n: why for n in num(raw.get(key) or []) if key == "old" or not any(c.isdigit() for c in facts[n - 1])})
    except Exception as e:
        log.warning("merge facts failed: %s", str(e)[:160])
        return signals, ""
    if len(drop) > 0.8 * len(facts):
        return signals, ""           # nonsense answer
    gone = {facts[n - 1] for n in drop}
    out, kept = [], set(facts) - gone
    unique = set(_unique_facts(signals))
    for s in signals:
        ex = dict(s.get("extra") or {})
        if ex.get("claims"):
            # what is not in `unique` was already a duplicate of something; keep it out too, its twin may be the dropped one
            ex["claims"] = [c for c in ex["claims"] if (c if isinstance(c, str) else c.get("text", "")) in unique - gone]
            ex["harvested"] = True
        out.append({**s, "extra": ex})
    why = Counter(drop.values())
    return out, f"{len(facts)} datos -> {len(kept)} (" + ", ".join(f"{n} {w}" for w, n in why.items()) + ")"


# ------------------------------------------------------------------ everything together
def expand(topic: str, signals: list[dict], llm=None, *, c: dict | None = None, pool: list[dict] | None = None,
           get_html=None, allowed=None) -> tuple[list[dict], list[str]]:
    """-> (signals + the same story in other sites, log lines). Never raises; the original signals always come first."""
    c = c or cfg()
    out, notes = [dict(s) for s in signals], []
    if not c.get("enabled") or not signals:
        return out, notes
    allowed = allowed or news.allowed

    def read(url):
        try:
            return _page(url, get_html) if allowed(url) else ""
        except Exception as e:
            log.debug("read %s: %s", url, e)
            return ""

    def add(url, title, published, text, kind):
        found = news.facts_from_text(text, max_facts=40)
        if llm is not None and found and not same_event(topic, signals, title, found, llm):
            notes.append(f"{site(url)}: descartada, cuenta otra noticia ({kind})")
            return False
        facts = [f for f in about_story(topic, signals, found, llm) if not loose(f)]
        if found and len(facts) < 2:
            notes.append(f"{site(url)}: descartada, {len(found)} datos que no son de esta noticia ({kind})")
            return False
        if len(facts) < 2:
            notes.append(f"{site(url)}: sin datos útiles ({kind})")
            return False
        out.append({"collector": "news", "topic": topic, "title": title, "url": url, "published_at": published,
                    "metrics": {}, "evidence": "verified", "source_domain": domain(url),
                    "extra": {"claims": facts, "via": kind, "harvested": True}})
        notes.append(f"{site(url)}: {len(facts)} datos ({kind})")
        return True
    try:
        pool = load_pool(c) if pool is None else pool
        cands = candidates(topic, signals, pool, int(c["window_days"]))
        good = confirm(topic, signals, cands, llm)
        log.info("más fuentes: %s noticias guardadas, %s candidatas, %s del mismo asunto", len(pool), len(cands), len(good))
        sites = {site(s.get("url") or "") for s in out}
        added = 0
        for i in good:
            if added >= int(c["max_new"]) or site(i["url"]) in sites:
                continue
            html = read(i["url"])
            text = news.html_to_text(html, min_block=60) if html else ""
            if not text or not _same_words(f"{i['title']} {text}", topic, signals):
                continue
            if add(i["url"], i["title"], i["published"], text, "mismo asunto"):
                sites.add(site(i["url"]))
                added += 1
        primary = 0
        for s in [x for x in out if (x.get("url") or "").startswith("http")][:4]:
            if primary >= int(c["max_primary"]):
                break
            html = read(s["url"])
            for u in outbound_links(html, s["url"])[:5] if html else []:
                if primary >= int(c["max_primary"]) or site(u) in sites:
                    continue
                text = news.html_to_text(read(u) or "", min_block=60)
                if len(text.split()) >= 120 and _same_words(text, topic, signals):
                    if add(u, topic, s.get("published_at") or "", text, "fuente enlazada"):
                        sites.add(site(u))
                        primary += 1
    except Exception as e:
        log.warning("más fuentes: %s", str(e)[:200])
    return out, notes


def for_long(slug: str, opp: dict, signals: list[dict], llm_cfg: dict | None = None, saved: Path | None = None) -> list[dict]:
    """The evidence for a possible long video. `saved`: opportunity.json of a run already started (resume = same evidence)."""
    if saved and Path(saved).exists():
        try:
            old = json.loads(Path(saved).read_text(encoding="utf-8")).get("sources")
            if old:
                return old
        except (OSError, ValueError):
            pass
    if not cfg().get("enabled"):
        return signals
    from ..config import settings
    from ..content import budget
    from ..content.llm import LLM, long_writer
    try:        # the story has to be read first: many topics are stored with a headline and nothing else
        signals = budget.harvest(copy.deepcopy(signals), fetch=lambda u: news.fetch_article(u) if news.allowed(u) else "")
    except Exception as e:
        log.warning("más fuentes, lectura: %s", str(e)[:160])
    lc = dict(llm_cfg or settings().get("llm") or {})
    llm = None
    if lc.get("provider", "ollama") == "ollama":
        llm = LLM({**lc, "keep_alive": "2m", "temperature": 0.1})
    try:
        topic = (opp.get("topic") or "").replace("· teaser", "").strip()
        out, notes = expand(topic, signals, llm)
        if llm is not None:
            llm.unload()
        # merging needs the better model; only when the topic could be long at all
        if llm is not None and budget.long_gate(out)["ok"]:
            writer = long_writer(LLM({**lc, "temperature": 0.1, "num_ctx": 12288, "keep_alive": "2m"}))
            writer.cfg["temperature"] = 0.1
            try:
                out, note = merge_facts(topic, out, writer)
                if note:
                    notes.append(note)
            finally:
                writer.unload()
    finally:
        if llm is not None:
            llm.unload()
    for n in notes:
        log.info("[%s]   más fuentes: %s", slug, n)
    return out
