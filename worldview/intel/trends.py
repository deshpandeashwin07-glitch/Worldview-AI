"""Daily trend counts and "what is rising" without AI.

For each day we count, per term, how many DIFFERENT sources mentioned it, so a
single busy feed cannot create a trend. Copies of one story from different
sources do count: several outlets covering it is exactly the signal. Terms are
headline words and word pairs, categories and countries. Shopping round-ups are
left out.

Each day is compared with the 7 days before it. Each earlier day's count is
scaled by how many sources were actually collected that day compared with
today, so an outage or a newly added feed does not look like a trend:

    score = (today - baseline) / sqrt(baseline + 1)

Scores mean little until there are 7 full days of regular collection before
the day being scored; `baseline_status` reports that, and the CLI shows
"building baseline" until then.

Rows are updated in place (never deleted), so re-running is safe.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models
from worldview.db.session import session_scope
from worldview.intel.text import bigrams, is_not_intelligence, words
from worldview.process.countries import ALIASES

BASELINE_DAYS = 7
BASELINE_SEARCH_DAYS = 21  # look back this far for the 7 most recent days with regular collection,
                           # so days the laptop is off (e.g. Sundays) are skipped, not counted as zero
MIN_SOURCES = 2          # a keyword must appear in at least 2 sources that day to be stored

MONTHS = set("""january february march april may june july august september october november december
jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday
weekend tonight yesterday tomorrow""".split())
HEADLINE_VERBS = set("""faces face asks ask says say tells told hits hit gets takes makes calls warns slams urges seeks
plans gives wants backs eyes vows sees shows finds found reveals reveal amid set sets could""".split())
AMBIGUOUS = {"un", "us", "it", "ai", "live", "video", "watch", "photos", "opinion", "you", "your", "against",
             "open", "history", "cyber", "first", "big", "best", "inside", "agents", "challenge", "visit",
             "government", "security", "new", "data", "people", "year", "years"}
COUNTRY_WORDS = {a.lower() for names in ALIASES.values() for a in names}


def keyword_terms(title: str) -> set[str]:
    ws = [w for w in words(title) if not any(ch.isdigit() for ch in w) and w not in MONTHS]
    uni = {w for w in ws if w not in HEADLINE_VERBS and w not in AMBIGUOUS and w not in COUNTRY_WORDS}
    bi = {b for b in bigrams(ws) if b not in COUNTRY_WORDS
          and not all(p in HEADLINE_VERBS | AMBIGUOUS for p in b.split())}
    return uni | bi


def trend_score(count: float, baseline: float) -> float:
    return round((count - baseline) / math.sqrt(baseline + 1.0), 3)


@dataclass
class BaselineStatus:
    full_days: int          # days with collection runs before the scored day (within the last 7)
    ready: bool


MIN_HOURS_FOR_FULL_DAY = 8      # collection ran in at least this many different hours of the day
                                # (a laptop that is on for a working day)
MIN_SOURCE_SHARE = 0.5          # and reached at least half the usual number of sources


def _run_stats(s: Session, start: datetime) -> tuple[dict[date, int], dict[date, int]]:
    """Per UTC day: distinct sources successfully collected, and distinct hours with a run."""
    srcs: dict[date, set[int]] = defaultdict(set)
    hours: dict[date, set[int]] = defaultdict(set)
    for sid, started in s.execute(select(models.CollectionRun.source_id, models.CollectionRun.started_at)
                                  .where(models.CollectionRun.started_at >= start,
                                         models.CollectionRun.status == models.RunStatus.success)):
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        srcs[started.date()].add(sid)
        hours[started.date()].add(started.hour)
    return {d: len(v) for d, v in srcs.items()}, {d: len(v) for d, v in hours.items()}


def _active_sources(s: Session, start: datetime) -> dict[date, int]:
    return _run_stats(s, start)[0]


def _is_full(d: date, srcs: dict[date, int], hours: dict[date, int], usual: int) -> bool:
    return hours.get(d, 0) >= MIN_HOURS_FOR_FULL_DAY and srcs.get(d, 0) >= MIN_SOURCE_SHARE * usual


def _full_before(day: date, srcs: dict[date, int], hours: dict[date, int]) -> list[date]:
    """Up to BASELINE_DAYS most recent earlier days with regular collection (newest first)."""
    usual = max(srcs.values(), default=0)
    out = []
    for k in range(1, BASELINE_SEARCH_DAYS + 1):
        d = day - timedelta(days=k)
        if _is_full(d, srcs, hours, usual):
            out.append(d)
            if len(out) == BASELINE_DAYS:
                break
    return out


def full_days(s: Session, day: date) -> list[date]:
    """The earlier days with regular, hour-by-hour collection that the baseline for `day` uses."""
    start = datetime.combine(day - timedelta(days=BASELINE_SEARCH_DAYS), time.min, tzinfo=timezone.utc)
    return _full_before(day, *_run_stats(s, start))


def baseline_status(s: Session, day: date) -> BaselineStatus:
    n = len(full_days(s, day))
    return BaselineStatus(n, n >= BASELINE_DAYS)


def compute_trends(factory: sessionmaker[Session], days: int = 14, today: date | None = None) -> int:
    """Recompute TrendPoints for the last `days` days. Returns rows written or updated."""
    today = today or datetime.now(timezone.utc).date()
    first = today - timedelta(days=days - 1)
    start = datetime.combine(first - timedelta(days=BASELINE_SEARCH_DAYS), time.min, tzinfo=timezone.utc)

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
        active, run_hours = _run_stats(s, start)

    for aid, src, title, published in arts:
        if published is None or is_not_intelligence(title):
            continue
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        d = published.astimezone(timezone.utc).date()
        if d > today:
            continue
        for term in keyword_terms(title):
            sources[(term, "keyword")][d].add(src)
        for cid in cats.get(aid, []):
            sources[(cat_names[cid], "category")][d].add(src)
        for cid in ctry.get(aid, []):
            sources[(country_names[cid], "country")][d].add(src)

    def scale(d: date, prior: date) -> float:
        a, b = active.get(d), active.get(prior)
        return (a / b) if a and b else 1.0

    baseline_days = {first + timedelta(days=i): _full_before(first + timedelta(days=i), active, run_hours)
                     for i in range(days)}
    computed: dict[tuple[str, str, date], tuple[int, float, float]] = {}
    for (term, ttype), per_day in sources.items():
        for i in range(days):
            d = first + timedelta(days=i)
            n = len(per_day.get(d, ()))
            if n == 0 or (ttype == "keyword" and n < MIN_SOURCES):
                continue
            prior_days = baseline_days[d]
            prior = [len(per_day.get(p, ())) * scale(d, p) for p in prior_days]
            base = sum(prior) / len(prior_days) if prior_days else 0.0
            computed[(term[:256], ttype, d)] = (n, round(base, 3), trend_score(n, base))

    written = 0
    with session_scope(factory) as s:
        existing = {(p.term, p.term_type, p.day): p for p in s.scalars(
            select(models.TrendPoint).where(models.TrendPoint.day >= first, models.TrendPoint.day <= today))}
        for key, (n, base, score) in computed.items():
            p = existing.pop(key, None)
            if p is None:
                s.add(models.TrendPoint(term=key[0], term_type=key[1], day=key[2], count=n,
                                        baseline=base, score=score))
            else:
                p.count, p.baseline, p.score = n, base, score
            written += 1
        for p in existing.values():          # no longer mentioned enough: keep the row, zero it
            if p.count:
                p.count, p.score = 0, trend_score(0, p.baseline or 0.0)
    return written


def rising(s: Session, day: date, term_type: str = "keyword", limit: int = 15,
           min_count: int = 3, by: str = "score") -> list[models.TrendPoint]:
    """Terms with the most unusual coverage on `day` (by="count" for the busiest instead)."""
    order = (models.TrendPoint.score.desc(), models.TrendPoint.count.desc()) if by == "score" \
        else (models.TrendPoint.count.desc(), models.TrendPoint.score.desc())
    return list(s.scalars(select(models.TrendPoint)
                          .where(models.TrendPoint.day == day, models.TrendPoint.term_type == term_type,
                                 models.TrendPoint.count >= min_count)
                          .order_by(*order).limit(limit)))


def latest_full_day(now: datetime | None = None, s: Session | None = None) -> date:
    """Yesterday (UTC); with a session, the most recent earlier day that had regular collection."""
    today = (now or datetime.now(timezone.utc)).date()
    if s is not None:
        days = full_days(s, today)
        if days:
            return days[0]
    return today - timedelta(days=1)
