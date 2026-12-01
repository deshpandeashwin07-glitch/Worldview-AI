"""Small text helpers shared by the intelligence modules. Pure Python, no models."""

from __future__ import annotations

import math
import re
from collections import Counter

from worldview.process.dedupe import STOPWORDS

# Words too common in news headlines to say anything about a topic or trend.
GENERIC = set("""report reports reported update updates news today week year years day days first last latest
first big top key major help helps make makes get gets set sets via amid group company companies firm firms
people world global launch launches launched use uses using now one two three million billion per cent percent
time back know like also another other own see sees look looks call calls plan plans move moves""".split())

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-']+|\d+(?:\.\d+)?%?")


def words(text: str | None) -> list[str]:
    """Lower-case content words, stopwords and generic headline words removed."""
    out = []
    for w in _WORD_RE.findall(text or ""):
        w = w.lower().strip("-'")
        if len(w) > 1 and w not in STOPWORDS and w not in GENERIC:
            out.append(w)
    return out


def bigrams(ws: list[str]) -> list[str]:
    return [f"{a} {b}" for a, b in zip(ws, ws[1:])]


def article_terms(title: str, summary: str | None, summary_chars: int = 400) -> Counter:
    """Weighted bag of words: headline words count double, plus headline bigrams."""
    tw = words(title)
    c = Counter()
    for w in tw:
        c[w] += 2.0
    for b in bigrams(tw):
        c[b] += 1.0
    for w in words((summary or "")[:summary_chars]):
        c[w] += 1.0
    return c


def tfidf(bag: Counter, idf: dict[str, float], default_idf: float) -> dict[str, float]:
    vec = {t: (1.0 + math.log(n)) * idf.get(t, default_idf) for t, n in bag.items() if n > 0}
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {t: v / norm for t, v in vec.items()}


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(t, 0.0) for t, v in a.items())


def build_idf(bags: list[Counter]) -> tuple[dict[str, float], float]:
    df = Counter()
    for bag in bags:
        df.update(bag.keys())
    n = max(len(bags), 1)
    idf = {t: math.log((1 + n) / (1 + d)) + 1.0 for t, d in df.items()}
    return idf, math.log(1 + n) + 1.0


def event_words(title: str, summary: str | None) -> set[str]:
    """Headline words that are ordinary words, not names.

    A word counts when it appears in lower case somewhere in the title or
    summary ("fined", "ransomware", "outage"). Names such as Apple or App Store
    are always capitalised, so two stories that only share a company name do
    not qualify. Works for Title Case headlines too, via the summary.
    """
    lower_seen = {w.lower() for w in _WORD_RE.findall(f"{title} {summary or ''}") if w[:1].islower()}
    return {w for w in words(title) if w in lower_seen}
