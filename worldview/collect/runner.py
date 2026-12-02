"""One collection cycle: fetch every active source, store new articles.

Downloads run in parallel (a few at a time, to spare RAM and the sites);
database writes happen one source at a time in the main thread.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from worldview.collect.fetcher import (Fetcher, FetchError, FetchResult, RobotsDisallowed,
                                       RobotsUnavailable)
from worldview.collect.normalise import (canonical_url, link_has_identifier, parse_tz, redact_identifiers,
                                         sha256, title_hash)
from worldview.collect.parsers import PARSERS, ParseError, RawItem
from worldview.config import Config
from worldview.config import Source as SourceConfig
from worldview.db import models
from worldview.db.session import session_scope
from worldview.utils.lock import HeavyJobLock

log = logging.getLogger(__name__)

TITLE_DUPLICATE_WINDOW = timedelta(days=3)
FAILURE_BACKOFF_AFTER = 5              # consecutive failures before slowing down
FAILURE_BACKOFF_PERIOD = timedelta(hours=6)


@dataclass
class SourceOutcome:
    key: str
    status: str                 # success | not_modified | failed | blocked | skipped
    found: int = 0
    new: int = 0
    duplicates: int = 0
    error: str | None = None
    seconds: float = 0.0


@dataclass
class CollectionSummary:
    started_at: datetime
    finished_at: datetime | None = None
    outcomes: list[SourceOutcome] = field(default_factory=list)

    @property
    def new_articles(self) -> int:
        return sum(o.new for o in self.outcomes)

    @property
    def failed(self) -> list[SourceOutcome]:
        return [o for o in self.outcomes if o.status in ("failed", "blocked")]


def _cap_items(items: list[RawItem], src: SourceConfig, tagger=None) -> list[RawItem]:  # noqa: ANN001
    """Apply the per-run cap. Large feeds (arXiv) keep their most relevant items."""
    if len(items) <= src.max_items:
        return items
    if src.rank_by_relevance and tagger is not None:
        ranked = sorted(items, key=lambda i: tagger.relevance(i.title, i.summary, src.categories or None),
                        reverse=True)
        return ranked[: src.max_items]
    return items[: src.max_items]


def _fetch_and_parse(fetcher: Fetcher, src: SourceConfig, etag: str | None,
                     last_modified: str | None, tagger=None) -> tuple[FetchResult, list[RawItem]]:  # noqa: ANN001
    if src.min_seconds_between_requests:
        time.sleep(src.min_seconds_between_requests)   # polite-use rules such as arXiv's
    result = fetcher.fetch(src.url, etag, last_modified)
    if result.not_modified:
        return result, []
    items = PARSERS[src.parser](result.body, result.final_url, parse_tz(src.timezone))
    return result, _cap_items(items, src, tagger)


def _store_items(s: Session, row: models.Source, src: SourceConfig, items: list[RawItem],
                 now: datetime) -> tuple[int, int]:
    """Insert new items. Returns (new, duplicates)."""
    prepared = []
    for item in items:
        item.title = redact_identifiers(item.title)
        item.summary = redact_identifiers(item.summary)
        canon = canonical_url(item.url)
        prepared.append((item, canon, sha256(canon), title_hash(item.title)))

    hashes = [p[2] for p in prepared]
    existing = set(s.scalars(select(models.Article.url_hash).where(models.Article.url_hash.in_(hashes))))
    new = dup = 0
    seen_in_batch: set[str] = set()
    for item, canon, uhash, thash in prepared:
        if uhash in existing or uhash in seen_in_batch:
            dup += 1
            continue
        seen_in_batch.add(uhash)

        published, estimated = item.published_at, bool(getattr(item, "estimated", False))
        if published is None:
            published, estimated = now, True            # keep the item, mark the date as ours
        elif published > now + timedelta(days=1):
            published, estimated = now, True            # obviously wrong future date

        # Same headline from another source within a few days: keep it (it is
        # corroboration), but link it to the first copy.
        same_title = s.scalar(
            select(models.Article.id)
            .where(models.Article.title_hash == thash,
                   models.Article.source_id != row.id,
                   models.Article.published_at >= published - TITLE_DUPLICATE_WINDOW)
            .order_by(models.Article.id).limit(1)
        )

        headline_only = src.licence == "headlines_only"
        s.add(models.Article(
            source_id=row.id,
            url=item.url,
            canonical_url=canon,
            url_hash=uhash,
            title=item.title,
            title_hash=thash,
            summary=None if headline_only else item.summary,
            content_access=(models.ContentAccess.headline if headline_only or not item.summary
                            else models.ContentAccess.snippet),
            language=item.language,
            author=item.author,
            published_at=published,
            published_at_estimated=estimated,
            collected_at=now,
            duplicate_of_id=same_title,
            link_has_identifier=link_has_identifier(item.url),
        ))
        new += 1
    return new, dup


def _in_backoff(row: models.Source, now: datetime) -> bool:
    if row.consecutive_failures < FAILURE_BACKOFF_AFTER or not row.last_fetched_at:
        return False
    last = row.last_fetched_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return now - last < FAILURE_BACKOFF_PERIOD


def collect(config: Config, factory: sessionmaker[Session], only: list[str] | None = None,
            fetcher: Fetcher | None = None, use_lock: bool = True) -> CollectionSummary:
    """Run one collection cycle over all active sources (or only the given keys)."""
    now = datetime.now(timezone.utc)
    summary = CollectionSummary(started_at=now)
    sources = [s for s in config.active_sources() if not only or s.key in only]
    if only:
        unknown = set(only) - {s.key for s in sources}
        if unknown:
            raise ValueError(f"unknown or inactive sources: {', '.join(sorted(unknown))}")

    coll = config.settings["collection"]
    own_fetcher = fetcher is None
    fetcher = fetcher or Fetcher(coll["user_agent"], coll["request_timeout_seconds"])
    lock = HeavyJobLock(config.data_dir / "locks", "collect") if use_lock else None
    if lock:
        lock.acquire()
    try:
        with factory() as s:
            rows = {r.key: (r.id, r.etag, r.last_modified, _in_backoff(r, now))
                    for r in s.scalars(select(models.Source))}

        to_fetch = []
        for src in sources:
            if src.key not in rows:
                summary.outcomes.append(SourceOutcome(src.key, "skipped", error="not in database; run init-db"))
                continue
            _id, etag, lm, backoff = rows[src.key]
            if backoff:
                summary.outcomes.append(SourceOutcome(src.key, "skipped", error="failing repeatedly; retry later"))
                continue
            to_fetch.append((src, etag, lm))

        from worldview.process.tagger import CategoryTagger
        tagger = CategoryTagger(config.categories)
        log.info("Collection started: %d sources", len(to_fetch))
        with ThreadPoolExecutor(max_workers=max(1, coll["max_parallel_requests"])) as pool:
            futures = {pool.submit(_fetch_and_parse, fetcher, src, etag, lm, tagger): (src, time.perf_counter())
                       for src, etag, lm in to_fetch}
            for fut in as_completed(futures):
                src, t0 = futures[fut]
                outcome = _record(factory, src, fut, now)
                outcome.seconds = round(time.perf_counter() - t0, 1)
                summary.outcomes.append(outcome)
    finally:
        if lock:
            lock.release()
        if own_fetcher:
            fetcher.close()

    summary.finished_at = datetime.now(timezone.utc)
    log.info("Collection finished: %d new articles, %d sources failed",
             summary.new_articles, len(summary.failed))
    return summary


def _record(factory: sessionmaker[Session], src: SourceConfig, fut, now: datetime) -> SourceOutcome:  # noqa: ANN001
    """Store one source's items and update its health, in its own transaction."""
    with session_scope(factory) as s:
        row = s.scalar(select(models.Source).where(models.Source.key == src.key))
        run = models.CollectionRun(source_id=row.id, started_at=now)
        row.last_fetched_at = now
        try:
            result, items = fut.result()
        except (RobotsDisallowed, RobotsUnavailable) as exc:
            outcome = SourceOutcome(src.key, "blocked", error=str(exc))
        except (FetchError, ParseError) as exc:
            outcome = SourceOutcome(src.key, "failed", error=str(exc))
        except Exception as exc:  # keep one bad source from stopping the run
            log.exception("Unexpected error collecting %s", src.key)
            outcome = SourceOutcome(src.key, "failed", error=f"{exc.__class__.__name__}: {exc}")
        else:
            new, dup = _store_items(s, row, src, items, now)
            outcome = SourceOutcome(src.key, "not_modified" if result.not_modified else "success",
                                    found=len(items), new=new, duplicates=dup)
            row.etag, row.last_modified = result.etag, result.last_modified

        if outcome.status in ("success", "not_modified"):
            row.consecutive_failures = 0
            row.last_success_at = now
            row.last_status = outcome.status if outcome.status == "not_modified" else f"ok: {outcome.new} new"
            run.status = models.RunStatus.success
        else:
            row.consecutive_failures += 1
            row.last_status = (outcome.error or outcome.status)[:250]
            run.status = models.RunStatus.failed
            log.warning("Source %s %s: %s", src.key, outcome.status, outcome.error)
        run.items_found, run.items_new, run.items_duplicate = outcome.found, outcome.new, outcome.duplicates
        run.error = outcome.error
        run.finished_at = datetime.now(timezone.utc)
        s.add(run)
    return outcome


def refresh_dates(config: Config, factory: sessionmaker[Session], keys: list[str],
                  fetcher: Fetcher | None = None) -> dict[str, str]:
    """Re-read sources in full and correct publication dates of stored articles.

    Matches on the article link and never deletes anything; articles that have
    dropped off the feed keep their current date.
    """
    coll = config.settings["collection"]
    own = fetcher is None
    fetcher = fetcher or Fetcher(coll["user_agent"], coll["request_timeout_seconds"])
    report: dict[str, str] = {}
    try:
        for key in keys:
            src = next((x for x in config.sources if x.key == key), None)
            if not src:
                report[key] = "unknown source"
                continue
            try:
                result = fetcher.fetch(src.url)          # no ETag: always the full feed
                items = PARSERS[src.parser](result.body, result.final_url, parse_tz(src.timezone))
            except (FetchError, ParseError) as exc:
                report[key] = f"not refreshed - {exc}"
                continue
            dates = {sha256(canonical_url(i.url)): i.published_at for i in items if i.published_at}
            fixed = 0
            with session_scope(factory) as s:
                stmt = (select(models.Article).join(models.Source)
                        .where(models.Source.key == key, models.Article.url_hash.in_(list(dates))))
                for art in s.scalars(stmt):
                    new = dates[art.url_hash]
                    old = art.published_at
                    if old is not None and old.tzinfo is None:
                        old = old.replace(tzinfo=timezone.utc)
                    if old != new or art.published_at_estimated:
                        art.published_at, art.published_at_estimated = new, False
                        fixed += 1
            report[key] = f"{len(items)} items in feed, {fixed} stored dates corrected"
    finally:
        if own:
            fetcher.close()
    return report
