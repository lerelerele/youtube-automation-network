"""Niche news as a research source: publisher RSS/Atom feeds + Hacker News. Free, no keys.

Why this exists: the factory (continuous production) needs a source that (a) is on the channel's
niche, (b) changes every day and (c) carries FACTS with a URL, because the script writer may only
use figures found in the evidence. Trend lists (Google Trends) give names without facts; feeds give
the story itself.

  News        [research.news] feeds = [...]   -> stories; the same story in several outlets = one topic
  HackerNews  front page (public Algolia API) -> English tech stories with points/comments

`enrich()` adds facts to an opportunity whose evidence is thin by reading the linked article
(robots.txt is honoured; at most `max_pages` pages per topic). The facts are working material for
the script writer and stay on this PC; the script itself must be written in new words (enforced in
content/script.py) and the article URLs go in the video description as sources.
"""
from __future__ import annotations

import html as _html
import json
import re
import urllib.parse
import time
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from .base import Collector, Signal, domain, normalize

UA = "Mozilla/5.0 (compatible; YAN-research/1.0; personal, low volume)"


def _get(url: str, timeout: int = 25, limit: int = 3_000_000) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    # urlopen's timeout is per socket read: a server that trickles bytes could hold the factory for hours
    # (seen 18-11 22:00). Cap the whole download too.
    end, buf = time.monotonic() + timeout * 2, bytearray()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        while len(buf) < limit:
            chunk = r.read(min(65536, limit - len(buf)))
            if not chunk:
                break
            buf += chunk
            if time.monotonic() > end:
                raise TimeoutError(f"download took more than {timeout * 2} s: {url}")
    return bytes(buf)


# ------------------------------------------------------------------ HTML -> text -> facts
class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "figure", "figcaption", "aside", "nav", "footer", "header", "form",
            "button", "svg", "iframe", "select", "template"}
    BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "blockquote", "div", "br", "tr", "section", "article"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.buf, self.blocks, self.in_article, self.articles = 0, [], [], 0, []
        self.link, self.linked, self.heading, self.items = 0, 0, "", None
        self.where: list[str] = []      # open block tags of this block: is it a heading? a list item?

    HEADS = ("h1", "h2", "h3", "h4")

    def _out(self, block):
        self.blocks.append(block)
        if self.in_article and self.articles:
            self.articles[-1].append(block)

    def _flush(self):
        t = re.sub(r"\s+", " ", "".join(self.buf)).strip()
        linked, self.buf, self.linked = self.linked, [], 0
        if not t:
            return
        # mostly link text = a teaser of another story (or an index), not this article
        kind = "link" if linked > 0.6 * len(t) else "text"
        if any(h in self.where for h in self.HEADS):
            kind, self.heading = "head", t
        elif "li" in self.where and self.items is not None:
            self.items.append((t, kind))
        self._out(_Block(t, kind))

    def _list(self):
        """End of a <ul>/<ol>: a heading with short items under it is one fact ("Mejor narrativa: A; B; C.")."""
        items, self.items = self.items or [], None
        short = [t for t, k in items if k == "text" and len(t) <= 90]
        if self.heading and len(self.heading) <= 80 and 3 <= len(short) == len(items) <= 12:
            head = self.heading.rstrip(" .:;?")
            self._out(_Block(f"{head}: {'; '.join(x.rstrip(' .;') for x in short)}.", "list"))
            self.heading = ""

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BLOCK:
            self._flush()
            if tag != "br":
                self.where = (self.where + [tag])[-12:]
        if tag == "a":
            self.link = 1
        if tag in ("ul", "ol"):
            self._flush()
            self.items = []
        if tag == "article":
            self.in_article += 1
            if self.in_article == 1:   # each top-level <article> apart: news pages list related stories as articles
                self.articles.append([])

    def handle_endtag(self, tag):
        if tag in self.BLOCK:
            self._flush()
            if tag in self.where:      # unclosed inner tags close with it
                i = len(self.where) - 1 - self.where[::-1].index(tag)
                self.where = self.where[:i]
        if tag == "a":
            self.link = 0
        if tag in ("ul", "ol"):
            self._flush()
            self._list()
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "article" and self.in_article:
            self.in_article -= 1

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)
            if self.link:
                self.linked += len(data.strip())


class _Block(str):
    """A block of text that remembers what it was: text | link | head | list."""
    def __new__(cls, text, kind="text"):
        b = str.__new__(cls, text)
        b.kind = kind
        return b


_END = re.compile(r"[.!?…。！？][\"'»”’)\]]*$")
_LIST_FACT = re.compile(r"^[^.;:]{3,80}: [^;]{2,90}(?:; [^;]{2,90}){2,11}\.$")


def is_list_fact(t: str) -> bool:
    """'Mejor narrativa: A; B; C.' - names in the source's order: a fact, not prose that can be copied."""
    return bool(_LIST_FACT.match(t or ""))


def is_statement(t: str) -> bool:
    """A full sentence that says something. Headlines of other stories have no full stop; questions and
    'a continuación os dejamos...' state nothing (23-11: a page's related headlines counted as 18 facts)."""
    t = (t or "").strip()
    return is_list_fact(t) or bool(_END.search(t) and not t.endswith("?") and not _JUNK.search(t) and not _META.search(t))


def html_to_text(html: str, min_block: int = 0) -> str:
    """Readable text of an HTML fragment or page: the longest <article> element when the page has one
    (the others are usually teasers of related stories, whose facts do not belong to this one)."""
    p = _Text()
    try:
        p.feed(html)
        p.close()
    except Exception:  # broken markup: keep what was parsed
        pass
    p._flush()
    size = lambda bs: sum(len(b) for b in bs if b.kind != "list")  # noqa: E731
    main = max(p.articles, key=size, default=[])
    blocks = main if size(main) > 400 else p.blocks
    if not min_block:
        return "\n".join(b for b in blocks if b.kind != "list")
    return "\n".join(b for b in blocks if b.kind == "list" or
                     (b.kind == "text" and len(b) >= min_block and _END.search(b)))


_SENT = re.compile(r"(?<=[.!?…])\s+(?=[\"'«“¿¡(\[]?[A-ZÁÉÍÓÚÑÜÀÈÌÒÙÄÖÇ0-9])|(?<=[。！？])|\n+")
_JUNK = re.compile(r"cookie|newsletter|suscr[ií]b|subscribe|sign up|síguenos|follow us|©|all rights reserved|"
                   r"todos los derechos|imagen \||image:|foto:|via \||publicidad|advertisement|comentarios|"
                   r"leer más|read more|te recomendamos|en xataka \||en genbeta \|", re.I)

_META = re.compile(r"a continuaci[oó]n (?:os|te|les)|sin m[aá]s dilaci[oó]n|(?:os|te) dejamos (?:con )?(?:el|la) list|"
                   r"aqu[ií] (?:ten[eé]is|tienes|tambi[eé]n detallaremos)|^en [\w áéíóúñ]{2,25} \||"
                   r"en este art[ií]culo|te contamos|os contamos", re.I)


def sentences(text: str) -> list[str]:
    out = []
    parts = []
    text = re.sub(r"\b([ad])\.\s?C\.(?=[\s,;:)])", r"\1.C.", text or "")
    text = re.sub(r"\b(Jan|Feb|Mar|Apr|Aug|Sept?|Oct|Nov|Dec)\.(?=\s\d)", r"\1", text)     # "Aug. 3" is not a full stop
    for line in (text or "").split("\n"):       # a list is one fact even if a name has a full stop ("Mouse: P.I.")
        parts += [line] if is_list_fact(line.strip()) else _SENT.split(line)
    for s in parts:
        if is_list_fact(s.strip()):
            out.append(s.strip())
            continue
        s = s.strip(" \t-–•·")
        if s:
            out.append(s)
    return out


def facts_from_text(text: str, max_facts: int = 7, min_len: int = 40, max_len: int = 260) -> list[str]:
    """The lede (what happened) plus the sentences that carry figures. Order of appearance is kept."""
    sents = [s for s in sentences(text) if is_list_fact(s) or
             (min_len <= len(s) <= max_len and not s.endswith("?") and not _JUNK.search(s) and not _META.search(s))]
    picked, seen = [], set()

    def add(s):
        k = " ".join(normalize(s))
        if k and k not in seen:
            seen.add(k)
            picked.append(s)

    for s in sents[:2]:
        add(s)
    for s in sents[2:]:
        if len(picked) >= max_facts:
            break
        if re.search(r"\d", s) or is_list_fact(s):
            add(s)
    return picked[:max_facts]


# ------------------------------------------------------------------ feeds
def _iso(s: str) -> str:
    s = (s or "").strip()
    if not s:
        return ""
    try:
        return parsedate_to_datetime(s).astimezone(timezone.utc).date().isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        m = re.match(r"\d{4}-\d{2}-\d{2}", s)
        return m.group(0) if m else ""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def parse_feed(xml_bytes: bytes) -> list[dict]:
    """RSS 2.0 / RSS 1.0 / Atom -> [{title, url, published, text}]. Tolerates namespaces and CDATA."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:      # HTML entities (&nbsp; &eacute; ...) outside CDATA are not XML: resolve them and retry
        text = xml_bytes.decode("utf-8", "replace")
        text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos);)([A-Za-z][A-Za-z0-9]*);",
                      lambda m: _html.unescape(m.group(0)) if _html.unescape(m.group(0)) != m.group(0) else " ", text)
        root = ET.fromstring(text.encode("utf-8"))
    items = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = url = pub = ""
        bodies = []
        for c in el:
            t = _local(c.tag)
            if t == "title":
                title = html_to_text(c.text or "").replace("\n", " ").strip()
            elif t == "link":
                href = c.attrib.get("href")
                if href and c.attrib.get("rel", "alternate") == "alternate":
                    url = url or href
                elif c.text and c.text.strip():
                    url = url or c.text.strip()
            elif t in ("pubdate", "published", "updated", "date"):
                pub = pub or _iso(c.text or "")
            elif t in ("encoded", "content", "description", "summary"):
                if c.text:
                    bodies.append(c.text)
        if not title or not url.startswith("http"):
            continue
        body = max(bodies, key=len) if bodies else ""
        items.append({"title": title, "url": url, "published": pub, "text": html_to_text(body) if body else ""})
    return items


def _days_old(iso: str) -> int | None:
    try:
        return (date.today() - date.fromisoformat(iso[:10])).days
    except (ValueError, TypeError):
        return None


def cluster(items: list[dict], min_shared: int = 3, min_jaccard: float = 0.28) -> list[list[dict]]:
    """Group the same story told by several outlets. Greedy on title words; the first article seeds
    the group, so one group cannot drift from story to story."""
    groups: list[tuple[set, list[dict]]] = []
    for it in items:
        toks = set(normalize(it["title"]))
        best, best_j = None, 0.0
        for seed, members in groups:
            shared = len(toks & seed)
            j = shared / len(toks | seed) if toks and seed else 0.0
            if (shared >= min_shared and j >= min_jaccard) or j >= 0.5:
                if j > best_j:
                    best, best_j = members, j
        if best is not None:
            best.append(it)
        else:
            groups.append((toks, [it]))
    return [m for _, m in groups]


class News(Collector):
    """[research.news] feeds = ["https://.../feed", ...]  max_age_days = 3  max_items_per_feed = 40"""
    name = "news"

    def cfg(self) -> dict:
        return self.channel.get("research", "news", {}) or {}

    def available(self):
        return (True, "ok") if self.cfg().get("feeds") else (False, "add [research.news] feeds = [...] to channel.toml")

    def fetch_all(self) -> tuple[list[dict], list[dict]]:
        c = self.cfg()
        max_age, per_feed = int(c.get("max_age_days", 3)), int(c.get("max_items_per_feed", 40))
        items, status = [], []
        for feed in c.get("feeds", []):
            try:
                got = parse_feed(_get(feed))[:per_feed]
            except Exception as e:  # one dead feed must not stop the others
                status.append({"feed": feed, "ok": False, "reason": f"{type(e).__name__}: {e}"[:200]})
                continue
            fresh = [g for g in got if (_days_old(g["published"]) or 0) <= max_age]
            status.append({"feed": feed, "ok": True, "items": len(got), "fresh": len(fresh)})
            items += fresh
        return items, status

    def to_signals(self, items: list[dict]) -> list[Signal]:
        seen, uniq = set(), []
        for it in items:
            if it["url"] not in seen:
                seen.add(it["url"])
                uniq.append(it)
        out = []
        for group in cluster(uniq):
            topic = clean_topic(group[0]["title"])
            outlets = len({domain(g["url"]) for g in group})
            for g in group:
                out.append(Signal(self.name, topic, g["title"], g["url"], g["published"],
                                  {"outlets": outlets, "articles": len(group)}, "verified", domain(g["url"]),
                                  {"claims": facts_from_text(g["text"]) if g["text"] else []}))
        return out

    def collect(self) -> list[Signal]:
        items, status = self.fetch_all()
        self.status = status
        if not items and status and not any(s["ok"] for s in status):
            raise RuntimeError("every feed failed: " + "; ".join(f"{s['feed']} -> {s['reason']}" for s in status)[:400])
        return self.to_signals(items)


class HackerNews(Collector):
    """Front page of Hacker News through its public search API (no key). English."""
    name = "hackernews"
    URL = "https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage=40"

    def parse(self, raw: bytes) -> list[Signal]:
        out = []
        min_points = int((self.channel.get("research", "hackernews", {}) or {}).get("min_points", 150))
        for h in json.loads(raw).get("hits", []):
            url, pts = h.get("url") or "", h.get("points") or 0
            if not url or pts < min_points or not h.get("title"):
                continue
            title = re.sub(r"^(Show|Ask|Tell|Launch) HN:\s*", "", h["title"])
            out.append(Signal(self.name, clean_topic(title), title, url, (h.get("created_at") or "")[:10],
                              {"points": pts, "comments": h.get("num_comments") or 0}, "verified", domain(url),
                              {"discussion": f"https://news.ycombinator.com/item?id={h.get('objectID')}", "claims": []}))
        return out

    def collect(self) -> list[Signal]:
        return self.parse(_get(self.URL))


def clean_topic(title: str) -> str:
    t = re.sub(r"\s+", " ", title).strip()
    t = re.sub(r"\s+[|\-–—]\s+[^|\-–—]{2,30}$", "", t) if len(t) > 60 else t  # trailing " | Outlet"
    return t[:140].rstrip(" .,:;")


# ------------------------------------------------------------------ evidence enrichment
_ROBOTS: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def allowed(url: str) -> bool:
    p = urllib.parse.urlsplit(url)
    base = f"{p.scheme}://{p.netloc}"
    if base not in _ROBOTS:
        rp = urllib.robotparser.RobotFileParser()
        try:
            rp.parse(_get(base + "/robots.txt", timeout=10, limit=500_000).decode("utf-8", "replace").splitlines())
            _ROBOTS[base] = rp
        except Exception:  # no robots.txt (404) or unreachable: nothing forbids a single read
            _ROBOTS[base] = None
    rp = _ROBOTS[base]
    return True if rp is None else rp.can_fetch(UA, url)


def decode_page(raw: bytes) -> str:
    """UTF-8 if it really is; else what the page declares; else cp1252 (elmundo.es came with every accent broken)."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = re.search(rb"charset=[\"']?([\w-]+)", raw[:3000])
    declared = m.group(1).decode("ascii", "replace").lower() if m else ""
    if raw.count(b"\xc3") > 3 and declared in ("", "utf-8", "utf8"):       # UTF-8 with a broken byte (or cut at the limit)
        return raw.decode("utf-8", "replace")
    try:
        return raw.decode(declared if declared not in ("", "utf-8", "utf8") else "cp1252", "replace")
    except LookupError:
        return raw.decode("cp1252", "replace")


def fetch_article(url: str) -> str:
    return html_to_text(decode_page(_get(url, limit=2_500_000)), min_block=60)


SKIP_DOMAINS = ("youtube.com", "youtu.be", "twitter.com", "x.com", "reddit.com", "tiktok.com", "instagram.com",
                "facebook.com", "github.com", "news.ycombinator.com")


def count_facts(signals: list[dict]) -> int:
    return sum(len((s.get("extra") or {}).get("claims") or []) for s in signals)


def enrich(signals: list[dict], max_pages: int = 4, want: int = 3, fetch=None) -> tuple[list[dict], list[dict]]:
    """Read the linked article of the signals that carry fewer than `want` facts. Returns the signals
    (same order, facts added) and a log of what was read. Google Trends items bring their related
    news links, which are read too."""
    fetch = fetch or fetch_article
    log, pages = [], 0
    for s in signals:
        ex = s.setdefault("extra", {})
        if len(ex.get("claims") or []) >= want:
            continue
        urls = [s.get("url") or ""] + [n.get("url", "") for n in ex.get("news") or []]
        for url in [u for u in dict.fromkeys(urls) if u.startswith("http")]:
            if pages >= max_pages:
                break
            if any(d in domain(url) for d in SKIP_DOMAINS):
                continue
            pages += 1
            try:
                if not allowed(url):
                    log.append({"url": url, "ok": False, "reason": "robots.txt disallows"})
                    continue
                facts = facts_from_text(fetch(url))
            except Exception as e:
                log.append({"url": url, "ok": False, "reason": f"{type(e).__name__}: {e}"[:160]})
                continue
            log.append({"url": url, "ok": True, "facts": len(facts)})
            if facts:
                if url != s.get("url"):   # the fact gate checks URLs: cite the page the facts came from
                    s["url"], s["source_domain"] = url, domain(url)
                ex["claims"] = (ex.get("claims") or []) + facts
                break
    return signals, log
