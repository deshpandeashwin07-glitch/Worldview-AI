"""Group related articles from different sources into topics, without AI.

A topic is one development (for example "MegaBank data breach") followed across
sources and days. Each new article is compared with the open topics using word
overlap weighted by rarity (TF-IDF cosine). It joins the closest topic when the
match is strong enough and shares at least two headline words, one of which
is an ordinary word rather than a name (so "Apple fined by EU" and "Apple adds
games" stay apart); otherwise it starts a new topic. Duplicate copies always join their original's topic.

Topics that see no new article for 3 days become dormant and are not joined
again; a later story on the same subject starts a fresh topic, which the
relations step can connect later.

Importance favours many independent sources and recent activity, so one busy
feed cannot make a topic look big.
"""

from __future__ import annotations

import logging
import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models
from worldview.db.session import session_scope
from worldview.intel.text import article_terms, build_idf, cosine, event_words, tfidf, words

log = logging.getLogger(__name__)

MATCH_THRESHOLD = 0.25          # tuned on headline-length text; checked on the laptop
MIN_SHARED_HEADLINE_WORDS = 2
OPEN_FOR = timedelta(days=3)
LOOKBACK = timedelta(days=7)


@dataclass
class TopicSummary:
    assigned: int = 0
    new_topics: int = 0
    dormant: int = 0


def _utc(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


class _OpenTopic:
    def __init__(self, topic: models.Topic):
        self.topic = topic
        self.bag: Counter = Counter()
        self.headline_words: Counter = Counter()
        self.event_words: Counter = Counter()
        self.members: list[models.Article] = []

    def add(self, art: models.Article, bag: Counter) -> None:
        self.bag.update(bag)
        self.headline_words.update(set(words(art.title)))
        self.event_words.update(event_words(art.title, art.summary))
        self.members.append(art)


def importance(source_count: int, article_count: int, last_seen: datetime, now: datetime) -> float:
    hours = max((now - last_seen).total_seconds() / 3600.0, 0.0)
    return round((2.0 * math.log1p(source_count) + 0.5 * math.log1p(article_count)) * math.exp(-hours / 48.0), 4)


def assign_topics(factory: sessionmaker[Session], now: datetime | None = None,
                  rebuild: bool = False) -> TopicSummary:
    now = now or datetime.now(timezone.utc)
    summary = TopicSummary()
    with session_scope(factory) as s:
        if rebuild:
            s.execute(update(models.Article).values(topic_id=None))
            s.execute(update(models.Topic).values(status="merged", article_count=0, source_count=0, importance=0.0))

        since = now - LOOKBACK
        window = s.scalars(select(models.Article).where(models.Article.published_at >= since,
                                                        models.Article.processed_at.is_not(None))
                           .order_by(models.Article.published_at, models.Article.id)).all()
        bags = {a.id: article_terms(a.title, a.summary) for a in window}
        idf, default_idf = build_idf(list(bags.values()))

        # Open topics, rebuilt from their members in the window.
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
            target: _OpenTopic | None = None
            if art.duplicate_of_id and by_id.get(art.duplicate_of_id) is not None:
                root = by_id[art.duplicate_of_id]
                target = open_topics.get(root.topic_id) if root.topic_id else None
            if target is None:
                vec = tfidf(bags[art.id], idf, default_idf)
                hw = set(words(art.title))
                ew = event_words(art.title, art.summary)
                best, best_score = None, 0.0
                for tid, ot in open_topics.items():
                    shared = sum(1 for w in hw if ot.headline_words.get(w))
                    if shared < MIN_SHARED_HEADLINE_WORDS or not any(ot.event_words.get(w) for w in ew):
                        continue
                    score = cosine(vec, vectors[tid])
                    if score > best_score:
                        best, best_score = ot, score
                if best is not None and best_score >= MATCH_THRESHOLD:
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

        for tid in touched:
            _refresh_topic(open_topics[tid], now)
        # Keep importance current for every open topic (it decays with time).
        for tid, ot in open_topics.items():
            if tid not in touched and ot.members:
                ot.topic.importance = importance(ot.topic.source_count, ot.topic.article_count,
                                                 _utc(ot.topic.last_seen), now)

    log.info("Topics: %d articles assigned, %d new topics, %d went dormant",
             summary.assigned, summary.new_topics, summary.dormant)
    return summary


def _refresh_topic(ot: _OpenTopic, now: datetime) -> None:
    t, members = ot.topic, ot.members
    dates = [_utc(a.published_at) for a in members if a.published_at]
    t.article_count = len(members)
    t.source_count = len({a.source_id for a in members})
    if dates:
        t.first_seen, t.last_seen = min(dates), max(dates)
    cats = Counter(a.primary_category_id for a in members if a.primary_category_id)
    t.category_id = cats.most_common(1)[0][0] if cats else None
    # Title: the original (non-duplicate) article seen by most sources' wording, else the earliest.
    originals = [a for a in members if a.duplicate_of_id is None] or members
    t.title = min(originals, key=lambda a: (_utc(a.published_at) or now, a.id)).title
    t.importance = importance(t.source_count, t.article_count, _utc(t.last_seen), now)
