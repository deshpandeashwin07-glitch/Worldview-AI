import httpx
import pytest

from worldview.collect.fetcher import Fetcher, RobotsDisallowed, RobotsUnavailable
from worldview.collect.robots import RobotsRules, product_token

TOKEN = "worldviewai"


def allowed(robots, url):
    return RobotsRules.parse(robots).decide(TOKEN, url).allowed


def test_product_token():
    assert product_token("WorldviewAI/0.1 (research aggregator)") == "worldviewai"


def test_longest_match_wins_over_order():
    # Python's built-in parser would block this feed because Disallow comes first.
    robots = "User-agent: *\nDisallow: /\nAllow: /headlines.atom\n"
    assert allowed(robots, "https://ex.com/headlines.atom")
    assert not allowed(robots, "https://ex.com/news/story")


def test_allow_wins_a_tie():
    assert allowed("User-agent: *\nDisallow: /feed\nAllow: /feed\n", "https://ex.com/feed")


def test_wildcards_and_end_anchor():
    robots = "User-agent: *\nDisallow: /*.json$\nDisallow: /search*q=\n"
    assert not allowed(robots, "https://ex.com/files/data.json")
    assert allowed(robots, "https://ex.com/files/data.json.html")
    assert not allowed(robots, "https://ex.com/search?q=x")


def test_specific_group_beats_star():
    robots = "User-agent: *\nDisallow: /\n\nUser-agent: WorldviewAI\nAllow: /\n"
    assert allowed(robots, "https://ex.com/anything")
    robots2 = "User-agent: *\nAllow: /\n\nUser-agent: worldviewai\nDisallow: /private\n"
    assert not allowed(robots2, "https://ex.com/private/x")
    assert allowed(robots2, "https://ex.com/public")   # only our group applies, and it allows this


def test_grouped_agents_share_rules_and_empty_disallow_allows():
    robots = "User-agent: a\nUser-agent: *\nDisallow: /x\n\nUser-agent: b\nDisallow:\n"
    assert not allowed(robots, "https://ex.com/x/1")
    assert RobotsRules.parse(robots).decide("b", "https://ex.com/x/1").allowed


def test_query_strings_are_matched():
    robots = "User-agent: *\nDisallow: /api/query?search_query=secret\n"
    assert not allowed(robots, "https://ex.com/api/query?search_query=secret&x=1")
    assert allowed(robots, "https://ex.com/api/query?search_query=cat:cs.AI")


def test_decision_explains_rule():
    d = RobotsRules.parse("User-agent: *\nDisallow: /private\n").decide(TOKEN, "https://ex.com/private/a")
    assert d.rule == "Disallow: /private" and d.group == "*"


def _fetcher(handler):
    return Fetcher("WorldviewAI/0.1", retries=0, backoff_seconds=0, transport=httpx.MockTransport(handler))


@pytest.mark.parametrize("status,exc,text", [
    (403, RobotsUnavailable, "refuses automated access"),
    (503, RobotsUnavailable, "retry next run"),
])
def test_robots_status_handling(status, exc, text):
    f = _fetcher(lambda r: httpx.Response(status) if r.url.path == "/robots.txt" else httpx.Response(200, content=b"ok"))
    with pytest.raises(exc, match=text):
        f.fetch("https://ex.com/feed")


def test_robots_timeout_is_unavailable_not_forbidden():
    def handler(r):
        if r.url.path == "/robots.txt":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(200, content=b"ok")
    with pytest.raises(RobotsUnavailable, match="could not be read"):
        _fetcher(handler).fetch("https://ex.com/feed")


def test_robots_rule_forbids_with_reason():
    f = _fetcher(lambda r: httpx.Response(200, text="User-agent: *\nDisallow: /feed") if r.url.path == "/robots.txt"
                 else httpx.Response(200, content=b"ok"))
    with pytest.raises(RobotsDisallowed, match="Disallow: /feed"):
        f.fetch("https://ex.com/feed")
