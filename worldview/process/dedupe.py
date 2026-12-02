"""Rewritten-duplicate detection without AI.

Two articles from different sources are treated as the same story when they
were published within 3 days of each other and their headlines are identical
or share most of their words (Jaccard similarity). Explainers and opinion
pieces ("Why ...", "How ...", "Analysis: ...") are never linked, because they
add something a news report does not.

Every copy is checked DIRECTLY against its original (no "A looks like B, B looks
like C, so A = C" chains). The article published first is the original. Reworded
headlines must be within 24 hours of the original, identical ones within 3 days.
Previews ("X to host Y", "set to meet") are kept separate from the event itself.
Copies are kept, since they are corroboration. Phase 4 adds meaning-based
comparison on top of this.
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
WINDOW = timedelta(days=3)               # identical headlines
REWRITE_WINDOW = timedelta(hours=24)      # reworded headlines
NON_NEWS_RE = re.compile(
    r"^\s*who (is|was|are|were)\b|^\s*(why|how|what|explained|explainer|analysis|opinion|comment|editorial|view|podcast|quiz|watch|live)\b"
    r"|\b(explained|what to know|what we know|things to know|fact check)\b"
    r"|\b(to host|set to (meet|visit|host|announce|launch)|to meet|will meet|to visit|will visit|ahead of)\b",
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


def _same_story(a: _Row, b: _Row) -> bool:
    """Direct test between two articles; no transitivity."""
    if a.id == b.id or a.source_id == b.source_id or a.non_news or b.non_news:
        return False
    gap = abs(a.published - b.published)
    if a.title_hash == b.title_hash:
        return gap <= WINDOW
    return gap <= REWRITE_WINDOW and is_rewrite(a.tokens, b.tokens)


def link_duplicates(s: Session, new_ids: list[int]) -> int:
    """Link new articles to an original of the same story. Returns how many links changed."""
    if not new_ids:
        return 0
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

    index: dict[str, list[int]] = defaultdict(list)
    by_hash: dict[str, list[int]] = defaultdict(list)
    copies: dict[int, set[int]] = defaultdict(set)
    for row in rows.values():
        for t in row.tokens:
            index[t].append(row.id)
        by_hash[row.title_hash].append(row.id)
        if row.dup_of is not None:
            copies[row.dup_of].add(row.id)

    changed: set[int] = set()

    def set_link(rid: int, original: int | None) -> None:
        old = rows[rid].dup_of
        if old == original:
            return
        if old is not None:
            copies[old].discard(rid)
        if original is not None:
            copies[original].add(rid)
        rows[rid].dup_of = original
        changed.add(rid)

    order = sorted((i for i in new_ids if i in rows), key=lambda i: (rows[i].published, i))
    for nid in order:
        me = rows[nid]
        if me.dup_of is not None or me.non_news:
            continue
        shared: dict[int, int] = defaultdict(int)
        for t in me.tokens:
            for other in index[t]:
                shared[other] += 1
        cands = {o for o, n in shared.items() if n >= 2} | set(by_hash[me.title_hash])
        # Only originals (not copies) can be linked to, and the test is direct.
        roots = sorted((rows[o] for o in cands if rows[o].dup_of is None and _same_story(me, rows[o])),
                       key=lambda r: (r.published, r.id))
        if not roots:
            continue
        root = roots[0]
        if (root.published, root.id) < (me.published, me.id):
            if not copies[nid]:                    # an original with copies is never demoted to a copy
                set_link(nid, root.id)
        else:
            # This article is older than the existing original: it takes over only if every
            # member of that group is directly the same story as it.
            members = [root.id, *copies[root.id]]
            if all(_same_story(me, rows[m]) for m in members):
                for m in members:
                    set_link(m, nid)

    for rid in changed:
        s.get(models.Article, rid).duplicate_of_id = rows[rid].dup_of
    return len(changed)
