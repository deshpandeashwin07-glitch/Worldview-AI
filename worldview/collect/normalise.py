"""Cleaning helpers: canonical URLs, hashes, plain text, dates."""

from __future__ import annotations

import calendar
import hashlib
import html
import re
from datetime import datetime, timedelta, timezone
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


# Date formats seen in Indian government and regulator feeds that feedparser
# does not understand (for example SEBI and RBI). Tried in order.
FALLBACK_DATE_FORMATS = [
    "%d %b, %Y", "%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%d %B, %Y", "%d %B %Y",
    "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y",
    "%a, %d %b %Y %H:%M:%S", "%a, %d %b %Y %H:%M", "%d %b %Y %H:%M:%S", "%b %d, %Y %H:%M:%S",
    "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S",
]


def parse_loose_date(value: str | None) -> datetime | None:
    """Best-effort parse of a non-standard date string. Assumes UTC when no zone is given."""
    if not value:
        return None
    text = re.sub(r"\s+", " ", value).strip()
    tz = timezone.utc
    zone = re.search(r"\s+(GMT|UTC|IST|[+-]\d{2}:?\d{2})$", text)
    if zone:
        text = text[: zone.start()]
        z = zone.group(1)
        if z == "IST":
            tz = timezone(timedelta(hours=5, minutes=30))
        elif z[0] in "+-":
            sign = 1 if z[0] == "+" else -1
            hh, mm = int(z[1:3]), int(z[-2:])
            tz = timezone(sign * timedelta(hours=hh, minutes=mm))
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text)             # 1st -> 1
    for fmt in FALLBACK_DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz).astimezone(timezone.utc)
        except ValueError:
            continue
    return parse_iso_date(text)


# Personal identifiers that must never be stored or published (DPDP Act).
_PAN_RE = re.compile(r"\b[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]\b")
_AADHAAR_RE = re.compile(r"\b([2-9][0-9]{3})[ -]?([0-9]{4})[ -]?([0-9]{4})\b")
_AADHAAR_CONTEXT_RE = re.compile(r"aadhaa?r|\buid\b|uidai", re.IGNORECASE)
AADHAAR_CONTEXT_CHARS = 40

# Verhoeff check-digit tables (Aadhaar numbers end in a Verhoeff check digit).
_V_D = [[0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],
        [4,0,1,2,3,9,5,6,7,8],[5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],
        [8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0]]
_V_P = [[0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],
        [9,4,5,3,1,2,6,8,7,0],[4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8]]


def verhoeff_valid(number: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _V_D[c][_V_P[i % 8][int(ch)]]
    return c == 0


def _aadhaar_sub(match: re.Match) -> str:
    digits = "".join(match.groups())
    text = match.string
    window = text[max(0, match.start() - AADHAAR_CONTEXT_CHARS): match.end() + AADHAAR_CONTEXT_CHARS]
    # Only a 12-digit number that passes the check digit AND sits next to the word
    # Aadhaar/UID is treated as one; figures in tables are left alone.
    if verhoeff_valid(digits) and _AADHAAR_CONTEXT_RE.search(window):
        return "[Aadhaar removed]"
    return match.group(0)


def redact_identifiers(text: str | None) -> str | None:
    """Replace Indian PAN numbers, and Aadhaar numbers named as such, with a placeholder."""
    if not text:
        return text
    text = _PAN_RE.sub("[PAN removed]", text)
    return _AADHAAR_RE.sub(_aadhaar_sub, text)


_ZONE_RE = re.compile(r"(\b(GMT|UTC|UT|Z|IST|[ECMP][SD]T)|[+-]\d{2}:?\d{2})\s*$")


def has_zone(raw_date: str | None) -> bool:
    """True when a date string states its time zone."""
    if not raw_date:
        return False
    s_ = raw_date.strip()
    return bool(_ZONE_RE.search(s_)) or bool(re.search(r"T\d{2}:\d{2}(:\d{2})?(\.\d+)?Z$", s_))


def parse_tz(value: str | None) -> timezone:
    """'+05:30' -> timezone(+5:30). Empty or 'UTC' -> UTC."""
    if not value or value.upper() == "UTC":
        return timezone.utc
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", value.strip())
    if not m:
        raise ValueError(f"time zone must look like +05:30, got '{value}'")
    sign = 1 if m.group(1) == "+" else -1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


_PAN_ANYCASE_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{3}[ABCFGHJLPTabcfghjlpt][A-Za-z][0-9]{4}[A-Za-z](?![A-Za-z0-9])")


def link_has_identifier(url: str | None) -> bool:
    """True if a link contains something shaped like a PAN (any letter case).

    Links are kept unchanged (they are the citation), but such articles are
    flagged so reports and the newsletter never publish the link.
    """
    return bool(url and _PAN_ANYCASE_RE.search(url))
