"""Read-only queries behind the dashboard. Plain Python results, no Streamlit, so they are tested directly.

Nothing here writes to the database.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from worldview.db import models
from worldview.publish import public_link

REPORT_LABEL = "REPORT (one source's words, not verified)"
LABELS = {"fact": "FACT", "claim": REPORT_LABEL, "assessment": "SYSTEM NOTE"}


def _utc(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class Overview:
    articles_total: int
    articles_24h: int
    sources_active: int
    sources_failing: int
    topics_active: int
    last_collection: datetime | None


def overview(s: Session, now: datetime | None = None) -> Overview:
    now = now or datetime.now(timezone.utc)
    A, S = models.Article, models.Source
    return Overview(
        articles_total=s.scalar(select(func.count()).select_from(A)) or 0,
        articles_24h=s.scalar(select(func.count()).select_from(A).where(A.collected_at >= now - timedelta(hours=24)))
        or 0,
        sources_active=s.scalar(select(func.count()).select_from(S).where(S.enabled)) or 0,
        sources_failing=s.scalar(select(func.count()).select_from(S).where(S.enabled, S.consecutive_failures >= 3))
        or 0,
        topics_active=s.scalar(select(func.count()).select_from(models.Topic)
                               .where(models.Topic.status == "active", models.Topic.category_id.is_not(None))) or 0,
        last_collection=_utc(s.scalar(select(func.max(models.CollectionRun.finished_at)))),
    )


def categories(s: Session) -> list[tuple[str, str]]:
    """(key, name) of the active categories, in config order."""
    return [(c.key, c.name) for c in s.scalars(select(models.Category).where(models.Category.active)
                                               .order_by(models.Category.id))]


@dataclass
class TopicRow:
    id: int
    title: str
    category: str | None
    source_count: int
    article_count: int
    importance: float
    first_seen: datetime | None
    last_seen: datetime | None
    has_brief: bool


def top_topics(s: Session, category_key: str | None = None, limit: int = 20, min_sources: int = 1,
               include_uncategorised: bool = False, search: str | None = None) -> list[TopicRow]:
    T = models.Topic
    names = {c.id: c.name for c in s.scalars(select(models.Category))}
    q = select(T).where(T.status == "active", T.source_count >= min_sources)
    if category_key:
        q = q.join(models.Category, models.Category.id == T.category_id).where(models.Category.key == category_key)
    elif not include_uncategorised:
        q = q.where(T.category_id.is_not(None))
    if search:
        q = q.where(T.title.ilike(f"%{search.strip()}%"))
    rows = s.scalars(q.order_by(T.importance.desc(), T.id).limit(limit)).all()
    briefed = set(s.scalars(select(models.Assessment.topic_id)
                            .where(models.Assessment.topic_id.in_([t.id for t in rows])))) if rows else set()
    return [TopicRow(t.id, t.title, names.get(t.category_id), t.source_count, t.article_count, t.importance,
                     _utc(t.first_seen), _utc(t.last_seen), t.id in briefed) for t in rows]


@dataclass
class ArticleRow:
    id: int
    title: str
    source: str
    published_at: datetime | None
    date_estimated: bool
    link: str | None          # None when the link contains personal data and must not be shown


@dataclass
class Brief:
    headline: str
    when: str | None
    where: str | None
    statements: list[tuple[str, str, str | None]] = field(default_factory=list)   # (label, text, source)
    stale: bool = False


@dataclass
class TopicDetail:
    topic: TopicRow
    articles: list[ArticleRow]
    brief: Brief | None


def topic_detail(s: Session, topic_id: int, complete_keys: set[str] | None = None,
                 newsletter_keys: set[str] | None = None) -> TopicDetail | None:
    from worldview.intel.assess import _fingerprint, feed_settings

    t = s.get(models.Topic, topic_id)
    if t is None:
        return None
    names = {r.id: r.name for r in s.scalars(select(models.Source))}
    cat = s.get(models.Category, t.category_id) if t.category_id else None
    arts = s.scalars(select(models.Article).where(models.Article.topic_id == topic_id)
                     .order_by(models.Article.published_at, models.Article.id)).all()
    a = s.scalar(select(models.Assessment).where(models.Assessment.topic_id == topic_id)
                 .order_by(models.Assessment.id.desc()).limit(1))
    row = TopicRow(t.id, t.title, cat.name if cat else None, t.source_count, t.article_count, t.importance,
                   _utc(t.first_seen), _utc(t.last_seen), a is not None)
    articles = [ArticleRow(x.id, x.title, names.get(x.source_id, "?"), _utc(x.published_at),
                           bool(x.published_at_estimated), public_link(x)) for x in arts]
    brief = None
    if a is not None:
        cs, ns = feed_settings(s, complete_keys, newsletter_keys)
        stale = t.status != "active" or t.source_count < 2 or a.based_on != _fingerprint(arts, cs, ns)
        sts = []
        for st in a.statements:
            label = st.label.value if hasattr(st.label, "value") else st.label
            sts.append((LABELS.get(label, label.upper()), st.text, None if label == "assessment" else st.attributed_to))
        brief = Brief(a.headline, a.when_happened, a.where_happened, sts, stale)
    return TopicDetail(row, articles, brief)


@dataclass
class TrendRow:
    term: str
    count: int
    baseline: float | None
    score: float | None


@dataclass
class Trends:
    day: date
    ready: bool
    full_days: int
    needed_days: int
    rows: list[TrendRow]


def trends(s: Session, term_type: str = "keyword", day: date | None = None, limit: int = 20) -> Trends:
    from worldview.intel.trends import BASELINE_DAYS, baseline_status, latest_full_day, rising
    day = day or latest_full_day(s=s)
    status = baseline_status(s, day)
    pts = rising(s, day, term_type, limit, min_count=3 if term_type == "keyword" else 1,
                 by="score" if status.ready else "count")
    return Trends(day, status.ready, status.full_days, BASELINE_DAYS,
                  [TrendRow(p.term, p.count, p.baseline, p.score) for p in pts])


def category_counts(s: Session, days: int = 7, now: datetime | None = None) -> list[tuple[str, int]]:
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    A = models.Article
    rows = s.execute(select(models.Category.name, func.count())
                     .join(models.ArticleCategory, models.ArticleCategory.category_id == models.Category.id)
                     .join(A, A.id == models.ArticleCategory.article_id)
                     .where(A.published_at >= since, A.duplicate_of_id.is_(None))
                     .group_by(models.Category.name).order_by(func.count().desc())).all()
    return [(n, c) for n, c in rows]


def daily_counts(s: Session, days: int = 14, now: datetime | None = None) -> list[tuple[date, int]]:
    """Articles collected per UTC day (publication date), oldest first, zero-filled."""
    now = now or datetime.now(timezone.utc)
    first = (now - timedelta(days=days - 1)).date()
    A = models.Article
    day_col = func.date(A.published_at)
    got = {str(d): n for d, n in s.execute(
        select(day_col, func.count()).where(A.published_at >= datetime.combine(first, datetime.min.time(),
                                                                               tzinfo=timezone.utc))
        .group_by(day_col)).all()}
    return [(first + timedelta(days=i), got.get(str(first + timedelta(days=i)), 0)) for i in range(days)]


def latest_articles(s: Session, limit: int = 50, category_key: str | None = None,
                    search: str | None = None) -> list[ArticleRow]:
    A = models.Article
    names = {r.id: r.name for r in s.scalars(select(models.Source))}
    q = select(A).where(A.duplicate_of_id.is_(None))
    if category_key:
        q = (q.join(models.ArticleCategory, models.ArticleCategory.article_id == A.id)
             .join(models.Category, models.Category.id == models.ArticleCategory.category_id)
             .where(models.Category.key == category_key))
    if search:
        q = q.where(A.title.ilike(f"%{search.strip()}%"))
    rows = s.scalars(q.order_by(A.published_at.desc(), A.id.desc()).limit(limit)).all()
    return [ArticleRow(x.id, x.title, names.get(x.source_id, "?"), _utc(x.published_at),
                       bool(x.published_at_estimated), public_link(x)) for x in rows]


@dataclass
class SourceRow:
    key: str
    name: str
    enabled: bool
    licence: str
    articles: int
    failures: int
    last_success: datetime | None
    last_status: str | None


def source_health(s: Session) -> list[SourceRow]:
    counts = dict(s.execute(select(models.Article.source_id, func.count()).group_by(models.Article.source_id)).all())
    return [SourceRow(r.key, r.name, r.enabled, r.licence, counts.get(r.id, 0), r.consecutive_failures,
                      _utc(r.last_success_at), r.last_status)
            for r in s.scalars(select(models.Source).order_by(models.Source.consecutive_failures.desc(),
                                                              models.Source.key))]
