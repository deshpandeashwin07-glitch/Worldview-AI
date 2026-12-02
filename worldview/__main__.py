"""Worldview AI command line.

    python -m worldview init-db          create / update the database
    python -m worldview check            check config, database and AI setup
    python -m worldview benchmark        hardware report
    python -m worldview benchmark --ollama [--model qwen2.5:3b]   also time the local AI
    python -m worldview collect          collect from all active sources once
    python -m worldview collect --source bbc_world --source krebs
    python -m worldview sources          health of every source
    python -m worldview latest           latest collected articles
    python -m worldview process          tag new articles (categories, countries, rewrites)
    python -m worldview run-cycle        collect + process + analyse (what the hourly schedule runs)
    python -m worldview analyse          group articles into topics and update trend counts
    python -m worldview dashboard        open the dashboard in the browser (this computer only)
    python -m worldview import-remote    add articles GitHub collected while the laptop was off
    python -m worldview remote-export --inbox FILE   (GitHub job) collect and update the inbox file
    python -m worldview embed            optional: store meaning vectors with the small local model
    python -m worldview topics           show the most important current topics
    python -m worldview brief 123        internal brief: each source's own words, attributed
    python -m worldview trends           show what got unusual coverage on the last full day
    python -m worldview categories       articles per category and country
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict

from sqlalchemy import func, select

from worldview import __version__
from worldview.config import ConfigError, load_config
from worldview.logging_setup import setup_logging

log = logging.getLogger("worldview")


def cmd_init_db(cfg) -> int:
    from worldview.db.session import init_db
    init_db(cfg)
    print("Database ready:", cfg.database_url)
    return 0


def cmd_check(cfg) -> int:
    from worldview.ai.provider import get_provider
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory

    print(f"Worldview AI {__version__}")
    print(f"Usage mode:   {cfg.usage_mode}")
    print(f"Categories:   {', '.join(c.name for c in cfg.categories)}")
    active, refused = cfg.active_sources(), cfg.refused_sources()
    print(f"Sources:      {len(active)} active, {sum(not s.verified for s in active)} not yet verified")
    for s in refused:
        print(f"  REFUSED by licence ({s.licence}): {s.name}")

    engine = init_db(cfg)
    with make_session_factory(engine)() as s:
        n_articles = s.scalar(select(func.count()).select_from(models.Article))
        n_sources = s.scalar(select(func.count()).select_from(models.Source).where(models.Source.enabled))
    print(f"Database:     OK ({n_sources} enabled sources, {n_articles} articles)")

    provider = get_provider(cfg)
    ok, msg = provider.available()
    print(f"AI provider:  {provider.name} -> {msg}")
    return 0


def cmd_benchmark(cfg, use_ollama: bool, model: str | None) -> int:
    from worldview.ai.provider import OllamaProvider
    from worldview.benchmark import hardware_report, ollama_benchmark, save_report

    report = hardware_report(cfg.data_dir)
    if use_ollama:
        o = cfg.settings["ai"]["ollama"]
        provider = OllamaProvider(o["base_url"], model or o["model"], o.get("timeout_seconds", 300),
                                  o.get("max_output_tokens", 600), o.get("temperature", 0.2))
        print(f"Timing local model {provider.model} (first run includes loading, ~1-3 min)...")
        report.ollama = ollama_benchmark(provider)
    path = save_report(report, cfg.data_dir)
    print(json.dumps(asdict(report), indent=2))
    print(f"\nSaved to {path}")
    return 0


def cmd_collect(cfg, only: list[str] | None) -> int:
    from worldview.collect.runner import collect
    from worldview.db.session import init_db, make_session_factory
    from worldview.utils.lock import JobLocked

    factory = make_session_factory(init_db(cfg))
    try:
        summary = collect(cfg, factory, only=only)
    except JobLocked as exc:
        print(f"Skipped: {exc}")
        return 0
    print(f"{'Source':<24} {'Status':<13} {'Found':>5} {'New':>5} {'Dup':>5}  Note")
    for o in sorted(summary.outcomes, key=lambda o: o.key):
        print(f"{o.key:<24} {o.status:<13} {o.found:>5} {o.new:>5} {o.duplicates:>5}  {(o.error or '')[:70]}")
    secs = (summary.finished_at - summary.started_at).total_seconds()
    print(f"\n{summary.new_articles} new articles from {len(summary.outcomes)} sources in {secs:.0f}s; "
          f"{len(summary.failed)} failed or blocked.")
    return 0


def cmd_sources(cfg) -> int:
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory

    factory = make_session_factory(init_db(cfg))
    with factory() as s:
        counts = dict(s.execute(select(models.Article.source_id, func.count())
                                .group_by(models.Article.source_id)).all())
        rows = s.scalars(select(models.Source).order_by(models.Source.key)).all()
    print(f"{'Source':<24} {'On':<3} {'Licence':<15} {'Articles':>8} {'Fails':>5}  Last status")
    for r in rows:
        print(f"{r.key:<24} {'yes' if r.enabled else 'no':<3} {r.licence:<15} {counts.get(r.id, 0):>8} "
              f"{r.consecutive_failures:>5}  {(r.last_status or 'never fetched')[:60]}")
    return 0


def cmd_latest(cfg, limit: int, category: str | None = None, country: str | None = None,
               include_duplicates: bool = False) -> int:
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory

    factory = make_session_factory(init_db(cfg))
    with factory() as s:
        q = select(models.Article, models.Source.name).join(models.Source)
        if category:
            q = q.join(models.ArticleCategory).join(models.Category).where(models.Category.key == category)
        if country:
            q = q.join(models.ArticleCountry).join(models.Country).where(models.Country.code == country.upper())
        if not include_duplicates:
            q = q.where(models.Article.duplicate_of_id.is_(None))
        rows = s.execute(q.order_by(models.Article.published_at.desc()).limit(limit)).all()
    for art, src in rows:
        when = art.published_at.strftime("%Y-%m-%d %H:%M") if art.published_at else "unknown"
        if art.published_at_estimated:
            when = "~" + when       # "~" marks a date the source did not supply
        print(f"{when} | {src[:22]:<22} | {art.title[:90]}")
    return 0


def cmd_process(cfg, reprocess: bool) -> int:
    from worldview.db.session import init_db, make_session_factory
    from worldview.process.pipeline import process_articles
    from worldview.utils.lock import HeavyJobLock, JobLocked

    factory = make_session_factory(init_db(cfg))
    try:
        with HeavyJobLock(cfg.data_dir / "locks", "process"):
            r = process_articles(cfg, factory, reprocess=reprocess)
    except JobLocked as exc:
        print(f"Skipped: {exc}")
        return 0
    print(f"Processed {r.processed} articles: {r.categorised} categorised, "
          f"{r.with_country} with a country, {r.rewrites_found} duplicate links set.")
    return 0


def cmd_run_cycle(cfg) -> int:
    """One hourly cycle: collect, then process. Holds the heavy-job lock throughout."""
    from worldview.collect.runner import collect
    from worldview.db.session import init_db, make_session_factory
    from worldview.intel.assess import assess_topics
    from worldview.intel.topics import assign_topics
    from worldview.intel.trends import compute_trends
    from worldview.process.pipeline import process_articles
    from worldview.utils.lock import HeavyJobLock, JobLocked

    factory = make_session_factory(init_db(cfg))
    try:
        with HeavyJobLock(cfg.data_dir / "locks", "run-cycle"):
            c = collect(cfg, factory, use_lock=False)
            r = _import_remote_if_enabled(cfg, factory)
            p = process_articles(cfg, factory)
            emb = _embed_if_enabled(cfg, factory)
            t = assign_topics(factory, separate_sources=_separate_sources(cfg), **emb)
            compute_trends(factory)
            a = assess_topics(factory, **_feed_keys(cfg))
    except JobLocked as exc:
        print(f"Skipped: {exc}")
        log.info("Cycle skipped: %s", exc)
        return 0
    secs = (c.finished_at - c.started_at).total_seconds()
    msg = (f"Cycle done: {c.new_articles} new articles from {len(c.outcomes)} sources in {secs:.0f}s "
           f"({len(c.failed)} failed or blocked); {r} from the GitHub collector; processed {p.processed}, {p.rewrites_found} duplicate links set; "
           f"{t.assigned} articles placed in topics ({t.new_topics} new); {a.built} briefs built or updated.")
    print(msg)
    log.info(msg)
    return 0


def _import_remote_if_enabled(cfg, factory) -> str:
    from worldview.collect.inbox import import_remote, remote_settings
    if not remote_settings(cfg)[0]:
        return "0"
    r = import_remote(cfg, factory)
    return "unavailable" if r.error else str(r.new)


def cmd_import_remote(cfg) -> int:
    from worldview.collect.inbox import import_remote
    from worldview.db.session import init_db, make_session_factory
    from worldview.utils.lock import HeavyJobLock, JobLocked
    factory = make_session_factory(init_db(cfg))
    try:
        with HeavyJobLock(cfg.data_dir / "locks", "import-remote"):
            r = import_remote(cfg, factory)
    except JobLocked as exc:
        print(f"Skipped: {exc}")
        return 0
    if r.error:
        print(f"Could not import: {r.error}")
        return 1
    print(f"GitHub collector: {r.in_file} items in the inbox, {r.new} new articles stored "
          f"({r.skipped_sources} sources skipped because they are switched off here). Run analyse to group them.")
    return 0


def cmd_remote_export(cfg, inbox: str, keep_hours: int) -> int:
    """For the GitHub job: collect into this run's database and merge into the inbox file."""
    from datetime import datetime, timezone
    from pathlib import Path
    from worldview.collect.inbox import export_items, merge_inbox, read_inbox, write_inbox
    from worldview.collect.runner import collect
    from worldview.db.session import init_db, make_session_factory
    factory = make_session_factory(init_db(cfg))
    c = collect(cfg, factory)
    path = Path(inbox)
    old = read_inbox(path.read_bytes()) if path.exists() else []
    merged = merge_inbox(old, export_items(factory), datetime.now(timezone.utc), keep_hours)
    path.write_bytes(write_inbox(merged))
    print(f"Collected {c.new_articles} items from {len(c.outcomes)} sources ({len(c.failed)} failed or blocked: "
          f"{', '.join(o.key for o in c.failed) or 'none'}). Inbox now holds {len(merged)} items "
          f"(was {len(old)}).")
    return 0


def _embed_if_enabled(cfg, factory) -> dict:
    """When ai.embeddings.enabled: embed new articles and return the topic-matching settings."""
    from worldview.intel.embed import embed_settings, run_embeddings
    es = embed_settings(cfg)
    if not es.enabled:
        return {}
    run_embeddings(cfg, factory)          # skips itself (and logs why) if memory is low
    return {"embed_model": es.model, "embed_threshold": es.threshold}


def cmd_embed(cfg, force: bool, limit: int | None) -> int:
    from worldview.db.session import init_db, make_session_factory
    from worldview.intel.embed import embed_settings, free_memory_mb, run_embeddings
    from worldview.utils.lock import HeavyJobLock, JobLocked

    es = embed_settings(cfg)
    free = free_memory_mb()
    print(f"Model: {es.model} (enabled in settings: {es.enabled}); free memory: "
          f"{'unknown' if free is None else f'{free:.0f} MB'}, limit {es.min_free_mb:.0f} MB")
    factory = make_session_factory(init_db(cfg))
    try:
        with HeavyJobLock(cfg.data_dir / "locks", "embed"):
            r = run_embeddings(cfg, factory, force=force, limit=limit)
    except JobLocked as exc:
        print(f"Skipped: {exc}")
        return 0
    if r.skipped_reason:
        print(f"Skipped: {r.skipped_reason}")
        return 1
    print(f"Embedded {r.embedded} articles.")
    return 0


def cmd_dashboard(cfg, port: int) -> int:
    """Start Streamlit on this computer only (127.0.0.1). Read-only; Ctrl+C stops it."""
    import subprocess
    from pathlib import Path
    try:
        import streamlit  # noqa: F401
    except ImportError:
        print("Streamlit is not installed. Run: pip install -r requirements.txt")
        return 2
    from worldview.db.session import init_db
    init_db(cfg)                                    # make sure the database and tables exist
    app = Path(__file__).resolve().parent / "dashboard" / "app.py"
    print(f"Dashboard: http://localhost:{port}  (press Ctrl+C here to stop it)")
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.address", "127.0.0.1",
           "--server.port", str(port), "--browser.gatherUsageStats", "false", "--server.headless", "false",
           "--client.toolbarMode", "minimal"]
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return 0


def _separate_sources(cfg) -> set[str]:
    return {src.key for src in cfg.sources if not src.group_own_items}


def _feed_keys(cfg) -> dict:
    """Feed settings that shape briefs, as keyword arguments for assess_topics."""
    return {"complete_keys": {src.key for src in cfg.sources if src.snippet_complete},
            "newsletter_keys": {src.key for src in cfg.sources if src.newsletter_feed}}


def cmd_analyse(cfg, rebuild: bool, dry_run: bool = False, embed_threshold: float | None = None) -> int:
    from worldview.db.session import init_db, make_session_factory
    from worldview.intel.assess import assess_topics
    from worldview.intel.topics import assign_topics
    from worldview.intel.trends import compute_trends
    from worldview.utils.lock import HeavyJobLock, JobLocked

    factory = make_session_factory(init_db(cfg))
    try:
        with HeavyJobLock(cfg.data_dir / "locks", "analyse"):
            from worldview.intel.embed import embed_settings
            es = embed_settings(cfg)
            emb = {}
            if embed_threshold is not None or es.enabled:
                emb = {"embed_model": es.model,
                       "embed_threshold": es.threshold if embed_threshold is None else embed_threshold}
            t = assign_topics(factory, rebuild=rebuild, separate_sources=_separate_sources(cfg),
                              dry_run=dry_run, **emb)
            n = 0 if dry_run else compute_trends(factory)
            a = None if dry_run else assess_topics(factory, **_feed_keys(cfg))
    except JobLocked as exc:
        print(f"Skipped: {exc}")
        return 0
    if dry_run:
        print("Dry run: topic groups and trends were not saved (routine database setup still runs).")
    print(f"Topics: {t.assigned} articles placed ({t.new_topics} new topics, {t.merged} merged, "
          f"{t.dormant} went dormant, {t.skipped_shopping} shopping guides or horoscopes left out). "
          f"Trends: {n} daily counts updated.")
    if a is not None:
        print(f"Briefs: {a.built} built or updated, {a.unchanged} unchanged.")
    for title in t.skipped_titles[:10]:
        print(f"  left out: {title[:100]}")
    if len(t.skipped_titles) > 10:
        print(f"  ... and {len(t.skipped_titles) - 10} more (listed in the log)")
    return 0


def cmd_topics(cfg, limit: int, category: str | None, show_all: bool = False) -> int:
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory

    factory = make_session_factory(init_db(cfg))
    with factory() as s:
        q = select(models.Topic).where(models.Topic.status == "active")
        if category:
            cid = s.scalar(select(models.Category.id).where(models.Category.key == category))
            if cid is None:
                print(f"Unknown category '{category}'.")
                return 2
            q = q.where(models.Topic.category_id == cid)
        elif not show_all:
            q = q.where(models.Topic.category_id.is_not(None))   # only the 5 intelligence categories
        topics = s.scalars(q.order_by(models.Topic.importance.desc()).limit(limit)).all()
        names = {c.id: c.name for c in s.scalars(select(models.Category))}
        if not topics:
            print("No active topics yet. Run: python -m worldview analyse")
            return 0
        for t in topics:
            flag = "  [possible differences to check]" if t.has_conflicts else ""
            print(f"[{t.importance:5.2f}] #{t.id} {t.title[:100]}{flag}")
            print(f"        at least {t.source_count} feeds, {t.article_count} articles · "
                  f"{names.get(t.category_id, 'no category')} · last {t.last_seen:%d %b %H:%M} UTC")
    return 0


def cmd_brief(cfg, topic_id: int) -> int:
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory
    from worldview.publish import citation

    factory = make_session_factory(init_db(cfg))
    from worldview.intel.assess import _fingerprint, feed_settings

    labels = {"fact": "FACT", "claim": "REPORT (one source's words, not verified)", "assessment": "SYSTEM NOTE"}
    with factory() as s:
        t = s.get(models.Topic, topic_id)
        a = s.scalar(select(models.Assessment).where(models.Assessment.topic_id == topic_id)
                     .order_by(models.Assessment.id.desc()).limit(1))
        if t is None or a is None:
            print(f"No brief for topic {topic_id}. Active topics with 2+ sources get one: run analyse.")
            return 2
        arts = s.scalars(select(models.Article).where(models.Article.topic_id == topic_id)).all()
        cs, ns = feed_settings(s, **_feed_keys(cfg))
        if t.status != "active" or t.source_count < 2 or a.based_on != _fingerprint(arts, cs, ns):
            print(f"The brief for topic {topic_id} is out of date (topic changed, closed, or rules updated). "
                  f"Run analyse to rebuild it.")
            return 2
        print(a.headline)
        print("INTERNAL RESEARCH ONLY - quotes publishers' feed text; do not publish.")
        print(a.when_happened or "Article dates unknown")
        print(f"Countries mentioned: {a.where_happened or 'none identified'}")
        if a.executive_summary:
            print(f"\nSummary: {a.executive_summary}")
        print()
        for st in a.statements:
            label = st.label.value if hasattr(st.label, "value") else st.label
            who = "" if label == "assessment" else f"  [per {st.attributed_to}]"
            print(f"- {labels[label]}: {st.text}{who}")
        print("\nSources:")
        names = {r.id: r.name for r in s.scalars(select(models.Source))}
        for art in s.scalars(select(models.Article).where(models.Article.topic_id == topic_id)
                             .order_by(models.Article.published_at)):
            print(f"  {citation(art, names.get(art.source_id, '?'))}")
    return 0


def cmd_trends(cfg, term_type: str, limit: int, today: bool) -> int:
    from datetime import datetime, timezone
    from worldview.db.session import init_db, make_session_factory
    from worldview.intel.trends import BASELINE_DAYS, baseline_status, latest_full_day, rising

    factory = make_session_factory(init_db(cfg))
    min_count = 1 if term_type != "keyword" else 3
    with factory() as s:
        day = datetime.now(timezone.utc).date() if today else latest_full_day(s=s)
        status = baseline_status(s, day)
        points = rising(s, day, term_type, limit, min_count=min_count,
                        by="score" if status.ready else "count")
    label = f"{day} UTC{' (so far today)' if today else ''}"
    if not points:
        print(f"No trend data for {label} yet. Run: python -m worldview analyse")
        return 0
    if not status.ready:
        print(f"Building baseline: {status.full_days} of {BASELINE_DAYS} days of regular collection so far, "
              f"so no 'unusual' scores yet.\nMost covered on {label} ({term_type}), by number of sources:")
        for p in points:
            print(f"  {p.term[:40]:<40} {p.count:>4} sources")
        return 0
    print(f"Unusual coverage on {label} ({term_type}): sources that day vs 7-day average")
    for p in points:
        print(f"  {p.term[:40]:<40} {p.count:>4} vs {p.baseline:>5.1f}   score {p.score:>6.2f}")
    return 0


def cmd_categories(cfg, days: int) -> int:
    from datetime import datetime, timedelta, timezone
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory

    factory = make_session_factory(init_db(cfg))
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with factory() as s:
        total = s.scalar(select(func.count()).select_from(models.Article)
                         .where(models.Article.published_at >= since))
        cats = s.execute(select(models.Category.name, func.count())
                         .join(models.ArticleCategory).join(models.Article)
                         .where(models.Article.published_at >= since)
                         .group_by(models.Category.name).order_by(func.count().desc())).all()
        none = s.scalar(select(func.count()).select_from(models.Article)
                        .where(models.Article.published_at >= since, models.Article.primary_category_id.is_(None)))
        countries = s.execute(select(models.Country.name, func.count())
                              .join(models.ArticleCountry).join(models.Article)
                              .where(models.Article.published_at >= since)
                              .group_by(models.Country.name).order_by(func.count().desc()).limit(12)).all()
    print(f"Last {days} days: {total} articles\n\nCategory (an article can have several)")
    for name, n in cats:
        print(f"  {name:<32} {n:>6}")
    print(f"  {'(no category)':<32} {none:>6}\n\nTop countries mentioned")
    for name, n in countries:
        print(f"  {name:<32} {n:>6}")
    return 0


def cmd_redact(cfg) -> int:
    """Remove PAN / Aadhaar numbers from articles already stored (search index updates too)."""
    from worldview.collect.normalise import link_has_identifier, redact_identifiers
    from worldview.db import models
    from worldview.db.session import init_db, make_session_factory, session_scope

    factory = make_session_factory(init_db(cfg))
    changed = flagged = 0
    with session_scope(factory) as s:
        for art in s.scalars(select(models.Article)):
            title, summary = redact_identifiers(art.title), redact_identifiers(art.summary)
            if title != art.title or summary != art.summary:
                art.title, art.summary = title, summary
                changed += 1
            if not art.link_has_identifier and link_has_identifier(art.url):
                art.link_has_identifier = True
                flagged += 1
    print(f"Removed identifiers from {changed} stored articles; "
          f"flagged {flagged} links that contain identifiers (never published).")
    return 0


def cmd_refresh_dates(cfg, keys: list[str]) -> int:
    from worldview.collect.runner import refresh_dates
    from worldview.db.session import init_db, make_session_factory

    for key, line in refresh_dates(cfg, make_session_factory(init_db(cfg)), keys).items():
        print(f"{key}: {line}")
    return 0


def cmd_diagnose(cfg, key: str) -> int:
    """Fetch one source and explain what happens, without storing anything."""
    from worldview.collect.fetcher import Fetcher, FetchError
    from worldview.collect.normalise import parse_tz
    from worldview.collect.parsers import PARSERS, ParseError
    import feedparser

    src = next((s for s in cfg.sources if s.key == key), None)
    if not src:
        print(f"Unknown source '{key}'")
        return 2
    coll = cfg.settings["collection"]
    fetcher = Fetcher(coll["user_agent"], coll["request_timeout_seconds"], retries=0)
    print(f"Source: {src.name}\nURL:    {src.url}\nParser: {src.parser}   Licence: {src.licence}")
    try:
        result = fetcher.fetch(src.url)
    except FetchError as exc:
        print(f"Result: NOT FETCHED - {exc}")
        return 0
    finally:
        fetcher.close()
    print(f"HTTP {result.status}, {len(result.body):,} bytes, final URL {result.final_url}")
    try:
        items = PARSERS[src.parser](result.body, result.final_url, parse_tz(src.timezone))
    except ParseError as exc:
        print(f"Parse:  FAILED - {exc}\nFirst 300 bytes: {result.body[:300]!r}")
        return 0
    print(f"Parse:  {len(items)} items")
    raw = feedparser.parse(result.body).entries if src.parser == "feed" else []
    for i, item in enumerate(items[:5]):
        raw_date = ""
        if i < len(raw):
            e = raw[i]
            raw_date = e.get("published") or e.get("updated") or e.get("pubdate") or e.get("dc_date") or "(none)"
        print(f"  - {item.title[:80]}\n    raw date: {raw_date!s:<35} parsed: {item.published_at}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="worldview", description="Worldview AI")
    parser.add_argument("--config-dir", help="folder with settings.yaml, categories.yaml, sources.yaml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="create or update the database")
    sub.add_parser("check", help="check config, database and AI setup")
    bench = sub.add_parser("benchmark", help="hardware report and optional local AI timing")
    bench.add_argument("--ollama", action="store_true", help="also time the local Ollama model")
    bench.add_argument("--model", help="Ollama model to time (default: from settings.yaml)")
    col = sub.add_parser("collect", help="collect from sources once")
    col.add_argument("--source", action="append", help="only this source key (repeatable)")
    sub.add_parser("sources", help="show source health")
    rd = sub.add_parser("refresh-dates", help="correct stored publication dates from the live feed")
    rd.add_argument("sources", nargs="+", help="source keys, e.g. sebi rbi_press")
    sub.add_parser("redact", help="remove PAN/Aadhaar numbers from already stored articles")
    diag = sub.add_parser("diagnose", help="fetch one source and explain the result (stores nothing)")
    diag.add_argument("source", help="source key, e.g. sebi")
    lat = sub.add_parser("latest", help="show latest collected articles")
    lat.add_argument("--limit", type=int, default=20)
    lat.add_argument("--category", help="category key, e.g. cybersecurity")
    lat.add_argument("--country", help="country code, e.g. IN")
    lat.add_argument("--all", action="store_true", help="include rewritten duplicates")
    proc = sub.add_parser("process", help="tag new articles with categories and countries")
    proc.add_argument("--reprocess", action="store_true", help="redo all articles (after editing keywords)")
    sub.add_parser("run-cycle", help="collect, process and analyse (the hourly job)")
    an = sub.add_parser("analyse", help="group articles into topics and update trends")
    an.add_argument("--rebuild", action="store_true", help="regroup the last 7 days from scratch")
    an.add_argument("--dry-run", action="store_true", help="show what would happen without saving anything")
    an.add_argument("--embed-threshold", type=float, help="use stored meaning vectors at this similarity (0-1)")
    sub.add_parser("import-remote", help="add articles the GitHub collector gathered while the laptop was off")
    rex = sub.add_parser("remote-export", help="(GitHub job) collect and merge into the inbox file")
    rex.add_argument("--inbox", required=True)
    rex.add_argument("--keep-hours", type=int, default=96)
    dash = sub.add_parser("dashboard", help="open the dashboard in the browser (this computer only)")
    dash.add_argument("--port", type=int, default=8501)
    em = sub.add_parser("embed", help="optional: store meaning vectors with the small local model")
    em.add_argument("--force", action="store_true", help="run even if free memory is below the limit")
    em.add_argument("--limit", type=int, help="embed at most this many articles")
    top = sub.add_parser("topics", help="most important current topics")
    top.add_argument("--limit", type=int, default=15)
    top.add_argument("--category", help="category key, e.g. cybersecurity")
    top.add_argument("--all", action="store_true", help="include general news outside the 5 categories")
    br = sub.add_parser("brief", help="internal brief for one topic: each source's own words, attributed")
    br.add_argument("topic_id", type=int)
    tr = sub.add_parser("trends", help="what is getting unusual coverage today")
    tr.add_argument("--type", dest="term_type", default="keyword", choices=["keyword", "category", "country"])
    tr.add_argument("--limit", type=int, default=15)
    tr.add_argument("--today", action="store_true", help="today so far instead of the last full day")
    cat = sub.add_parser("categories", help="article counts per category and country")
    cat.add_argument("--days", type=int, default=7)
    args = parser.parse_args(argv)

    try:
        cfg = load_config(args.config_dir)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    lg = cfg.settings["logging"]
    setup_logging(cfg.data_dir / "logs", lg["level"], lg["max_file_mb"], lg["backup_count"], console=False)
    log.info("Command '%s' started", args.command)
    try:
        if args.command == "init-db":
            return cmd_init_db(cfg)
        if args.command == "check":
            return cmd_check(cfg)
        if args.command == "benchmark":
            return cmd_benchmark(cfg, args.ollama, args.model)
        if args.command == "collect":
            return cmd_collect(cfg, args.source)
        if args.command == "sources":
            return cmd_sources(cfg)
        if args.command == "refresh-dates":
            return cmd_refresh_dates(cfg, args.sources)
        if args.command == "redact":
            return cmd_redact(cfg)
        if args.command == "diagnose":
            return cmd_diagnose(cfg, args.source)
        if args.command == "latest":
            return cmd_latest(cfg, args.limit, args.category, args.country, args.all)
        if args.command == "process":
            return cmd_process(cfg, args.reprocess)
        if args.command == "run-cycle":
            return cmd_run_cycle(cfg)
        if args.command == "analyse":
            return cmd_analyse(cfg, args.rebuild, args.dry_run, args.embed_threshold)
        if args.command == "import-remote":
            return cmd_import_remote(cfg)
        if args.command == "remote-export":
            return cmd_remote_export(cfg, args.inbox, args.keep_hours)
        if args.command == "dashboard":
            return cmd_dashboard(cfg, args.port)
        if args.command == "embed":
            return cmd_embed(cfg, args.force, args.limit)
        if args.command == "topics":
            return cmd_topics(cfg, args.limit, args.category, args.all)
        if args.command == "brief":
            return cmd_brief(cfg, args.topic_id)
        if args.command == "trends":
            return cmd_trends(cfg, args.term_type, args.limit, args.today)
        if args.command == "categories":
            return cmd_categories(cfg, args.days)
    except Exception as exc:  # last-resort handler: log full detail, show a short message
        log.exception("Command '%s' failed", args.command)
        print(f"Error: {exc} (details in {cfg.data_dir / 'logs' / 'worldview.log'})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
