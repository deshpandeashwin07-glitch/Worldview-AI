"""Rules every output (dashboard, reports, newsletter) must go through.

Keeping them in one place means a new output cannot forget them.
"""

from __future__ import annotations

from worldview.collect.normalise import link_has_identifier, redact_identifiers
from worldview.db import models


def public_link(article: models.Article) -> str | None:
    """The link to show, or None when the link must not be published.

    A link containing a personal identifier (e.g. a PAN in a SEBI order URL)
    is never shown; the item is cited by source name and date instead.
    The check is repeated here in case an article was stored before flagging.
    """
    if article.link_has_identifier or link_has_identifier(article.url):
        return None
    return article.url


def public_text(text: str | None) -> str | None:
    """Text safe to publish: identifiers removed again as a last line of defence."""
    return redact_identifiers(text)


def citation(article: models.Article, source_name: str) -> str:
    """Plain-text citation: 'Source, 1 Dec 2026' plus the link when it may be shown."""
    dt = article.published_at
    when = f"{dt.day} {dt:%b %Y}" if dt else "date unknown"   # %-d is not portable to Windows
    link = public_link(article)
    return f"{source_name}, {when}" + (f" - {link}" if link else " (link withheld: contains personal data)")
