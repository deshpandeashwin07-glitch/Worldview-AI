"""Group copies of the same story from different sources into topics, without AI.

CURRENT MODE: STRICT. Four hand reviews on real articles showed that headline
word rules cannot tell "same event" from "same subject" reliably: every
looser rule that kept more stories together also joined separate stories
(wrongly inflating source counts). Joining two stories is worse than splitting
one, so by default two articles only match when they are copies or the same
headline reworded:

- published within 48 hours of each other,
- sharing four or more headline words (compared as word stems), and
- covering at least 60% of the shorter headline, weighted by rarity.

Articles from the same source need overlap of at least 80%, and sources marked
`group_own_items: false` (AWS, SEBI, RBI, arXiv) appear at most once per topic.
A newcomer must match at least half of a topic's articles, and a merge must
satisfy the same rule for every article, so one loosely related article can
never pull a different story in.

`strict=False` also accepts a shared name + event word (kept for comparison;
it failed the must-apart checks).

Optional meaning check (off by default, see worldview/intel/embed.py): when both
articles have a vector from the small local model, a pair from different
sources also matches if the vectors are at least `embed_threshold` similar,
they share at least one headline word, and they are within 48 hours. Quorum,
merge and one-per-topic rules still apply.

Shopping round-ups and horoscopes are left out (recorded once per article).
Regulator boilerplate ("Adjudication Order in the matter of") is ignored.
Topics with no new article for 3 days become dormant.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models
from worldview.db.session import session_scope
from worldview.intel.embed import from_bytes, similarity
from worldview.intel.text import (LIVE_OR_ROUNDUP_RE, anchor_words, article_terms, build_idf, cosine,
                                  event_words, exclusion_reason, headline_stems, ordinary_words, tfidf)
from worldview.process.dedupe import is_non_news

log = logging.getLogger(__name__)

PAIR_WINDOW = timedelta(hours=48)
MIN_SHARED_HEADLINE_WORDS = 2
EVENT_MATCH = 0.30               # headline overlap needed with a shared anchor and event word
REWORD_MATCH = 0.60              # overlap needed without them ...
REWORD_SHARED_WORDS = 4          # ... plus this many shared headline words
SAME_SOURCE_MATCH = 0.80         # same outlet: needs a much closer match (above the 0.60 reword limit)
QUORUM_SHARE = 0.5               # a newcomer must match at least half of a topic's articles
EMBED_MIN_SHARED_WORDS = 1        # meaning match still needs one shared headline word
OPEN_FOR = timedelta(days=3)
LOOKBACK = timedelta(days=7)


@dataclass
class TopicSummary:
    assigned: int = 0
    new_topics: int = 0
    dormant: int = 0
    merged: int = 0
    skipped_shopping: int = 0
    skipped_titles: list = field(default_factory=list)
    emptied: int = 0
    placements: dict = field(default_factory=dict)   # article id -> topic id (last 7 days)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class _Item:
    art: models.Article
    vec: dict
    headline: set
    events: set
    anchors: set
    when: datetime | None
    source_key: str
    emb: object = None               # unit vector from embed.from_bytes, or None


class Matcher:
    """Decides whether two articles are about the same development."""

    def __init__(self, separate_sources: set[str] | None = None, idf: dict | None = None,
                 default_idf: float = 1.0, strict: bool = True, embed_threshold: float | None = None):
        self.separate = separate_sources or set()
        self.embed_threshold = embed_threshold
        self.strict = strict
        self.idf = idf or {}
        self.default_idf = default_idf

    def _weight(self, words: set[str]) -> float:
        return sum(self.idf.get(w, self.default_idf) for w in words)

    def score(self, a: _Item, b: _Item) -> float:
        """Overlap score if the pair matches, else 0."""
        if a.when and b.when and abs(a.when - b.when) > PAIR_WINDOW:
            return 0.0
        same_source = a.art.source_id == b.art.source_id
        if same_source and a.source_key in self.separate:
            return 0.0
        shared = a.headline & b.headline
        word_score = self._word_score(a, b, shared, same_source)
        if word_score > 0 or same_source or self.embed_threshold is None:
            return word_score
        if len(shared) < EMBED_MIN_SHARED_WORDS:
            return 0.0
        sim = similarity(a.emb, b.emb)
        return sim if sim >= self.embed_threshold else 0.0

    def _word_score(self, a: _Item, b: _Item, shared: set, same_source: bool) -> float:
        if len(shared) < MIN_SHARED_HEADLINE_WORDS:
            return 0.0
        overlap = self._weight(shared) / max(min(self._weight(a.headline), self._weight(b.headline)), 1e-9)
        if not self.strict and (a.anchors & b.anchors) and (a.events & b.events):
            need = EVENT_MATCH
        elif len(shared) >= REWORD_SHARED_WORDS:
            need = REWORD_MATCH
        else:
            return 0.0
        if same_source:
            need = max(need, SAME_SOURCE_MATCH)
        return overlap if overlap >= need else 0.0


def importance(source_count: int, article_count: int, last_seen: datetime, now: datetime) -> float:
    hours = max((now - last_seen).total_seconds() / 3600.0, 0.0)
    return round((2.0 * math.log1p(source_count) + 0.5 * math.log1p(article_count)) * math.exp(-hours / 48.0), 4)


def _accepts(matches: int, size: int) -> bool:
    """A newcomer must match at least half of the topic's articles (at least one)."""
    return matches >= max(1, math.ceil(size * QUORUM_SHARE))


def _source_conflict(it: "_Item", mem: list["_Item"], matcher: "Matcher") -> bool:
    """Sources whose items must stay separate may appear only once in a topic."""
    return it.source_key in matcher.separate and any(m.art.source_id == it.art.source_id for m in mem)


def assign_topics(factory: sessionmaker[Session], now: datetime | None = None, rebuild: bool = False,
                  separate_sources: set[str] | None = None, dry_run: bool = False,
                  strict: bool = True, embed_model: str | None = None,
                  embed_threshold: float | None = None) -> TopicSummary:
    """Place new articles in topics.

    rebuild: regroup the last 7 days (old topic rows are kept, marked merged).
    dry_run: do everything in memory and roll back, to compare rules safely.
    embed_model / embed_threshold: use stored vectors from that model (optional meaning check).
    """
    now = now or datetime.now(timezone.utc)
    summary = TopicSummary()
    since = now - LOOKBACK
    s = factory()
    try:
        if rebuild:
            s.execute(update(models.Article).where(models.Article.published_at >= since)
                      .values(topic_id=None, topic_excluded=None))

        src_keys = {r.id: r.key for r in s.scalars(select(models.Source))}
        window = s.scalars(select(models.Article).where(models.Article.published_at >= since,
                                                        models.Article.processed_at.is_not(None))
                           .order_by(models.Article.published_at, models.Article.id)).all()
        bags = {a.id: article_terms(a.title, a.summary) for a in window}
        idf, default_idf = build_idf(list(bags.values()))
        ordinary = ordinary_words(window)
        heads = {a.id: headline_stems(a.title) for a in window}
        h_idf, h_default = build_idf([Counter(h) for h in heads.values()])
        use_emb = embed_model is not None and embed_threshold is not None
        matcher = Matcher(separate_sources, h_idf, h_default, strict=strict,
                          embed_threshold=embed_threshold if use_emb else None)
        items = {}
        for a in window:
            ev = event_words(a.title, a.summary, ordinary)
            items[a.id] = _Item(a, tfidf(bags[a.id], idf, default_idf), heads[a.id], ev,
                                anchor_words(a.title, ordinary) - ev, _utc(a.published_at),
                                src_keys.get(a.source_id, ""),
                                from_bytes(a.embedding) if use_emb and a.embedding_model == embed_model else None)

        members: dict[int, list[_Item]] = {}
        topics: dict[int, models.Topic] = {}
        for t in s.scalars(select(models.Topic).where(models.Topic.status == "active")):
            if _utc(t.last_seen) < now - OPEN_FOR:
                t.status = "dormant"
                summary.dormant += 1
            else:
                topics[t.id] = t
                members[t.id] = []
        for a in window:
            if a.topic_id in members:
                members[a.topic_id].append(items[a.id])

        touched: set[int] = set()
        for art in window:
            if art.topic_id is not None or art.topic_excluded:
                continue
            reason = exclusion_reason(art.title)
            if reason:
                art.topic_excluded = reason
                summary.skipped_shopping += 1
                summary.skipped_titles.append(art.title)
                log.info("Left out of topics (%s): %s", reason, art.title)
                continue
            it = items[art.id]
            target = None
            if art.duplicate_of_id and art.duplicate_of_id in items:
                root_topic = items[art.duplicate_of_id].art.topic_id
                if root_topic in members and not _source_conflict(it, members[root_topic], matcher):
                    target = root_topic
            if target is None:
                best, best_key = None, (0, 0.0)
                for tid, mem in members.items():
                    if _source_conflict(it, mem, matcher):
                        continue
                    scores = [matcher.score(it, m) for m in mem]
                    hits = [x for x in scores if x > 0]
                    if _accepts(len(hits), len(mem)):
                        key = (len(hits), max(hits))
                        if key > best_key:
                            best, best_key = tid, key
                target = best
            if target is None:
                t = models.Topic(title=art.title, category_id=art.primary_category_id,
                                 first_seen=it.when or now, last_seen=it.when or now, status="active")
                s.add(t)
                s.flush()
                topics[t.id], members[t.id] = t, []
                target = t.id
                summary.new_topics += 1
            art.topic_id = target
            members[target].append(it)
            touched.add(target)
            summary.assigned += 1

        summary.merged = _merge_topics(members, topics, matcher, touched)

        cat_scores = _category_scores(s, [i.art.id for tid in touched for i in members.get(tid, [])])
        for tid in touched:
            if members.get(tid):
                _refresh_topic(topics[tid], members[tid], cat_scores, now)
        for tid, mem in members.items():
            if tid not in touched and mem:
                t = topics[tid]
                t.importance = importance(t.source_count, t.article_count, _utc(t.last_seen), now)
        summary.emptied = _close_empty_topics(s)

        summary.placements = {a.id: a.topic_id for a in window if a.topic_id is not None}
        if dry_run:
            s.rollback()
        else:
            s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()

    log.info("Topics%s: %d articles assigned, %d new topics, %d merged, %d dormant, %d left out, %d emptied",
             " (dry run)" if dry_run else "", summary.assigned, summary.new_topics, summary.merged,
             summary.dormant, summary.skipped_shopping, summary.emptied)
    return summary


def _merge_topics(members: dict[int, list[_Item]], topics: dict, matcher: Matcher, touched: set[int]) -> int:
    """Merge open topics about the same development, judged on article pairs."""
    merged = 0
    changed = True
    while changed:
        changed = False
        ids = sorted((t for t in members if members[t]), key=lambda t: -len(members[t]))
        for i, big in enumerate(ids):
            if not members.get(big):
                continue
            for small in ids[i + 1:]:
                if not members.get(small) or (big not in touched and small not in touched):
                    continue
                # Every article of the smaller topic must be acceptable to the bigger one on its own
                # (same rule as joining), so a merge can never bypass the join rule.
                if any(_source_conflict(a, members[big], matcher) or
                       not _accepts(sum(1 for b in members[big] if matcher.score(a, b) > 0), len(members[big]))
                       for a in members[small]):
                    continue
                for it in members[small]:
                    it.art.topic_id = big
                members[big].extend(members[small])
                members[small] = []
                t = topics[small]
                t.status, t.article_count, t.source_count, t.importance = "merged", 0, 0, 0.0
                touched.add(big)
                touched.discard(small)
                merged += 1
                changed = True
    return merged


def _close_empty_topics(s: Session) -> int:
    """Active or dormant topics left with no articles (after a rebuild or merge) are marked merged."""
    s.flush()
    used = select(models.Article.topic_id).where(models.Article.topic_id.is_not(None)).distinct()
    empty = s.scalars(select(models.Topic).where(models.Topic.status.in_(("active", "dormant")),
                                                 models.Topic.id.not_in(used))).all()
    for t in empty:
        t.status, t.article_count, t.source_count, t.importance = "merged", 0, 0, 0.0
    # Recount dormant topics that lost some articles.
    counts = dict(s.execute(select(models.Article.topic_id, func.count()).where(models.Article.topic_id.is_not(None))
                            .group_by(models.Article.topic_id)).all())
    for t in s.scalars(select(models.Topic).where(models.Topic.status == "dormant")):
        if counts.get(t.id, 0) != t.article_count:
            arts = s.scalars(select(models.Article).where(models.Article.topic_id == t.id)).all()
            t.article_count = len(arts)
            t.source_count = len({a.source_id for a in arts})
    return len(empty)


def _category_scores(s: Session, ids: list[int]) -> dict[int, list[tuple[int, float]]]:
    out: dict[int, list[tuple[int, float]]] = {}
    for i in range(0, len(ids), 500):
        for aid, cid, sc in s.execute(select(models.ArticleCategory.article_id, models.ArticleCategory.category_id,
                                             models.ArticleCategory.score)
                                      .where(models.ArticleCategory.article_id.in_(ids[i:i + 500]))):
            out.setdefault(aid, []).append((cid, sc))
    return out


def _refresh_topic(t: models.Topic, mem: list[_Item], cat_scores: dict, now: datetime) -> None:
    arts = [i.art for i in mem]
    dates = [i.when for i in mem if i.when]
    t.article_count = len(arts)
    t.source_count = len({a.source_id for a in arts})
    if dates:
        t.first_seen, t.last_seen = min(dates), max(dates)
    t.category_id = topic_category(arts, cat_scores)
    t.title = best_title(mem)
    t.importance = importance(t.source_count, t.article_count, _utc(t.last_seen), now)
    if _utc(t.last_seen) < now - OPEN_FOR:
        t.status = "dormant"            # e.g. old stories regrouped by a rebuild


def topic_category(members: list[models.Article], cat_scores: dict) -> int | None:
    """Category with the most total keyword evidence across members; ties go to the most primaries."""
    total: Counter = Counter()
    primary: Counter = Counter(a.primary_category_id for a in members if a.primary_category_id)
    for a in members:
        for cid, sc in cat_scores.get(a.id, []):
            total[cid] += sc or 0.0
    cands = set(total) | set(primary)
    if not cands:
        return None
    return max(cands, key=lambda c: (total[c], primary[c], -c))


def best_title(mem: list[_Item]) -> str:
    """The headline most similar to the other members; live blogs and explainers only as a last resort."""
    plain = [i for i in mem if not LIVE_OR_ROUNDUP_RE.search(i.art.title) and not is_non_news(i.art.title)]
    pool = plain or mem
    far = datetime.max.replace(tzinfo=timezone.utc)
    return max(pool, key=lambda i: (i.art.duplicate_of_id is None,
                                    round(sum(cosine(i.vec, o.vec) for o in mem if o is not i), 3),
                                    -(i.when or far).timestamp())).art.title
