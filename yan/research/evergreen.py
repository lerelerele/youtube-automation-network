"""Evergreen topics with facts: Wikipedia articles of the channel's niche. Free, no key.

Why: almost every topic came from news feeds, and a news video stops getting views in a week or two.
A topic that is still interesting in a year (a battle, an animal, how an engine works) keeps
bringing views. The factory mixes them in with `[strategy] evergreen_share` (see pipeline.select).

    channel.toml
        [research]
        collectors = ["news", ..., "evergreen"]
        [research.evergreen]
        queries = ["batalla", "imperio", ...]    # search terms of the niche (default: seed_topics)
        per_run = 6                              # articles added per research run
        min_words = 1500                         # long articles only: enough facts for a video
        filter = ""                              # extra CirrusSearch filter, e.g. 'incategory:"..."'

Each signal carries up to 8 facts (sentences with figures) read from the article and the article URL,
so the fact gate and the "Fuente:" line work as with news. Wikipedia text is CC BY-SA: the facts are
used, the script is written in new words (copied-lines gate) and the article is cited as the source.

30-11-2026: the search was sorted at random, which returns ANY long article that contains the word, and
every evergreen topic passed the niche gate because it was searched with the channel's queries. So
naturaleza got «Ocupación japonesa de Corea», motor «Marc Almond», games «1992». Now the search is sorted
by relevance (the article is about the word), and the local model reads the title and the lead of each
article and says whether it is one concrete subject of the channel (NICHE_JUDGE). Only those pass the
niche gate on their own (extra["niche_ok"]). Without an answer from the model the article is left out.
"""
from __future__ import annotations

import json
import logging
import random
import re
import time
import urllib.error
import urllib.parse
from datetime import date

from . import news
from .base import Collector, Signal, domain, normalize

log = logging.getLogger("yan")
UA = "YAN-research/1.0 (personal, low volume)"
PAUSE = 1.0          # seconds between calls: Wikipedia answers 429 to quick bursts (seen 30-11)


def _api(lang: str, **params) -> dict:
    params = {"format": "json", "formatversion": "2", **params}
    url = f"https://{lang}.wikipedia.org/w/api.php?" + urllib.parse.urlencode(params)
    return json.loads(news._get(url, timeout=30))


def _call(lang: str, **params) -> dict:
    """_api with a pause, and two more tries after a 429 (waiting what Wikipedia asks, at most a minute)."""
    wait = PAUSE
    for _ in range(2):
        time.sleep(wait)
        try:
            return _api(lang, **params)
        except urllib.error.HTTPError as e:
            if e.code != 429:
                raise
            try:
                wait = min(60.0, max(15 * PAUSE, float(e.headers.get("Retry-After") or 0)))
            except (TypeError, ValueError):
                wait = 15 * PAUSE
    time.sleep(wait)
    return _api(lang, **params)


# pages of another field that a search for the niche's word finds: «Imperio (telenovela)», «Faraón (videojuego)»
_OTHER_FIELD = re.compile(r"\((?:[^)]*\b(?:película|film|telenovela|serie|novela|libro|álbum|canción|banda|grupo|cómic|"
                          r"historieta|personaje|revista|programa|obra|ópera|municipio|localidad|comarca|club|equipo|"
                          r"empresa|universidad))\b[^)]*\)", re.I)

NICHE_JUDGE = """NICHE_TOPIC
A YouTube channel makes videos about: {niche}.
Wikipedia article: {title}
{lead}

First say in one short sentence what the article is about.
Then answer "yes" only if the article is about ONE concrete subject of that channel's field (a battle, an empire, a pharaoh,
an animal, a national park, a volcano, an engine, a car model or maker, a race circuit, a video game, a console, a scientific
experiment or theory, a discovery, a processor, a technology...) that the channel's viewers would watch a video about.
Answer "no" when it belongs to another field: a film, novel, TV series, song or album, a town or region, a university or
school, a theme park or attraction, a politician, singer or sports team, a company or person outside the field, a video game when the channel is not
about video games. Also "no" when it is the name of the whole field or of a general idea ("Química", "Batalla",
"Experimento", "Imperio", "Videojuego"), a list, or a page about a word.

Return JSON only: {{"about": "...", "answer": "yes" or "no"}}"""
# Measured 30-11 on 127 articles: all 16 off-niche topics evergreen had brought (Corea, Marc Almond, 1992, Toluca,
# Star Citizen, Asbesto, Moralzarzal...) were "no"; battles, dynasties, parks, volcanoes, consoles, car makers "yes".


def judge(niche: str, title: str, lead: str, llm) -> tuple[bool, str]:
    """Is this article one concrete subject of the channel? (answer, what the model says it is about)."""
    from ..content.llm import extract_json
    try:
        a = extract_json(llm.complete(NICHE_JUDGE.format(niche=niche, title=title, lead=lead[:700]),
                                      "You sort encyclopedia articles. Output JSON only."))
        return str(a.get("answer") or "").strip().lower() == "yes", str(a.get("about") or "")[:200]
    except Exception as e:
        log.warning("evergreen: el juez de nicho falló con %s: %s", title, str(e)[:120])
        return False, ""


class Evergreen(Collector):
    name = "evergreen"

    def cfg(self) -> dict:
        return self.channel.get("research", "evergreen", {}) or {}

    def queries(self) -> list[str]:
        return list(self.cfg().get("queries") or self.channel.get("research", "seed_topics", []) or [])

    def available(self):
        return (True, "ok") if self.queries() else (False, "add [research.evergreen] queries = [...]")

    def search(self, lang: str, query: str, n: int = 50) -> list[dict]:
        """The articles ABOUT the word first (relevance). srsort=random returned any article that mentions it."""
        q = query + (" " + self.cfg()["filter"] if self.cfg().get("filter") else "")
        r = _call(lang, action="query", list="search", srsearch=q, srnamespace=0, srlimit=n, srprop="wordcount")
        return r.get("query", {}).get("search", [])

    def extract(self, lang: str, title: str) -> str:
        r = _call(lang, action="query", prop="extracts", explaintext=1, exsectionformat="plain",
                  titles=title, redirects=1)
        pages = r.get("query", {}).get("pages", [])
        return (pages[0].get("extract") or "")[:40000] if pages else ""

    def leads(self, lang: str, titles: list[str]) -> dict[str, str]:
        """The first paragraphs of up to 20 articles in one call."""
        if not titles:
            return {}
        r = _call(lang, action="query", prop="extracts", exintro=1, explaintext=1, exlimit=20, redirects=1,
                  titles="|".join(titles[:20]))
        qy = r.get("query", {})
        to = {x["from"]: x["to"] for x in (qy.get("normalized") or []) + (qy.get("redirects") or [])}
        got = {p.get("title"): p.get("extract") or "" for p in qy.get("pages") or []}
        return {t: got.get(to.get(t, t), got.get(t, "")) for t in titles[:20]}

    def _llm(self):
        if getattr(self, "llm", None) is None:
            from ..config import settings
            from ..content.llm import LLM
            lc = dict(self.settings.get("llm") or settings().get("llm") or {})
            self.llm = LLM({**lc, "temperature": 0.0, "keep_alive": "2m"})
        return self.llm

    def _done(self) -> set[str]:
        """Topics this channel already has (any status): relevance gives the same articles every time."""
        try:
            from .. import db
            with db.connect() as con:
                return {" ".join(normalize(r[0])) for r in con.execute(
                    "SELECT topic FROM opportunities WHERE channel=?", (self.channel.slug,))}
        except Exception:
            return set()

    def collect(self) -> list[Signal]:
        c, lang = self.cfg(), self.channel.language
        per_run, min_words = int(c.get("per_run", 6)), int(c.get("min_words", 1500))
        per_query = int(c.get("judge_per_query", 6))        # articles the model reads per search term
        niche = self.channel.get("channel", "niche", "") or ", ".join(self.queries())
        rnd = random.Random(f"{self.channel.slug}-{date.today()}-{random.random()}")
        queries = self.queries()
        rnd.shuffle(queries)
        done = self._done()
        fields = [normalize(x) for x in queries]
        out, seen, self.status = [], set(), []
        try:
            for q in queries:
                if len(out) >= per_run:
                    break
                try:
                    hits = [h for h in self.search(lang, q) if (h.get("wordcount") or 0) >= min_words
                            and "desambiguación" not in h["title"].lower()
                            and not h["title"].startswith(("Anexo:", "Lista "))
                            and normalize(h["title"]) not in fields                  # «Batalla», «Videojuego»: the whole field
                            and not _OTHER_FIELD.search(h["title"])
                            and " ".join(normalize(h["title"])) not in done and h["title"] not in seen]
                    rnd.shuffle(hits)
                    hits = hits[:per_query]
                    leads = self.leads(lang, [h["title"] for h in hits])
                except Exception as e:
                    self.status.append({"query": q, "ok": False, "reason": f"{type(e).__name__}: {e}"[:160]})
                    continue
                kept = 0
                for h in hits:
                    if kept >= 2 or len(out) >= per_run:     # at most two articles per search term: variety
                        break
                    seen.add(h["title"])
                    ok, about = judge(niche, h["title"], leads.get(h["title"], ""), self._llm())
                    if not ok:
                        log.info("evergreen [%s]: fuera del nicho: %s (%s)", self.channel.slug, h["title"], about[:90])
                        continue
                    try:
                        text = self.extract(lang, h["title"])
                    except Exception as e:                 # one article that fails: the others still count
                        log.warning("evergreen [%s]: no pude leer %s: %s", self.channel.slug, h["title"], str(e)[:120])
                        continue
                    facts = news.facts_from_text(text, max_facts=8)
                    if len(facts) < 3:
                        continue
                    kept += 1
                    url = f"https://{lang}.wikipedia.org/wiki/" + urllib.parse.quote(h["title"].replace(" ", "_"))
                    out.append(Signal(self.name, h["title"], facts[0][:200], url, "", {"words": h.get("wordcount")},
                                      "verified", domain(url), {"claims": facts, "evergreen": True, "query": q,
                                                                "niche_ok": True, "about": about}))
                self.status.append({"query": q, "ok": True, "hits": len(hits), "kept": kept})
        finally:
            if getattr(self, "llm", None) is not None and hasattr(self.llm, "unload"):
                self.llm.unload()                        # the GPU is for the voice and the pictures
        if not out and self.status and not any(s["ok"] for s in self.status):
            raise RuntimeError("Wikipedia no responde: " + "; ".join(s.get("reason", "") for s in self.status)[:300])
        return out


def is_evergreen(sources: list[dict]) -> bool:
    return any((s.get("extra") or {}).get("evergreen") or s.get("collector") == "evergreen" for s in sources or [])
