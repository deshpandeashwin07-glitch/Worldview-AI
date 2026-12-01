"""Group related articles from different sources into topics, without AI.

A topic is one development (for example "MegaBank data breach") followed across
sources and days. Each new article is compared with the open topics using word
overlap weighted by rarity (TF-IDF cosine). It joins the closest topic when:

- the match is strong enough, and
- it shares at least two headline words with the topic, one of which says what
  happened (an event word such as "shuts", "fined", "cyberattack"), not only
  who. So "Apple fined by EU" and "Apple adds games" stay apart.

A very close match that shares four or more headline words may join without an
event word. Duplicate copies always join their original's topic.

After placing articles, open topics that turn out to be the same development
are merged, but only when EVERY article of the smaller topic matches the
larger one, so two stories cannot be chained together through one article.

Not placed in topics: shopping round-ups and buying guides ("55 best deals").
Regulator boilerplate ("Adjudication Order in the matter of") is ignored when
comparing, so unrelated SEBI orders are not grouped.

Topics with no new article for 3 days become dormant. Importance favours the
number of independent sources and recent activity.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models
from worldview.db.session import session_scope
from worldview.intel.text import (LIVE_OR_ROUNDUP_RE, article_terms, build_idf, cosine, event_words,
                                  headline_stems, is_not_intelligence, tfidf)
from worldview.process.dedupe import is_non_news

log = logging.getLogger(__name__)

MATCH_THRESHOLD = 0.25
MIN_SHARED_HEADLINE_WORDS = 2
STRONG_MATCH = 0.40              # match without an event word needs this ...
STRONG_SHARED_WORDS = 4          # ... and this many shared headline words
RELAXED_MATCH = 0.18            # with an event word AND this many shared headline words,
RELAXED_SHARED_WORDS = 4        # a lower similarity is enough (long headlines dilute the score)
MERGE_THRESHOLD = 0.30           # topic-to-topic similarity for a merge
MERGE_MEMBER_MIN = 0.15          # every member of the smaller topic must match the larger at least this much
MERGE_GAP = timedelta(hours=36)  # topics must overlap or be this close in time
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


def _utc(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class _OpenTopic:
    def __init__(self, topic: models.Topic):
        self.topic = topic
        self.bag: Counter = Counter()
        self.headline: Counter = Counter()
        self.events: Counter = Counter()
        self.members: list[models.Article] = []

    def add(self, art: models.Article, bag: Counter) -> None:
        self.bag.update(bag)
        self.headline.update(headline_stems(art.title))
        self.events.update(event_words(art.title, art.summary))
        self.members.append(art)

    def span(self) -> tuple[datetime, datetime]:
        ds = [_utc(a.published_at) for a in self.members if a.published_at]
        return (min(ds), max(ds)) if ds else (_utc(self.topic.first_seen), _utc(self.topic.last_seen))


def importance(source_count: int, article_count: int, last_seen: datetime, now: datetime) -> float:
    hours = max((now - last_seen).total_seconds() / 3600.0, 0.0)
    return round((2.0 * math.log1p(source_count) + 0.5 * math.log1p(article_count)) * math.exp(-hours / 48.0), 4)


def _can_join(hw: set[str], ew: set[str], ot: _OpenTopic, score: float) -> bool:
    shared = sum(1 for w in hw if ot.headline.get(w))
    if shared < MIN_SHARED_HEADLINE_WORDS:
        return False
    has_event = any(ot.events.get(w) for w in ew)
    if has_event and (score >= MATCH_THRESHOLD or (shared >= RELAXED_SHARED_WORDS and score >= RELAXED_MATCH)):
        return True
    return score >= STRONG_MATCH and shared >= STRONG_SHARED_WORDS


def assign_topics(factory: sessionmaker[Session], now: datetime | None = None,
                  rebuild: bool = False) -> TopicSummary:
    """Place new articles in topics. `rebuild` regroups the last 7 days only."""
    now = now or datetime.now(timezone.utc)
    summary = TopicSummary()
    since = now - LOOKBACK
    with session_scope(factory) as s:
        if rebuild:
            ids = select(models.Article.topic_id).where(models.Article.published_at >= since,
                                                        models.Article.topic_id.is_not(None))
            s.execute(update(models.Topic).where(models.Topic.id.in_(ids), models.Topic.status == "active")
                      .values(status="merged"))
            s.execute(update(models.Article).where(models.Article.published_at >= since)
                      .values(topic_id=None))

        window = s.scalars(select(models.Article).where(models.Article.published_at >= since,
                                                        models.Article.processed_at.is_not(None))
                           .order_by(models.Article.published_at, models.Article.id)).all()
        bags = {a.id: article_terms(a.title, a.summary) for a in window}
        idf, default_idf = build_idf(list(bags.values()))

        open_topics: dict[int, _OpenTopic] = {}
        for t in s.scalars(select(models.Topic).where(models.Topic.status == "active")):
            if _utc(t.last_seen) < now - OPEN_FOR:
                t.status = "dormant"
                summary.dormant += 1
            else:
                open_topics[t.id] = _OpenTopic(t)
        for a in window:
            if a.topic_id in open_topics:
                open_topics[a.topic_id].add(a, bags[a.id])
        vectors = {tid: tfidf(ot.bag, idf, default_idf) for tid, ot in open_topics.items()}

        by_id = {a.id: a for a in window}
        touched: set[int] = set()
        for art in window:
            if art.topic_id is not None:
                continue
            if is_not_intelligence(art.title):
                summary.skipped_shopping += 1
                summary.skipped_titles.append(art.title)
                log.info("Left out of topics (shopping/horoscope): %s", art.title)
                continue
            target: _OpenTopic | None = None
            if art.duplicate_of_id and by_id.get(art.duplicate_of_id) is not None:
                root = by_id[art.duplicate_of_id]
                target = open_topics.get(root.topic_id) if root.topic_id else None
            if target is None:
                vec = tfidf(bags[art.id], idf, default_idf)
                hw, ew = headline_stems(art.title), event_words(art.title, art.summary)
                best, best_score = None, 0.0
                for tid, ot in open_topics.items():
                    score = cosine(vec, vectors[tid])
                    if score > best_score and _can_join(hw, ew, ot, score):
                        best, best_score = ot, score
                target = best
            if target is None:
                t = models.Topic(title=art.title, category_id=art.primary_category_id,
                                 first_seen=_utc(art.published_at) or now,
                                 last_seen=_utc(art.published_at) or now, status="active")
                s.add(t)
                s.flush()
                target = _OpenTopic(t)
                open_topics[t.id] = target
                summary.new_topics += 1
            art.topic_id = target.topic.id
            target.add(art, bags[art.id])
            vectors[target.topic.id] = tfidf(target.bag, idf, default_idf)
            touched.add(target.topic.id)
            summary.assigned += 1

        summary.merged = _merge_topics(open_topics, vectors, bags, idf, default_idf, touched)
        member_ids = [a.id for tid in touched if tid in open_topics for a in open_topics[tid].members]
        cat_scores: dict[int, list[tuple[int, float]]] = {}
        for i in range(0, len(member_ids), 500):
            for aid, cid, sc in s.execute(select(models.ArticleCategory.article_id, models.ArticleCategory.category_id,
                                                 models.ArticleCategory.score)
                                          .where(models.ArticleCategory.article_id.in_(member_ids[i:i + 500]))):
                cat_scores.setdefault(aid, []).append((cid, sc))
        for tid in touched:
            if tid in open_topics:
                _refresh_topic(open_topics[tid], vectors[tid], bags, idf, default_idf, now, cat_scores)
        for tid, ot in open_topics.items():
            if tid not in touched and ot.members:
                ot.topic.importance = importance(ot.topic.source_count, ot.topic.article_count,
                                                 _utc(ot.topic.last_seen), now)

    log.info("Topics: %d articles assigned, %d new topics, %d merged, %d dormant, %d shopping skipped",
             summary.assigned, summary.new_topics, summary.merged, summary.dormant, summary.skipped_shopping)
    return summary


def _merge_topics(open_topics: dict[int, _OpenTopic], vectors: dict, bags: dict, idf: dict,
                  default_idf: float, touched: set[int]) -> int:
    """Merge open topics about the same development. Checked against whole topics."""
    merged = 0
    changed = True
    while changed:
        changed = False
        ids = sorted((tid for tid, ot in open_topics.items() if ot.members),
                     key=lambda t: -len(open_topics[t].members))
        for i, big_id in enumerate(ids):
            big = open_topics.get(big_id)
            if big is None or not big.members:
                continue
            b_start, b_end = big.span()
            for small_id in ids[i + 1:]:
                small = open_topics.get(small_id)
                if small is None or not small.members or (big_id not in touched and small_id not in touched):
                    continue
                s_start, s_end = small.span()
                if s_start - b_end > MERGE_GAP or b_start - s_end > MERGE_GAP:
                    continue
                shared = sum(1 for w in small.headline if big.headline.get(w))
                topic_sim = cosine(vectors[big_id], vectors[small_id])
                has_event = any(big.events.get(w) for w in small.events)
                ok = (has_event and shared >= MIN_SHARED_HEADLINE_WORDS and
                      (topic_sim >= MERGE_THRESHOLD or (shared >= RELAXED_SHARED_WORDS and topic_sim >= RELAXED_MATCH))) \
                    or (topic_sim >= STRONG_MATCH and shared >= STRONG_SHARED_WORDS)
                if not ok:
                    log.debug("No merge %d<-%d: similarity %.3f, %d shared words, event word %s",
                              big_id, small_id, topic_sim, shared, has_event)
                    continue
                if any(cosine(tfidf(bags[a.id], idf, default_idf), vectors[big_id]) < MERGE_MEMBER_MIN
                       for a in small.members):
                    continue
                for a in small.members:
                    a.topic_id = big_id
                    big.add(a, bags[a.id])
                small.members = []
                small.topic.status = "merged"
                small.topic.article_count = small.topic.source_count = 0
                small.topic.importance = 0.0
                vectors[big_id] = tfidf(big.bag, idf, default_idf)
                touched.add(big_id)
                touched.discard(small_id)
                merged += 1
                changed = True
    return merged


def _refresh_topic(ot: _OpenTopic, vec: dict, bags: dict, idf: dict, default_idf: float, now: datetime,
                   cat_scores: dict | None = None) -> None:
    t, members = ot.topic, ot.members
    if not members:
        return
    dates = [_utc(a.published_at) for a in members if a.published_at]
    t.article_count = len(members)
    t.source_count = len({a.source_id for a in members})
    if dates:
        t.first_seen, t.last_seen = min(dates), max(dates)
    t.category_id = topic_category(members, cat_scores or {})
    t.title = best_title(members, vec, bags, idf, default_idf)
    t.importance = importance(t.source_count, t.article_count, _utc(t.last_seen), now)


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


def best_title(members: list[models.Article], vec: dict, bags: dict, idf: dict, default_idf: float) -> str:
    """The headline closest to the topic as a whole; live blogs, explainers and round-ups only as a last resort."""
    plain = [a for a in members if a.duplicate_of_id is None
             and not LIVE_OR_ROUNDUP_RE.search(a.title) and not is_non_news(a.title)]
    pool = plain or members
    return max(pool, key=lambda a: (round(cosine(tfidf(bags[a.id], idf, default_idf), vec), 3),
                                    -(_utc(a.published_at) or datetime.max.replace(tzinfo=timezone.utc)).timestamp())
               ).title
