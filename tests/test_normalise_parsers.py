import json

import pytest

from worldview.collect.normalise import canonical_url, clean_text, normalise_title, title_hash
from worldview.collect.parsers import PARSERS, ParseError, parse_cisa_kev, parse_feed
from worldview.config import VALID_PARSERS

RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title><language>en-gb</language>
<item><title>Ransomware hits &amp; disrupts hospital</title><link>https://ex.com/a?utm_source=rss</link>
<description>&lt;p&gt;Hospital &lt;b&gt;services&lt;/b&gt; disrupted.&lt;/p&gt;</description>
<pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>No link item</title></item>
<item><title>No date item</title><link>https://ex.com/b</link></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>arXiv</title>
<entry><title>  A Study of
 Agents </title><link href="http://arxiv.org/abs/2612.00001v1"/><id>x</id>
<updated>2026-11-30T18:00:00Z</updated><published>2026-11-30T18:00:00Z</published>
<summary>We study agents.</summary><author><name>A. Author</name></author></entry></feed>"""


def test_parsers_registry_matches_config():
    assert set(PARSERS) == VALID_PARSERS


def test_canonical_url_strips_tracking_and_normalises():
    assert canonical_url("HTTP://Ex.com/News/a/?utm_source=x&id=5&fbclid=1#top") == "https://ex.com/News/a?id=5"
    assert canonical_url("https://ex.com/a?b=2&a=1") == canonical_url("https://ex.com/a?a=1&b=2")


def test_title_normalisation_ignores_publisher_suffix_and_punctuation():
    assert normalise_title("Big Bank Buys Fintech - BBC News") == "big bank buys fintech"
    assert title_hash("Big bank buys fintech!") == title_hash("Big Bank Buys Fintech | Reuters")


def test_clean_text_strips_html_and_truncates():
    assert clean_text("<p>Hello&nbsp;<b>world</b></p><script>x()</script>") == "Hello world"
    assert clean_text("") is None
    assert clean_text("one two three four", max_chars=9).endswith("…")


def test_parse_rss():
    items = parse_feed(RSS)
    assert [i.title for i in items] == ["Ransomware hits & disrupts hospital", "No date item"]
    first = items[0]
    assert first.summary == "Hospital services disrupted."
    assert first.published_at.isoformat() == "2026-11-30T10:00:00+00:00"
    assert first.language == "en-gb"
    assert items[1].published_at is None


def test_parse_atom_arxiv():
    (item,) = parse_feed(ATOM)
    assert item.title == "A Study of Agents"
    assert item.url == "http://arxiv.org/abs/2612.00001v1"
    assert item.author == "A. Author"


def test_parse_feed_rejects_garbage():
    with pytest.raises(ParseError):
        parse_feed(b"<html><body>Not a feed</body></html>")


def test_parse_cisa_kev_newest_first():
    body = json.dumps({"vulnerabilities": [
        {"cveID": "CVE-2026-1", "vendorProject": "Acme", "product": "VPN", "vulnerabilityName": "RCE",
         "dateAdded": "2026-11-01", "shortDescription": "Remote code execution.", "requiredAction": "Patch.",
         "dueDate": "2026-11-22", "knownRansomwareCampaignUse": "Known"},
        {"cveID": "CVE-2026-2", "vendorProject": "Foo", "product": "Bar", "vulnerabilityName": "Auth bypass",
         "dateAdded": "2026-11-29", "shortDescription": "Bypass."},
    ]}).encode()
    items = parse_cisa_kev(body)
    assert [i.title.split(":")[0] for i in items] == ["CVE-2026-2", "CVE-2026-1"]
    assert items[1].url == "https://nvd.nist.gov/vuln/detail/CVE-2026-1"
    assert "Known ransomware use: yes" in items[1].summary
    with pytest.raises(ParseError):
        parse_cisa_kev(b'{"nope": 1}')


@pytest.mark.parametrize("raw,expected", [
    ("28 Nov, 2026", "2026-11-28T00:00:00+00:00"),
    ("Nov 28, 2026", "2026-11-28T00:00:00+00:00"),
    ("28-11-2026", "2026-11-28T00:00:00+00:00"),
    ("November 27th, 2026", "2026-11-27T00:00:00+00:00"),
    ("2026-11-28 10:00:00 IST", "2026-11-28T04:30:00+00:00"),
    ("Fri, 28 Nov 2026 18:30:00 +0530", "2026-11-28T13:00:00+00:00"),
])
def test_loose_dates(raw, expected):
    from worldview.collect.normalise import parse_loose_date
    assert parse_loose_date(raw).isoformat() == expected


def test_feed_with_nonstandard_date_gets_real_date():
    body = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>SEBI</title>'
            b'<item><title>Order</title><link>https://ex.gov/o</link><pubDate>28 Nov, 2026</pubDate></item>'
            b'</channel></rss>')
    (item,) = parse_feed(body)
    assert item.published_at.isoformat() == "2026-11-28T00:00:00+00:00"


def test_pan_and_aadhaar_are_removed():
    from worldview.collect.normalise import redact_identifiers
    out = redact_identifiers("Order against X (PAN: AAACU1234K); Aadhaar 2345 6789 0123; in 2026 2027")
    assert "AAACU1234K" not in out and "2345 6789 0123" not in out
    assert "[PAN removed]" in out and "2026 2027" in out
