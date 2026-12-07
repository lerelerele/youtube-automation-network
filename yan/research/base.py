from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import asdict, dataclass, field


@dataclass
class Signal:
    """One piece of evidence that a topic is getting attention.

    evidence:
      verified   - a number read from a platform/API (views, upvotes, traffic bucket as published)
      estimate   - a number we derived (multiples, velocity) or a platform's own coarse estimate
      hypothesis - a judgement with no measurement behind it
    """
    collector: str
    topic: str
    title: str
    url: str = ""
    published_at: str = ""          # ISO date
    metrics: dict = field(default_factory=dict)
    evidence: str = "verified"
    source_domain: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)


class Collector:
    name = "base"

    def __init__(self, channel, settings: dict):
        self.channel = channel
        self.settings = settings

    def available(self) -> tuple[bool, str]:
        return True, "ok"

    def collect(self) -> list[Signal]:  # pragma: no cover
        raise NotImplementedError


_STOP = set("""a al and the of de del la el los las en un una y o para por con que is are to in on for
why how what como por qué que cómo este esta this that with sin más mas your tu su""".split())


def normalize(text: str) -> list[str]:
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    toks = re.findall(r"[\w]+", t)
    return [x for x in toks if x not in _STOP and len(x) > 1]


def fingerprint(topic: str) -> str:
    return hashlib.sha1(" ".join(sorted(set(normalize(topic)))).encode()).hexdigest()[:16]


def jaccard(a: str, b: str) -> float:
    A, B = set(normalize(a)), set(normalize(b))
    return len(A & B) / len(A | B) if A and B else 0.0


def domain(url: str) -> str:
    m = re.match(r"https?://(?:www\.)?([^/]+)", url or "")
    return m.group(1) if m else ""
