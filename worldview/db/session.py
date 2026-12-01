"""Create the database, apply SQLite settings, and sync config into tables."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from worldview.config import Config
from worldview.db import models
from worldview.db.countries import COUNTRIES

log = logging.getLogger(__name__)

# Full-text search index over article title, summary and content (SQLite FTS5).
# Kept in sync with the articles table by triggers.
FTS_STATEMENTS = [
    """CREATE VIRTUAL TABLE IF NOT EXISTS articles_fts USING fts5(
           title, summary, content, content='articles', content_rowid='id',
           tokenize='porter unicode61')""",
    """CREATE TRIGGER IF NOT EXISTS articles_ai AFTER INSERT ON articles BEGIN
           INSERT INTO articles_fts(rowid, title, summary, content)
           VALUES (new.id, new.title, new.summary, new.content);
       END""",
    """CREATE TRIGGER IF NOT EXISTS articles_ad AFTER DELETE ON articles BEGIN
           INSERT INTO articles_fts(articles_fts, rowid, title, summary, content)
           VALUES ('delete', old.id, old.title, old.summary, old.content);
       END""",
    """CREATE TRIGGER IF NOT EXISTS articles_au AFTER UPDATE OF title, summary, content ON articles BEGIN
           INSERT INTO articles_fts(articles_fts, rowid, title, summary, content)
           VALUES ('delete', old.id, old.title, old.summary, old.content);
           INSERT INTO articles_fts(rowid, title, summary, content)
           VALUES (new.id, new.title, new.summary, new.content);
       END""",
]


def make_engine(config: Config) -> Engine:
    url = config.database_url
    if url.startswith("sqlite:///"):
        config.data_dir.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, future=True)

    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # noqa: ANN001
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")    # dashboard can read while collector writes
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA busy_timeout=10000")
            cur.close()
    return engine


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """Commit on success, roll back on error."""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def add_missing_columns(engine: Engine) -> list[str]:
    """Light migration: add columns that newer code defines to existing SQLite tables.

    create_all() makes new tables but never changes existing ones. Only additive
    changes are handled here; nothing is ever dropped or rewritten.
    """
    added: list[str] = []
    if engine.dialect.name != "sqlite":
        return added
    with engine.begin() as conn:
        for table in models.Base.metadata.sorted_tables:
            have = {row[1] for row in conn.execute(text(f"PRAGMA table_info('{table.name}')"))}
            if not have:
                continue
            for col in table.columns:
                if col.name in have:
                    continue
                ddl_type = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.server_default is not None:
                    default = f" DEFAULT {col.server_default.arg}"
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {ddl_type}{default}'))
                added.append(f"{table.name}.{col.name}")
    for name in added:
        log.info("Database upgraded: added column %s", name)
    return added


def init_db(config: Config, engine: Engine | None = None) -> Engine:
    """Create all tables (safe to run repeatedly), upgrade older databases, sync reference data."""
    engine = engine or make_engine(config)
    models.Base.metadata.create_all(engine)
    add_missing_columns(engine)
    if engine.dialect.name == "sqlite":
        with engine.begin() as conn:
            for stmt in FTS_STATEMENTS:
                conn.execute(text(stmt))
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        sync_categories(s, config)
        sync_sources(s, config)
        seed_countries(s)
    log.info("Database ready at %s", engine.url.render_as_string(hide_password=True))
    return engine


def sync_categories(s: Session, config: Config) -> None:
    existing = {c.key: c for c in s.scalars(select(models.Category))}
    configured = set()
    for cat in config.categories:
        configured.add(cat.key)
        row = existing.get(cat.key) or models.Category(key=cat.key)
        row.name, row.description, row.keywords, row.active = cat.name, cat.description, cat.keywords, True
        s.add(row)
    # Categories removed from config are deactivated, never deleted (keeps history).
    for key, row in existing.items():
        if key not in configured:
            row.active = False


def sync_sources(s: Session, config: Config) -> None:
    existing = {src.key: src for src in s.scalars(select(models.Source))}
    configured = set()
    for src in config.sources:
        configured.add(src.key)
        row = existing.get(src.key) or models.Source(key=src.key)
        row.name, row.type, row.url, row.licence = src.name, src.type, src.url, src.licence
        row.country_code, row.reliability, row.verified = src.country, src.reliability, src.verified
        # Licence rule enforced at the database too: refused sources stay disabled.
        row.enabled = src.enabled and src.allowed_for(config.usage_mode)
        s.add(row)
    for key, row in existing.items():
        if key not in configured:
            row.enabled = False


def seed_countries(s: Session) -> None:
    have = set(s.scalars(select(models.Country.code)))
    for code, name, region in COUNTRIES:
        if code not in have:
            s.add(models.Country(code=code, name=name, region=region))
