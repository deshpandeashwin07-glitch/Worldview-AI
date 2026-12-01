"""Database schema for Worldview AI.

Design notes (plain language):
- Every article keeps its original source, URL and publication date.
- Duplicates are prevented by a unique hash of the cleaned URL.
- Statements in assessments carry a label: fact, claim or assessment,
  so AI analysis can never be mixed up with verified information.
- History is kept (articles, topics, trends per day) for trend analysis.
"""

from __future__ import annotations

import enum
from datetime import date, datetime, timezone

from sqlalchemy import (
    JSON, Boolean, Date, DateTime, Enum, Float, ForeignKey, Index, Integer,
    LargeBinary, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


# --------------------------------------------------------------------------- enums
class ContentAccess(str, enum.Enum):
    headline = "headline"   # title + link only (paywalled or restricted)
    snippet = "snippet"     # feed summary
    full = "full"           # full text, only where permitted


class StatementLabel(str, enum.Enum):
    fact = "fact"              # corroborated by 2+ independent or official sources
    claim = "claim"            # reported by a single source, always attributed
    assessment = "assessment"  # AI-generated analysis


class EntityKind(str, enum.Enum):
    organisation = "organisation"
    person = "person"
    place = "place"


class RunStatus(str, enum.Enum):
    running = "running"
    success = "success"
    partial = "partial"
    failed = "failed"


# --------------------------------------------------------------------------- reference data
class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    keywords: Mapped[list] = mapped_column(JSON, default=list)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Country(Base):
    __tablename__ = "countries"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(8), unique=True)   # ISO 3166 alpha-2, or "EU"
    name: Mapped[str] = mapped_column(String(128))
    region: Mapped[str | None] = mapped_column(String(64))


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(256))
    type: Mapped[str] = mapped_column(String(16))         # rss | api | page
    url: Mapped[str] = mapped_column(Text)
    licence: Mapped[str] = mapped_column(String(32))      # open | headlines_only | non_commercial
    country_code: Mapped[str | None] = mapped_column(String(8))
    reliability: Mapped[float] = mapped_column(Float, default=0.7)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    # health tracking (filled by the collector in Phase 2)
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_status: Mapped[str | None] = mapped_column(String(256))
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    etag: Mapped[str | None] = mapped_column(String(256))
    last_modified: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    articles: Mapped[list["Article"]] = relationship(back_populates="source")


class Entity(Base):
    """Organisations, people and places mentioned in articles."""
    __tablename__ = "entities"
    __table_args__ = (UniqueConstraint("normalised", "kind", name="uq_entity_norm_kind"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(256))
    normalised: Mapped[str] = mapped_column(String(256), index=True)
    kind: Mapped[EntityKind] = mapped_column(Enum(EntityKind))
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --------------------------------------------------------------------------- articles
class Article(Base):
    __tablename__ = "articles"
    __table_args__ = (
        Index("ix_articles_published", "published_at"),
        Index("ix_articles_title_hash", "title_hash"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"), index=True)
    url: Mapped[str] = mapped_column(Text)                         # as published
    canonical_url: Mapped[str] = mapped_column(Text)               # cleaned (no tracking params)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 of canonical_url
    title: Mapped[str] = mapped_column(Text)
    title_hash: Mapped[str] = mapped_column(String(64))            # for near-duplicate checks
    summary: Mapped[str | None] = mapped_column(Text)              # feed summary / snippet
    content: Mapped[str | None] = mapped_column(Text)              # full text only if permitted
    content_access: Mapped[ContentAccess] = mapped_column(Enum(ContentAccess),
                                                          default=ContentAccess.snippet)
    language: Mapped[str | None] = mapped_column(String(8))
    author: Mapped[str | None] = mapped_column(String(256))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # original date
    published_at_estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    primary_category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    topic_id: Mapped[int | None] = mapped_column(ForeignKey("topics.id"), index=True)
    duplicate_of_id: Mapped[int | None] = mapped_column(ForeignKey("articles.id"))
    importance: Mapped[float] = mapped_column(Float, default=0.0)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary)  # float32 vector (Phase 4)
    embedding_model: Mapped[str | None] = mapped_column(String(64))  # model that made the vector
    content_trimmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Link contains a personal identifier (e.g. a PAN in a SEBI order URL): never publish the link.
    link_has_identifier: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    # Why the article was left out of topics (e.g. "shopping", "horoscope"); checked once, not every run.
    topic_excluded: Mapped[str | None] = mapped_column(String(32))

    source: Mapped[Source] = relationship(back_populates="articles")
    topic: Mapped["Topic | None"] = relationship(back_populates="articles")


class ArticleCategory(Base):
    __tablename__ = "article_categories"
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), primary_key=True)
    score: Mapped[float] = mapped_column(Float, default=1.0)
    method: Mapped[str] = mapped_column(String(32), default="keyword")  # keyword | embedding | manual


class ArticleCountry(Base):
    __tablename__ = "article_countries"
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    country_id: Mapped[int] = mapped_column(ForeignKey("countries.id"), primary_key=True)
    mentions: Mapped[int] = mapped_column(Integer, default=1)


class ArticleEntity(Base):
    __tablename__ = "article_entities"
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True)
    entity_id: Mapped[int] = mapped_column(ForeignKey("entities.id"), primary_key=True)
    mentions: Mapped[int] = mapped_column(Integer, default=1)


# --------------------------------------------------------------------------- intelligence
class Topic(Base):
    """A group of related articles about one development, across sources."""
    __tablename__ = "topics"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    article_count: Mapped[int] = mapped_column(Integer, default=0)
    source_count: Mapped[int] = mapped_column(Integer, default=0)
    importance: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    has_conflicts: Mapped[bool] = mapped_column(Boolean, default=False)
    centroid: Mapped[bytes | None] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(16), default="active")   # active | dormant | merged

    articles: Mapped[list[Article]] = relationship(back_populates="topic")


class TopicRelation(Base):
    """Links between topics that look unrelated but share entities or meaning."""
    __tablename__ = "topic_relations"
    __table_args__ = (UniqueConstraint("topic_a_id", "topic_b_id", "relation", name="uq_topic_rel"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_a_id: Mapped[int] = mapped_column(ForeignKey("topics.id"))
    topic_b_id: Mapped[int] = mapped_column(ForeignKey("topics.id"))
    relation: Mapped[str] = mapped_column(String(32))   # shared_entity | similar | follow_up
    score: Mapped[float] = mapped_column(Float, default=0.0)
    evidence: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Conflict(Base):
    """Different sources reporting different values for the same thing."""
    __tablename__ = "conflicts"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id"), index=True)
    field: Mapped[str] = mapped_column(String(64))      # e.g. "records affected", "date"
    details: Mapped[list] = mapped_column(JSON)         # [{article_id, value}, ...]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Assessment(Base):
    """Intelligence assessment for one topic. Structured as the brief requires."""
    __tablename__ = "assessments"

    id: Mapped[int] = mapped_column(primary_key=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id"), index=True)
    headline: Mapped[str] = mapped_column(Text)
    executive_summary: Mapped[str | None] = mapped_column(Text)
    what_happened: Mapped[str | None] = mapped_column(Text)
    when_happened: Mapped[str | None] = mapped_column(Text)
    where_happened: Mapped[str | None] = mapped_column(Text)
    why_important: Mapped[str | None] = mapped_column(Text)
    key_actors: Mapped[list] = mapped_column(JSON, default=list)
    industries: Mapped[list] = mapped_column(JSON, default=list)
    risks: Mapped[list] = mapped_column(JSON, default=list)
    opportunities: Mapped[list] = mapped_column(JSON, default=list)
    implications: Mapped[list] = mapped_column(JSON, default=list)
    supporting_article_ids: Mapped[list] = mapped_column(JSON, default=list)
    ai_provider: Mapped[str] = mapped_column(String(32), default="none")
    ai_model: Mapped[str | None] = mapped_column(String(128))
    unsupported_flags: Mapped[list] = mapped_column(JSON, default=list)  # names/numbers not in sources
    # Fingerprint of the articles this assessment was built from; rebuilt only when it changes.
    based_on: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    statements: Mapped[list["Statement"]] = relationship(back_populates="assessment",
                                                         cascade="all, delete-orphan")


class Statement(Base):
    """One labelled statement: fact, claim or AI assessment, with its sources."""
    __tablename__ = "statements"

    id: Mapped[int] = mapped_column(primary_key=True)
    assessment_id: Mapped[int] = mapped_column(ForeignKey("assessments.id", ondelete="CASCADE"), index=True)
    label: Mapped[StatementLabel] = mapped_column(Enum(StatementLabel))
    text: Mapped[str] = mapped_column(Text)
    article_ids: Mapped[list] = mapped_column(JSON, default=list)
    attributed_to: Mapped[str | None] = mapped_column(String(256))   # e.g. "BleepingComputer"

    assessment: Mapped[Assessment] = relationship(back_populates="statements")


class TrendPoint(Base):
    """Daily count of a term (entity, keyword, category) for trend detection."""
    __tablename__ = "trend_points"
    __table_args__ = (UniqueConstraint("term", "term_type", "day", name="uq_trend_point"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    term: Mapped[str] = mapped_column(String(256), index=True)
    term_type: Mapped[str] = mapped_column(String(32))     # entity | keyword | category
    day: Mapped[date] = mapped_column(Date, index=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
    baseline: Mapped[float | None] = mapped_column(Float)  # rolling average
    score: Mapped[float | None] = mapped_column(Float)     # how unusual today is


# --------------------------------------------------------------------------- operations
class DailyReport(Base):
    __tablename__ = "daily_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_date: Mapped[date] = mapped_column(Date, unique=True)
    html: Mapped[str] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)
    topic_ids: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    emailed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_status: Mapped[str | None] = mapped_column(String(256))


class CollectionRun(Base):
    """One run of the collector, per source, for health and audit."""
    __tablename__ = "collection_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("sources.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus), default=RunStatus.running)
    items_found: Mapped[int] = mapped_column(Integer, default=0)
    items_new: Mapped[int] = mapped_column(Integer, default=0)
    items_duplicate: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text)
