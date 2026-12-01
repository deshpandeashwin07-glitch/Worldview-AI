"""Daily trend counts and "what is rising" without AI.

For each day we count, per term, how many DIFFERENT sources mentioned it, so a
single busy feed cannot create a trend. Copies of one story from different
sources do count: several outlets covering it is exactly the signal. Terms are headline words and word
pairs, categories and countries. Each day is compared with the average of the
7 days before it:

    score = (today - baseline) / sqrt(baseline + 1)

A score above about 2 means noticeably more coverage than usual.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models
from worldview.db.session import session_scope
from worldview.intel.text import bigrams, words

BASELINE_DAYS = 7
MIN_SOURCES = 2          # a term must appear in at least 2 sources that day to be stored


def trend_score(count: float, baseline: float) -> float:
    return round((count - baseline) / math.sqrt(baseline + 1.0), 3)


def compute_trends(factory: sessionmaker[Session], days: int = 14, today: date | None = None) -> int:
    """Recompute TrendPoints for the last `days` days. Returns rows written."""
    today = today or datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first - timedelta(days=BASELINE_DAYS), time.min, tzinfo=timezone.utc)

    # sources[(term, type)][day] = set of source ids
    sources: dict[tuple[str, str], dict[date, set[int]]] = defaultdict(lambda: defaultdict(set))
    with factory() as s:
        cat_names = {c.id: c.name for c in s.scalars(select(models.Category))}
        country_names = {c.id: c.name for c in s.scalars(select(models.Country))}
        arts = s.execute(select(models.Article.id, models.Article.source_id, models.Article.title,
                                models.Article.published_at)
                         .where(models.Article.published_at >= start)).all()
        cats = defaultdict(list)
        for aid, cid in s.execute(select(models.ArticleCategory.article_id, models.ArticleCategory.category_id)):
            cats[aid].append(cid)
        ctry = defaultdict(list)
        for aid, cid in s.execute(select(models.ArticleCountry.article_id, models.ArticleCountry.country_id)):
            ctry[aid].append(cid)

    for aid, src, title, published in arts:
        if published is None:
            continue
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        d = published.astimezone(timezone.utc).date()
        if d > today:
            continue
        ws = words(title)
        for term in set(ws) | set(bigrams(ws)):
            sources[(term, "keyword")][d].add(src)
        for cid in cats.get(aid, []):
            sources[(cat_names[cid], "category")][d].add(src)
        for cid in ctry.get(aid, []):
            sources[(country_names[cid], "country")][d].add(src)

    rows = []
    for (term, ttype), per_day in sources.items():
        for i in range(days):
            d = first + timedelta(days=i)
            n = len(per_day.get(d, ()))
            if n < MIN_SOURCES and ttype == "keyword":
                continue
            if n == 0:
                continue
            prior = [len(per_day.get(d - timedelta(days=k), ())) for k in range(1, BASELINE_DAYS + 1)]
            base = sum(prior) / BASELINE_DAYS
            rows.append(models.TrendPoint(term=term[:256], term_type=ttype, day=d, count=n,
                                          baseline=round(base, 3), score=trend_score(n, base)))

    with session_scope(factory) as s:
        s.execute(delete(models.TrendPoint).where(models.TrendPoint.day >= first,
                                                  models.TrendPoint.day <= today))
        s.add_all(rows)
    return len(rows)


def rising(s: Session, day: date, term_type: str = "keyword", limit: int = 15,
           min_count: int = 3) -> list[models.TrendPoint]:
    """Terms with the most unusual coverage on `day`."""
    return list(s.scalars(select(models.TrendPoint)
                          .where(models.TrendPoint.day == day, models.TrendPoint.term_type == term_type,
                                 models.TrendPoint.count >= min_count)
                          .order_by(models.TrendPoint.score.desc(), models.TrendPoint.count.desc())
                          .limit(limit)))
