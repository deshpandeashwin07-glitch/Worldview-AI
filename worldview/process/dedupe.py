"""Rewritten-duplicate detection without AI.

Two headlines from different sources are treated as the same story when, after
removing common words, they share most of their words (Jaccard similarity).
The later copy is kept (it is corroboration) but linked to the first.
Phase 4 adds meaning-based (embedding) comparison on top of this.
"""

from __future__ import annotations

import re

STOPWORDS = set("""a an the and or but of in on at to for from by with as is are was were be been being has have had
it its this that these those after before over under into about amid says said say new how why what who when where
will would could should may might can not no than then up down out more most just""".split())
SIMILARITY_THRESHOLD = 0.6
MIN_TOKENS = 4


def tokens(title: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return frozenset(w for w in words if w not in STOPWORDS and len(w) > 1)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_rewrite(a: frozenset[str], b: frozenset[str]) -> bool:
    return min(len(a), len(b)) >= MIN_TOKENS and jaccard(a, b) >= SIMILARITY_THRESHOLD
