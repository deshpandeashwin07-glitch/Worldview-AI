"""Rule-based assessments for topics: labelled statements and conflicting figures. No AI.

For each active topic with articles from at least two sources (or any topic
when `min_sources=1`), we build one Assessment:

- Statements come from the opening sentences of each member's feed summary
  (or its headline when there is no summary). Sentences from different
  sources that say the same thing (most of their words shared) are merged.
  * fact  - stated by two or more DIFFERENT sources (corroborated). The
            label means corroborated, not proven.
  * claim - stated by one source only, always attributed ("per <source>").
  * assessment - the system's own observations (coverage, differing
            figures). These are analysis, never presented as reporting.
- Conflicts: numbers with the same unit ("5 million customers", "28 killed")
  that different sources report differently. Figures often change as a story
  develops, so each value keeps its source and time, and the wording says
  "sources report different figures", not "someone is wrong".

Statements quote short feed snippets and are for internal research. Anything
published (newsletter) must use our own wording plus links (see publish.py).
Nothing is invented: when an article has no snippet, only its headline is used.

Assessments are rebuilt only when the topic's set of articles changes; the
previous statements and conflicts for that topic are replaced (they are
generated text, not collected data).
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
from worldview.intel.text import stem, words
from worldview.publish import public_text

log = logging.getLogger(__name__)

SENTENCES_PER_ARTICLE = 2
SAME_STATEMENT = 0.5          # share of words two sentences need in common to be "the same statement"
MAX_STATEMENTS = 12

_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'“])")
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


def sentences(text: str | None, limit: int = SENTENCES_PER_ARTICLE) -> list[str]:
    if not text:
        return []
    parts = [p.strip() for p in _SENT_RE.split(text.strip()) if len(p.strip()) > 20]
    return parts[:limit]


def _overlap(a: set[str], b: set[str]) -> float:
    return len(a & b) / max(min(len(a), len(b)), 1)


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


def build_statements(arts: list[models.Article], source_names: dict[int, str]) -> list[dict]:
    """Merge equivalent sentences across sources and label them fact (2+ sources) or claim."""
    groups: list[dict] = []
    for a in sorted(arts, key=lambda x: (x.published_at or datetime.min, x.id)):
        sents = sentences(a.summary) or [a.title]
        for sent in sents:
            sent = public_text(sent) or ""
            toks = {stem(w) for w in words(sent)}
            if len(toks) < 3:
                continue
            for g in groups:
                if _overlap(toks, g["tokens"]) >= SAME_STATEMENT:
                    g["sources"].add(a.source_id)
                    g["article_ids"].append(a.id)
                    break
            else:
                groups.append({"text": sent, "tokens": toks, "sources": {a.source_id}, "article_ids": [a.id],
                               "first_source": a.source_id})
    groups.sort(key=lambda g: (-len(g["sources"]), g["article_ids"][0]))
    out = []
    for g in groups[:MAX_STATEMENTS]:
        corroborated = len(g["sources"]) >= 2
        out.append({
            "label": models.StatementLabel.fact if corroborated else models.StatementLabel.claim,
            "text": g["text"],
            "article_ids": g["article_ids"],
            "attributed_to": ", ".join(sorted(source_names.get(x, "?") for x in g["sources"]))[:256],
        })
    return out


def _fingerprint(arts: list[models.Article]) -> str:
    return hashlib.sha256(",".join(str(a.id) for a in sorted(arts, key=lambda a: a.id)).encode()).hexdigest()


def _when(arts: list[models.Article]) -> str | None:
    dates = sorted(a.published_at for a in arts if a.published_at)
    if not dates:
        return None
    first, last = dates[0], dates[-1]
    fmt = lambda d: f"{d.day} {d:%b %Y %H:%M} UTC"     # noqa: E731 (portable: no %-d)
    return f"First reported {fmt(first)}" + (f"; latest report {fmt(last)}" if last != first else "")


def assess_topics(factory: sessionmaker[Session], min_sources: int = 2, now: datetime | None = None) -> AssessSummary:
    now = now or datetime.now(timezone.utc)
    summary = AssessSummary()
    with session_scope(factory) as s:
        source_names = {r.id: r.name for r in s.scalars(select(models.Source))}
        country_names = {c.id: c.name for c in s.scalars(select(models.Country))}
        topics = s.scalars(select(models.Topic).where(models.Topic.status == "active",
                                                      models.Topic.source_count >= min_sources)).all()
        for t in topics:
            arts = s.scalars(select(models.Article).where(models.Article.topic_id == t.id)).all()
            if not arts:
                continue
            fp = _fingerprint(arts)
            existing = s.scalar(select(models.Assessment).where(models.Assessment.topic_id == t.id)
                                .order_by(models.Assessment.id.desc()).limit(1))
            if existing is not None and existing.based_on == fp:
                summary.unchanged += 1
                continue
            _build_one(s, t, arts, existing, fp, source_names, country_names, summary)
            summary.built += 1
    log.info("Assessments: %d built, %d unchanged, %d topics with differing figures",
             summary.built, summary.unchanged, summary.conflicts)
    return summary


def _build_one(s: Session, t: models.Topic, arts: list[models.Article], existing, fp: str,
               source_names: dict, country_names: dict, summary: AssessSummary) -> None:
    statements = build_statements(arts, source_names)
    conflicts = find_conflicts(arts, source_names)

    countries = s.execute(select(models.ArticleCountry.country_id)
                          .where(models.ArticleCountry.article_id.in_([a.id for a in arts]))).scalars().all()
    where = ", ".join(sorted({country_names[c] for c in countries if c in country_names})) or None
    n_sources = len({a.source_id for a in arts})
    notes = [f"Covered by at least {n_sources} source{'s' if n_sources != 1 else ''} in this group "
             f"({len(arts)} article{'s' if len(arts) != 1 else ''}); related coverage may be grouped separately."]
    for unit, vals in conflicts.items():
        shown = "; ".join(f"{v['as_written']} ({v['source']})" for v in vals)
        notes.append(f"Sources report different figures for {unit}: {shown}. This may reflect updates over time.")

    a = existing or models.Assessment(topic_id=t.id, headline=t.title)
    a.headline = public_text(t.title) or t.title
    lead = next((st for st in statements if st["label"] == models.StatementLabel.fact), statements[0] if statements else None)
    a.executive_summary = (f"{lead['text']} (reported by {lead['attributed_to']})" if lead else None)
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
