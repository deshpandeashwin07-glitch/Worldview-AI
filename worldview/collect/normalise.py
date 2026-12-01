"""Cleaning helpers: canonical URLs, hashes, plain text, dates."""

from __future__ import annotations

import calendar
import hashlib
import html
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Query parameters that only track clicks; removing them lets us spot the same
# article shared with different tracking links.
TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "ref", "ref_src",
    "cmpid", "ncid", "sr_share", "taid", "yptr", "__twitter_impression", "guccounter",
    "src", "source", "rss", "feed", "partner",
}
TRACKING_PREFIXES = ("utm_", "at_", "_hs", "pk_", "mkt_")


def canonical_url(url: str) -> str:
    """Lower-case scheme/host, drop fragments, tracking params and trailing slash."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    if scheme == "http":
        scheme = "https"  # same article is often linked both ways
    host = parts.netloc.lower()
    if host.endswith(":443") or host.endswith(":80"):
        host = host.rsplit(":", 1)[0]
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in TRACKING_PARAMS and not k.lower().startswith(TRACKING_PREFIXES)]
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    return urlunsplit((scheme, host, path, urlencode(sorted(query)), ""))


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalise_title(title: str) -> str:
    """Lower-case, strip punctuation and a trailing ' - Publisher' suffix."""
    t = title.lower().strip()
    t = re.sub(r"\s+[-|–—]\s+[^-|–—]{2,40}$", "", t)   # "Headline - BBC News"
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def title_hash(title: str) -> str:
    return sha256(normalise_title(title))


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "iframe"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in self.SKIP:
            self._skip += 1
        elif tag in {"p", "br", "li", "div"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip:
            self.parts.append(data)


def clean_text(raw: str | None, max_chars: int | None = None) -> str | None:
    """HTML to single-spaced plain text. Returns None for empty input."""
    if not raw:
        return None
    parser = _TextExtractor()
    try:
        parser.feed(raw)
        parser.close()
        text = "".join(parser.parts)
    except Exception:  # malformed HTML: fall back to crude tag removal
        text = re.sub(r"<[^>]+>", " ", raw)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    if not text:
        return None
    if max_chars and len(text) > max_chars:
        cut = text[:max_chars].rsplit(" ", 1)[0]
        text = cut + " …"
    return text


def struct_to_datetime(st) -> datetime | None:  # noqa: ANN001
    """feedparser gives UTC time.struct_time; convert to aware datetime."""
    if not st:
        return None
    try:
        return datetime.fromtimestamp(calendar.timegm(st), tz=timezone.utc)
    except (OverflowError, ValueError, TypeError):
        return None


def parse_iso_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
