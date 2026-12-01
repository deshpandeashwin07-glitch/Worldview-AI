"""Process newly collected articles: categories, countries, rewritten duplicates.

Runs after each collection. Only articles not yet processed are touched, so it
is cheap to run every hour. `reprocess=True` redoes everything (for example
after editing category keywords).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from worldview.config import Config
from worldview.db import models
from worldview.db.session import session_scope
from worldview.process.countries import find_countries
from worldview.process.dedupe import link_duplicates
from worldview.process.tagger import CategoryTagger

log = logging.getLogger(__name__)

BATCH_SIZE = 500


@dataclass
class ProcessSummary:
    processed: int = 0
    categorised: int = 0
    with_country: int = 0
    rewrites_found: int = 0


def process_articles(config: Config, factory: sessionmaker[Session], reprocess: bool = False) -> ProcessSummary:
    tagger = CategoryTagger(config.categories)
    source_cats = {s.key: s.categories for s in config.sources}
    source_default = {s.key: s.default_category for s in config.sources}
    summary = ProcessSummary()

    with session_scope(factory) as s:
        cat_ids = {c.key: c.id for c in s.scalars(select(models.Category))}
        country_ids = {c.code: c.id for c in s.scalars(select(models.Country))}
        src_keys = {r.id: r.key for r in s.scalars(select(models.Source))}
        if reprocess:
            s.execute(delete(models.ArticleCategory).where(models.ArticleCategory.method == "keyword"))
            s.execute(delete(models.ArticleCountry))
            s.execute(update(models.Article).values(processed_at=None, primary_category_id=None,
                                                    duplicate_of_id=None))

    new_ids: list[int] = []
    while True:
        with session_scope(factory) as s:
            batch = s.scalars(select(models.Article).where(models.Article.processed_at.is_(None))
                              .order_by(models.Article.id).limit(BATCH_SIZE)).all()
            if not batch:
                break
            now = datetime.now(timezone.utc)
            for art in batch:
                key = src_keys.get(art.source_id)
                _process_one(s, art, tagger, source_cats.get(key, []), source_default.get(key),
                             cat_ids, country_ids, summary)
                art.processed_at = now
                new_ids.append(art.id)
                summary.processed += 1

    with session_scope(factory) as s:
        summary.rewrites_found = link_duplicates(s, new_ids)
    log.info("Processed %d articles: %d categorised, %d with a country, %d duplicate links set",
             summary.processed, summary.categorised, summary.with_country, summary.rewrites_found)
    return summary


def _process_one(s: Session, art: models.Article, tagger: CategoryTagger, hints: list[str],
                 default_category: str | None, cat_ids: dict, country_ids: dict, summary: ProcessSummary) -> None:
    # Categories (horoscopes and similar are never intelligence: "Gemini" the star sign is not the AI model)
    from worldview.intel.text import NOT_INTELLIGENCE_RE
    tags = [] if NOT_INTELLIGENCE_RE.search(art.title or "") else tagger.tag(art.title, art.summary, hints)
    if not tags and NOT_INTELLIGENCE_RE.search(art.title or ""):
        default_category = None
    for t in tags:
        s.merge(models.ArticleCategory(article_id=art.id, category_id=cat_ids[t.key],
                                       score=t.score, method="keyword"))
    if tags:
        art.primary_category_id = cat_ids[tags[0].key]
        summary.categorised += 1
    elif default_category:
        s.merge(models.ArticleCategory(article_id=art.id, category_id=cat_ids[default_category],
                                       score=0.0, method="keyword"))   # "keyword" so --reprocess clears it
        art.primary_category_id = cat_ids[default_category]
        summary.categorised += 1

    # Countries
    found = find_countries(art.title, art.summary)
    for code, mentions in found.items():
        if code in country_ids:
            s.merge(models.ArticleCountry(article_id=art.id, country_id=country_ids[code], mentions=mentions))
    if found:
        summary.with_country += 1
