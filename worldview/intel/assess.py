"""Rule-based briefs for topics: attributed reports, with no AI and no "fact" verdicts.

A laptop review found that merging similar sentences from different sources
and labelling the result FACT credited sources with details they did not
report (13 of 26). Word overlap cannot confirm that two sources say the same
thing, so this module no longer does that:

- Every statement is one source's own words (its headline, and the first
  clean sentence of its feed snippet), labelled CLAIM and attributed to it.
  Nothing is merged and nothing is labelled FACT. (`StatementLabel.fact` stays
  in the database model for a future, verified method.)
- ASSESSMENT statements are the system's own notes ("at least N feeds in this
  group"), never presented as reporting. Feeds are not the same as independent
  publishers (BBC World and BBC Technology are two feeds of one publisher).
- No executive summary is generated: a summary would imply agreement.
- Figure comparison ("5 million" vs "6 million") is DISABLED until it can tell
  a running total from one incident, killed from injured, and estimates from
  minimums. The functions stay for testing.

Text is cleaned first: abbreviations (Mr., U.S.) do not end sentences; feed
footers ("The post ... appeared first on ..."), "[...]" and cut-off sentences
are dropped. Briefs quote feed snippets and are for INTERNAL research only.

Briefs are rebuilt when a topic's articles or these rules change
(RULES_VERSION), replacing the previous generated rows for that topic.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from worldview.db import models
from worldview.db.session import session_scope
from worldview.publish import public_text

log = logging.getLogger(__name__)

RULES_VERSION = "4"           # bump when the rules change, so saved briefs are rebuilt
SENTENCES_PER_ARTICLE = 1
MAX_STATEMENTS = 24
CONFLICTS_ENABLED = False

_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'\u201c])")
_ABBREV = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|Prof|St|No|Gen|Lt|Col|Sgt|Rep|Sen|Gov|Inc|Ltd|Co|Corp|vs|etc|Jr|Sr|Rs|"
                     r"[A-Z](?:\.[A-Z])+)\.(?=\s)")
_FOOTER_RE = re.compile(r"\bThe post\b.*?\bappeared first on\b.*$|\[\s*(?:\.\.\.|\u2026)\s*\]|"
                        r"\b(?:Continue reading|Read more|Read the full story)\b.*$|"
                        r"^(?:Welcome to|Good morning|Hello and welcome|In today's newsletter|This is)\b[^.]*?"
                        r"\b(?:newsletter|briefing|edition)\b[^.]*\.|"
                        r"\bThis (?:article|story|post) (?:was |is )?(?:also |originally )?"
                        r"(?:published|appeared|appears|ran) in\b[^.]*\bnewsletter\b[^.]*\.?|"
                        r"\bThis (?:article|story|post) (?:is|was) crossposted from\b[^.]*\bnewsletter\b[^.]*\.?",  # IEEE
                        re.IGNORECASE | re.DOTALL)
_CUT_OFF_END = re.compile(r"(?:\.\.\.|\u2026|[,;:\-\u2013]|\b(?:and|or|but|the|a|an|of|to|in|on|for|with|"
                          r"by|at|from|as|that|which|who|its|their|his|her))\s*$", re.IGNORECASE)
_PLACEHOLDER = "\u2063"     # invisible marker used while splitting
_NUM = r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_SCALE = r"(?:\s*(million|billion|crore|lakh|thousand|mn|bn|cr))?"
FIGURE_RE = re.compile(
    rf"\b{_NUM}{_SCALE}\s*(%|(?:per cent|percent|people|persons|customers|users|records|accounts|patients|"
    r"employees|workers|jobs|killed|dead|deaths|injured|wounded|arrested|missing|organi[sz]ations|companies|"
    r"banks|devices|servers|sites|websites|vulnerabilit(?:y|ies)|flaws|credentials)\b)",
    re.IGNORECASE)
_SCALES = {"thousand": 1e3, "lakh": 1e5, "million": 1e6, "mn": 1e6, "crore": 1e7, "cr": 1e7,
           "billion": 1e9, "bn": 1e9}
_UNIT_GROUPS = {"dead": "killed", "deaths": "killed", "wounded": "injured", "per cent": "%", "percent": "%",
                "persons": "people", "websites": "sites", "vulnerability": "vulnerabilities", "flaws": "vulnerabilities",
                "organizations": "organisations", "accounts": "users"}


@dataclass
class AssessSummary:
    built: int = 0
    unchanged: int = 0
    conflicts: int = 0


_NEWSLETTER_OPENER_RE = re.compile(r"^\s*Everything you need to know\b[^.]*\.", re.IGNORECASE)


def clean_snippet(text: str | None, newsletter: bool = False) -> str:
    """Feed snippet without footers, '[...]' markers or newsletter introductions.

    newsletter=True (feeds marked `newsletter_feed`, e.g. Fortune) also drops an
    opening "Everything you need to know ..." line; other feeds keep it.
    """
    text = text or ""
    if newsletter:
        text = _NEWSLETTER_OPENER_RE.sub(" ", text)
    return re.sub(r"\s+", " ", _FOOTER_RE.sub(" ", text)).strip()


def sentences(text: str | None, limit: int = SENTENCES_PER_ARTICLE, complete: bool = False,
              newsletter: bool = False) -> list[str]:
    """Complete sentences only: abbreviations don't split, cut-off endings are dropped.

    complete=True (feeds whose snippets are whole sentences without a final full
    stop, e.g. The Hindu): the last part is kept without punctuation unless it
    shows signs of being cut off ("...", a trailing "and"/"the"/comma). No
    punctuation is ever added to the publisher's text.
    """
    text = clean_snippet(text, newsletter)
    if not text:
        return []
    protected = _ABBREV.sub(lambda m: m.group(0)[:-1] + _PLACEHOLDER, text)
    out = []
    parts = _SENT_RE.split(protected)
    for i, part in enumerate(parts):
        part = part.replace(_PLACEHOLDER, ".").strip()
        if len(part) <= 20 or part.endswith("...") or _CUT_OFF_END.search(part):
            continue          # too short, or cut off mid-sentence
        terminated = part.endswith((".", "!", "?", '"', "\u201d", "'"))
        if not terminated and not (complete and i == len(parts) - 1):
            continue
        out.append(part)
    return out[:limit]


def figures(text: str | None) -> list[tuple[str, float, str]]:
    """(unit, value, as written) for every figure with a unit."""
    out = []
    for m in FIGURE_RE.finditer(text or ""):
        num, scale, unit = m.group(1), (m.group(2) or "").lower(), m.group(3).lower()
        value = float(num.replace(",", "")) * _SCALES.get(scale, 1.0)
        unit = _UNIT_GROUPS.get(unit, unit)
        out.append((unit, value, m.group(0).strip()))
    return out


def find_conflicts(arts: list[models.Article], source_names: dict[int, str]) -> dict[str, list[dict]]:
    """unit -> per-source values, only where different sources report different values."""
    by_unit: dict[str, dict[int, dict]] = defaultdict(dict)
    for a in sorted(arts, key=lambda x: (x.published_at or datetime.min, x.id)):
        for unit, value, written in figures(f"{a.title}. {a.summary or ''}"):
            # Latest value per source wins (a source updating itself is not a conflict).
            by_unit[unit][a.source_id] = {"article_id": a.id, "source": source_names.get(a.source_id, "?"),
                                          "value": value, "as_written": written,
                                          "published_at": a.published_at.isoformat() if a.published_at else None}
    out = {}
    for unit, per_source in by_unit.items():
        if unit == "%":
            continue        # percentages usually describe different things; too noisy to call a conflict
        vals = sorted({round(d["value"], 6) for d in per_source.values()})
        if len(per_source) >= 2 and len(vals) >= 2 and (vals[-1] - vals[0]) > 0.01 * max(vals[-1], 1):
            out[unit] = list(per_source.values())
    return out


def build_statements(arts: list[models.Article], source_names: dict[int, str],
                     complete_sources: set[int] | None = None, newsletter_sources: set[int] | None = None) -> list[dict]:
    """Each source's own headline and first clean sentence, as attributed CLAIMs. Never merged.

    Every headline is always included; sentences are added (in article order)
    only while there is room under MAX_STATEMENTS, so no article disappears.
    """
    complete_sources = complete_sources or set()
    newsletter_sources = newsletter_sources or set()
    ordered = sorted(arts, key=lambda x: (x.published_at or datetime.min, x.id))
    seen: set = set()

    def item(a, text):
        text = (public_text(text) or "").strip()
        key = (a.source_id, text.lower())
        if len(text) < 10 or key in seen:
            return None
        seen.add(key)
        return {"label": models.StatementLabel.claim, "text": text, "article_ids": [a.id],
                "attributed_to": source_names.get(a.source_id, "?")[:256], "order": a.id}

    heads = {a.id: item(a, a.title) for a in ordered}
    room = max(MAX_STATEMENTS - sum(1 for h in heads.values() if h), 0)
    extra: dict[int, list] = {}
    for a in ordered:
        if room <= 0:
            break
        for sent in sentences(a.summary, complete=a.source_id in complete_sources,
                              newsletter=a.source_id in newsletter_sources):
            it = item(a, sent)
            if it and room > 0:
                extra.setdefault(a.id, []).append(it)
                room -= 1
    out = []
    for a in ordered:
        if heads[a.id]:
            out.append(heads[a.id])
        out.extend(extra.get(a.id, []))
    for o in out:
        o.pop("order", None)
    return out


def _fingerprint(arts: list[models.Article], complete_sources: set[int] | None = None,
                 newsletter_sources: set[int] | None = None) -> str:
    """Changes when the articles, their text, the rules or the feed settings that shape the brief change."""
    cs, ns = complete_sources or set(), newsletter_sources or set()
    parts = [RULES_VERSION] + [f"{a.id}:{int(a.source_id in cs)}{int(a.source_id in ns)}:{hashlib.sha256((a.title + (a.summary or '')).encode()).hexdigest()[:12]}"
                               for a in sorted(arts, key=lambda a: a.id)]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _when(arts: list[models.Article]) -> str | None:
    dates = sorted(a.published_at for a in arts if a.published_at)
    if not dates:
        return None
    first, last = dates[0], dates[-1]
    fmt = lambda d: f"{d.day} {d:%b %Y %H:%M} UTC"     # noqa: E731 (portable: no %-d)
    return f"Earliest article in this group {fmt(first)}" + (f"; latest {fmt(last)}" if last != first else "")


def feed_settings(s: Session, complete_keys: set[str] | None, newsletter_keys: set[str] | None):
    rows = list(s.scalars(select(models.Source)))
    return ({r.id for r in rows if r.key in (complete_keys or set())},
            {r.id for r in rows if r.key in (newsletter_keys or set())})


def assess_topics(factory: sessionmaker[Session], min_sources: int = 2, now: datetime | None = None,
                  complete_keys: set[str] | None = None, newsletter_keys: set[str] | None = None) -> AssessSummary:
    now = now or datetime.now(timezone.utc)
    summary = AssessSummary()
    with session_scope(factory) as s:
        source_names = {r.id: r.name for r in s.scalars(select(models.Source))}
        complete_sources, newsletter_sources = feed_settings(s, complete_keys, newsletter_keys)
        country_names = {c.id: c.name for c in s.scalars(select(models.Country))}
        topics = s.scalars(select(models.Topic).where(models.Topic.status == "active",
                                                      models.Topic.source_count >= min_sources)).all()
        for t in topics:
            arts = s.scalars(select(models.Article).where(models.Article.topic_id == t.id)).all()
            if not arts:
                continue
            fp = _fingerprint(arts, complete_sources, newsletter_sources)
            existing = s.scalar(select(models.Assessment).where(models.Assessment.topic_id == t.id)
                                .order_by(models.Assessment.id.desc()).limit(1))
            if existing is not None and existing.based_on == fp:
                summary.unchanged += 1
                continue
            _build_one(s, t, arts, existing, fp, source_names, country_names, summary, complete_sources,
                       newsletter_sources)
            summary.built += 1
    log.info("Briefs: %d built, %d unchanged, %d topics with possible figure differences",
             summary.built, summary.unchanged, summary.conflicts)
    return summary


def _build_one(s: Session, t: models.Topic, arts: list[models.Article], existing, fp: str,
               source_names: dict, country_names: dict, summary: AssessSummary,
               complete_sources: set[int] | None = None, newsletter_sources: set[int] | None = None) -> None:
    statements = build_statements(arts, source_names, complete_sources, newsletter_sources)
    conflicts = find_conflicts(arts, source_names) if CONFLICTS_ENABLED else {}

    countries = s.execute(select(models.ArticleCountry.country_id)
                          .where(models.ArticleCountry.article_id.in_([a.id for a in arts]))).scalars().all()
    where = ", ".join(sorted({country_names[c] for c in countries if c in country_names})) or None
    n_sources = len({a.source_id for a in arts})
    notes = [f"At least {n_sources} feed{'s' if n_sources != 1 else ''} in this group ({len(arts)} "
             f"article{'s' if len(arts) != 1 else ''}). Feeds are not necessarily independent publishers, and "
             f"related coverage may be grouped separately. Reports below are each source's own words, not verified."]
    for unit, vals in conflicts.items():
        shown = "; ".join(f"{v['as_written']} ({v['source']})" for v in vals)
        notes.append(f"Possible difference to check ({unit}): {shown}. May be different scope or an update.")

    a = existing or models.Assessment(topic_id=t.id, headline=t.title)
    a.headline = public_text(t.title) or t.title
    a.executive_summary = None      # a merged summary would imply that sources agree; not generated
    a.what_happened = a.headline
    a.when_happened = _when(arts)
    a.where_happened = where
    a.why_important = None          # needs analysis; left empty rather than invented (AI step, optional)
    a.supporting_article_ids = sorted(x.id for x in arts)
    a.ai_provider, a.ai_model = "none", None
    a.based_on = fp
    if existing is None:
        s.add(a)
        s.flush()
    else:
        s.execute(delete(models.Statement).where(models.Statement.assessment_id == a.id))
    for st in statements:
        s.add(models.Statement(assessment_id=a.id, label=st["label"], text=st["text"],
                               article_ids=st["article_ids"], attributed_to=st["attributed_to"]))
    for note in notes:
        s.add(models.Statement(assessment_id=a.id, label=models.StatementLabel.assessment, text=note,
                               article_ids=[], attributed_to="Worldview AI (rule-based)"))

    s.execute(delete(models.Conflict).where(models.Conflict.topic_id == t.id))
    for unit, vals in conflicts.items():
        s.add(models.Conflict(topic_id=t.id, field=unit, details=vals))
    t.has_conflicts = bool(conflicts)
    if conflicts:
        summary.conflicts += 1
