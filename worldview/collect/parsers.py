"""Turn a downloaded feed or API response into a list of RawItems.

Each source uses one parser, named in sources.yaml (`parser:`). RSS and Atom
sources default to "feed". Add a new API by writing one function here and
registering it in PARSERS.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone, tzinfo
from typing import Callable

import feedparser

from worldview.collect.normalise import (clean_text, has_zone, parse_iso_date, parse_loose_date,
                                         struct_to_datetime)

SUMMARY_MAX_CHARS = 1200


class ParseError(ValueError):
    pass


@dataclass
class RawItem:
    url: str
    title: str
    summary: str | None = None
    published_at: datetime | None = None
    author: str | None = None
    language: str | None = None


def parse_feed(body: bytes, base_url: str = "", default_tz: tzinfo = timezone.utc) -> list[RawItem]:
    """RSS 0.9x/1.0/2.0 and Atom (also arXiv's API, which returns Atom).

    default_tz is the source's own time zone, applied to dates that state none
    (for example RBI publishes Indian times without a zone).
    """
    parsed = feedparser.parse(body, response_headers={"content-location": base_url})
    if parsed.bozo and not parsed.entries:
        raise ParseError(f"not a valid feed: {parsed.get('bozo_exception')!r}")
    lang = (parsed.feed.get("language") or "")[:8] or None
    items: list[RawItem] = []
    for e in parsed.entries:
        link = e.get("link") or ""
        title = clean_text(e.get("title"))
        if not link or not title:
            continue  # an item without a link or title cannot be cited
        summary = e.get("summary") or e.get("description")
        raw_date = (dict.get(e, "published") or dict.get(e, "updated") or dict.get(e, "pubdate")
                    or dict.get(e, "dc_date"))
        # dict.get avoids feedparser's deprecated updated->published fallback mapping
        published = struct_to_datetime(dict.get(e, "published_parsed") or dict.get(e, "updated_parsed"))
        if published is None:
            published = parse_loose_date(raw_date)
        if published is not None and default_tz is not timezone.utc and not has_zone(raw_date):
            # The parsers assumed UTC; the wall-clock time is really in the source's zone.
            published = published.replace(tzinfo=default_tz).astimezone(timezone.utc)
        items.append(RawItem(
            url=link.strip(),
            title=title,
            summary=clean_text(summary, SUMMARY_MAX_CHARS),
            published_at=published,
            author=clean_text(e.get("author")),
            language=lang,
        ))
    return items


def parse_cisa_kev(body: bytes, base_url: str = "", default_tz: tzinfo = timezone.utc) -> list[RawItem]:
    """CISA Known Exploited Vulnerabilities catalog (JSON). One item per CVE."""
    try:
        data = json.loads(body)
        vulns = data["vulnerabilities"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ParseError(f"unexpected CISA KEV format: {exc}") from exc
    items: list[RawItem] = []
    for v in vulns:
        cve = v.get("cveID")
        if not cve:
            continue
        added = parse_iso_date(v.get("dateAdded"))
        title = f"{cve}: {v.get('vendorProject', '')} {v.get('product', '')} - {v.get('vulnerabilityName', '')}".strip()
        summary_parts = [v.get("shortDescription"), f"Required action: {v.get('requiredAction')}" if v.get("requiredAction") else None,
                         f"Federal due date: {v.get('dueDate')}" if v.get("dueDate") else None,
                         "Known ransomware use: yes" if v.get("knownRansomwareCampaignUse") == "Known" else None]
        items.append(RawItem(
            url=f"https://nvd.nist.gov/vuln/detail/{cve}",
            title=title,
            summary=clean_text(" ".join(p for p in summary_parts if p), SUMMARY_MAX_CHARS),
            published_at=added,
            language="en",
        ))
    # Newest first so a capped run keeps the latest additions.
    items.sort(key=lambda i: i.published_at or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return items


PARSERS: dict[str, Callable[..., list[RawItem]]] = {
    "feed": parse_feed,
    "cisa_kev": parse_cisa_kev,
}
