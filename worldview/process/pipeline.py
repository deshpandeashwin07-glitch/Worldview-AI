"""Process newly collected articles: categories, countries, rewritten duplicates.

Runs after each collection. Only articles not yet processed are touched, so it
is cheap to run every hour. `reprocess=True` redoes everything (for example
after editing category keywords).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from worldview.config import Config
from worldview.db import models
from worldview.db.session import session_scope
from worldview.process.countries import find_countries
from worldview.process.dedupe import is_rewrite, tokens
from worldview.process.tagger import CategoryTagger

log = logging.getLogger(__name__)

BATCH_SIZE = 500
DUPLICATE_WINDOW = timedelta(days=3)


@dataclass
class ProcessSummary:
    processed: int = 0
    categorised: int = 0
    with_country: int = 0
    rewrites_found: int = 0


def _aware(dt: datetime | None) -> datetime | None:
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def process_articles(config: Config, factory: sessionmaker[Session], reprocess: bool = False) -> ProcessSummary:
    tagger = CategoryTagger(config.categories)
    source_cats = {s.key: s.categories for s in config.sources}
    summary = ProcessSummary()

    with session_scope(factory) as s:
        cat_ids = {c.key: c.id for c in s.scalars(select(models.Category))}
        country_ids = {c.code: c.id for c in s.scalars(select(models.Country))}
        src_keys = {r.id: r.key for r in s.scalars(select(models.Source))}
        if reprocess:
            s.execute(delete(models.ArticleCategory).where(models.ArticleCategory.method == "keyword"))
            s.execute(delete(models.ArticleCountry))
            s.execute(update(models.Article).values(processed_at=None, primary_category_id=None))

    while True:
        with session_scope(factory) as s:
            batch = s.scalars(select(models.Article).where(models.Article.processed_at.is_(None))
                              .order_by(models.Article.id).limit(BATCH_SIZE)).all()
            if not batch:
                break
            now = datetime.now(timezone.utc)
            earliest = min(_aware(a.published_at) or now for a in batch) - DUPLICATE_WINDOW
            # Recent headlines from all sources, for rewrite detection.
            recent = [(r.id, r.source_id, tokens(r.title), r.duplicate_of_id)
                      for r in s.execute(select(models.Article.id, models.Article.source_id,
                                                models.Article.title, models.Article.duplicate_of_id)
                                         .where(models.Article.published_at >= earliest)
                                         .order_by(models.Article.id))]
            for art in batch:
                _process_one(s, art, tagger, source_cats.get(src_keys.get(art.source_id), []),
                             cat_ids, country_ids, recent, summary)
                art.processed_at = now
                summary.processed += 1
    log.info("Processed %d articles: %d categorised, %d with a country, %d rewrites linked",
             summary.processed, summary.categorised, summary.with_country, summary.rewrites_found)
    return summary


def _process_one(s: Session, art: models.Article, tagger: CategoryTagger, hints: list[str],
                 cat_ids: dict, country_ids: dict, recent: list, summary: ProcessSummary) -> None:
    # Categories
    tags = tagger.tag(art.title, art.summary, hints)
    for t in tags:
        s.merge(models.ArticleCategory(article_id=art.id, category_id=cat_ids[t.key],
                                       score=t.score, method="keyword"))
    if tags:
        art.primary_category_id = cat_ids[tags[0].key]
        summary.categorised += 1

    # Countries
    found = find_countries(art.title, art.summary)
    for code, mentions in found.items():
        if code in country_ids:
            s.merge(models.ArticleCountry(article_id=art.id, country_id=country_ids[code], mentions=mentions))
    if found:
        summary.with_country += 1

    # Rewritten duplicates: an earlier article from another source with nearly the same headline.
    if art.duplicate_of_id is None:
        mine = tokens(art.title)
        for other_id, other_src, other_tokens, other_dup in recent:
            if other_id >= art.id:
                break
            if other_src != art.source_id and is_rewrite(mine, other_tokens):
                art.duplicate_of_id = other_dup or other_id   # point at the original copy
                summary.rewrites_found += 1
                break
