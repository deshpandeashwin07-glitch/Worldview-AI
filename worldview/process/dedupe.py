"""Rewritten-duplicate detection without AI.

Two articles from different sources are treated as the same story when they
were published within 3 days of each other and their headlines are identical
or share most of their words (Jaccard similarity). Explainers and opinion
pieces ("Why ...", "How ...", "Analysis: ...") are never linked, because they
add something a news report does not.

Copies are grouped; the article PUBLISHED first is the original and every other
member points at it directly (never at another copy). Copies are kept, since
they are corroboration. Phase 4 adds meaning-based comparison on top of this.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from worldview.db import models

STOPWORDS = set("""a an the and or but of in on at to for from by with as is are was were be been being has have had
it its this that these those after before over under into about amid says said say new how why what who when where
will would could should may might can not no than then up down out more most just""".split())
SIMILARITY_THRESHOLD = 0.6
MIN_TOKENS = 4
WINDOW = timedelta(days=3)
NON_NEWS_RE = re.compile(
    r"^\s*(why|how|what|explained|explainer|analysis|opinion|comment|editorial|view|podcast|quiz|watch|live)\b"
    r"|\b(explained|what to know|what we know|things to know|fact check)\b",
    re.IGNORECASE)


def tokens(title: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return frozenset(w for w in words if w not in STOPWORDS and len(w) > 1)


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_rewrite(a: frozenset[str], b: frozenset[str]) -> bool:
    return min(len(a), len(b)) >= MIN_TOKENS and jaccard(a, b) >= SIMILARITY_THRESHOLD


def is_non_news(title: str) -> bool:
    return bool(NON_NEWS_RE.search(title or ""))


@dataclass
class _Row:
    id: int
    source_id: int
    tokens: frozenset[str]
    title_hash: str
    published: datetime
    dup_of: int | None
    non_news: bool


def _aware(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class _UnionFind:
    def __init__(self) -> None:
        self.parent: dict[int, int] = {}

    def find(self, x: int) -> int:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def link_duplicates(s: Session, new_ids: list[int]) -> int:
    """Link new articles to copies of the same story. Returns how many links changed."""
    if not new_ids:
        return 0
    new_set = set(new_ids)
    bounds = s.execute(select(models.Article.published_at).where(models.Article.id.in_(new_ids))).scalars().all()
    dates = [_aware(d) for d in bounds if d is not None]
    if not dates:
        return 0
    lo, hi = min(dates) - WINDOW, max(dates) + WINDOW

    rows: dict[int, _Row] = {}
    for r in s.execute(select(models.Article.id, models.Article.source_id, models.Article.title,
                              models.Article.title_hash, models.Article.published_at,
                              models.Article.duplicate_of_id)
                       .where(models.Article.published_at >= lo, models.Article.published_at <= hi)):
        rows[r.id] = _Row(r.id, r.source_id, tokens(r.title), r.title_hash, _aware(r.published_at),
                          r.duplicate_of_id, is_non_news(r.title))

    # Index headline words so each article is compared only with plausible candidates.
    index: dict[str, list[int]] = defaultdict(list)
    for row in rows.values():
        for t in row.tokens:
            index[t].append(row.id)

    uf = _UnionFind()
    for row in rows.values():                      # keep existing groups together
        if row.dup_of is not None and row.dup_of in rows:
            uf.union(row.dup_of, row.id)

    for nid in new_ids:
        me = rows.get(nid)
        if me is None or me.non_news:
            continue
        shared: dict[int, int] = defaultdict(int)
        for t in me.tokens:
            for other in index[t]:
                shared[other] += 1
        candidates = {o for o, n in shared.items() if n >= 2}
        candidates |= {r.id for r in rows.values() if r.title_hash == me.title_hash}
        for oid in candidates:
            other = rows[oid]
            if oid == nid or other.source_id == me.source_id or other.non_news:
                continue
            if abs(other.published - me.published) > WINDOW:
                continue                            # checked per pair, not per batch
            if other.title_hash == me.title_hash or is_rewrite(me.tokens, other.tokens):
                uf.union(nid, oid)

    groups: dict[int, list[int]] = defaultdict(list)
    for rid in rows:
        groups[uf.find(rid)].append(rid)

    changed = 0
    for members in groups.values():
        if len(members) < 2 or not (new_set & set(members)):
            continue
        original = min(members, key=lambda m: (rows[m].published, m))   # published first wins
        for m in members:
            want = None if m == original else original
            if rows[m].dup_of != want:
                s.get(models.Article, m).duplicate_of_id = want
                rows[m].dup_of = want
                changed += 1
    return changed
