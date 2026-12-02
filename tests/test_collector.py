import httpx
import pytest
from sqlalchemy import func, select

from worldview.collect.fetcher import Fetcher, RobotsDisallowed, RobotsUnavailable
from worldview.collect.runner import collect
from worldview.db import models
from worldview.db.session import init_db, make_session_factory

UA = "WorldviewAI/test"


def rss(*items):
    body = "".join(
        f"<item><title>{t}</title><link>{l}</link><description>About {t}</description>"
        f"<pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate></item>" for t, l in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


class FakeWeb:
    """Serves canned responses per URL and records requests."""

    def __init__(self, pages: dict, robots: dict | None = None):
        self.pages, self.robots, self.calls = pages, robots or {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append(url)
        if request.url.path == "/robots.txt":
            host = request.url.host
            if host in self.robots:
                return httpx.Response(200, text=self.robots[host])
            return httpx.Response(404)
        page = self.pages.get(url)
        if callable(page):
            return page(request)
        if page is None:
            return httpx.Response(404)
        return httpx.Response(200, content=page)


@pytest.fixture
def setup(cfg):
    factory = make_session_factory(init_db(cfg))
    return cfg, factory


def make_fetcher(web):
    return Fetcher(UA, timeout=5, retries=2, backoff_seconds=0, transport=httpx.MockTransport(web))


def src_url(cfg, key):
    return next(s.url for s in cfg.sources if s.key == key)


def count_articles(factory):
    with factory() as s:
        return s.scalar(select(func.count()).select_from(models.Article))


def test_collect_stores_and_rerun_adds_no_duplicates(setup):
    cfg, factory = setup
    web = FakeWeb({src_url(cfg, "krebs"): rss(("Breach at bank", "https://krebsonsecurity.com/1"),
                                              ("Ransomware gang", "https://krebsonsecurity.com/2"))})
    summary = collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    assert summary.new_articles == 2 and not summary.failed
    again = collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    assert again.new_articles == 0 and again.outcomes[0].duplicates == 2
    assert count_articles(factory) == 2
    with factory() as s:
        art = s.scalars(select(models.Article)).first()
        assert art.published_at is not None and not art.published_at_estimated
        assert art.content_access == models.ContentAccess.snippet
        src = s.scalar(select(models.Source).where(models.Source.key == "krebs"))
        assert src.consecutive_failures == 0 and src.last_success_at is not None
        assert s.scalar(select(func.count()).select_from(models.CollectionRun)) == 2


def test_same_story_from_two_sources_is_linked_not_dropped(setup):
    cfg, factory = setup
    web = FakeWeb({
        src_url(cfg, "krebs"): rss(("Huge Data Breach at MegaBank", "https://krebsonsecurity.com/x")),
        src_url(cfg, "bleepingcomputer"): rss(("Huge data breach at MegaBank!", "https://www.bleepingcomputer.com/y")),
    })
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    collect(cfg, factory, only=["bleepingcomputer"], fetcher=make_fetcher(web), use_lock=False)
    with factory() as s:
        arts = s.scalars(select(models.Article).order_by(models.Article.id)).all()
    assert len(arts) == 2
    assert arts[1].duplicate_of_id == arts[0].id


def test_robots_disallow_blocks_source(setup):
    cfg, factory = setup
    web = FakeWeb({src_url(cfg, "krebs"): rss(("A", "https://krebsonsecurity.com/a"))},
                  robots={"krebsonsecurity.com": "User-agent: *\nDisallow: /"})
    summary = collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    assert summary.outcomes[0].status == "blocked"
    assert src_url(cfg, "krebs") not in web.calls          # the feed itself was never requested
    assert count_articles(factory) == 0


def test_robots_unreachable_means_do_not_fetch():
    def web(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(503)
        return httpx.Response(200, content=b"x")
    f = make_fetcher(web)
    with pytest.raises(RobotsUnavailable):
        f.fetch("https://example.com/feed")


def test_server_errors_are_retried_then_succeed():
    attempts = {"n": 0}
    def flaky(request):
        attempts["n"] += 1
        return httpx.Response(503) if attempts["n"] < 3 else httpx.Response(200, content=b"ok")
    web = FakeWeb({"https://example.com/feed": flaky})
    result = make_fetcher(web).fetch("https://example.com/feed")
    assert result.body == b"ok" and attempts["n"] == 3


def test_failures_are_recorded_and_do_not_stop_other_sources(setup):
    cfg, factory = setup
    web = FakeWeb({
        src_url(cfg, "krebs"): b"<html>not a feed</html>",
        src_url(cfg, "bleepingcomputer"): rss(("Story", "https://www.bleepingcomputer.com/s")),
    })   # every other source returns 404
    summary = collect(cfg, factory, fetcher=make_fetcher(web), use_lock=False)
    by_key = {o.key: o for o in summary.outcomes}
    assert by_key["bleepingcomputer"].new == 1
    assert by_key["krebs"].status == "failed"
    assert by_key["bbc_world"].status == "failed" and "404" in by_key["bbc_world"].error
    with factory() as s:
        krebs = s.scalar(select(models.Source).where(models.Source.key == "krebs"))
        assert krebs.consecutive_failures == 1 and "not a valid feed" in krebs.last_status


def test_not_modified_uses_etag(setup):
    cfg, factory = setup
    url = src_url(cfg, "krebs")
    def page(request):
        if request.headers.get("If-None-Match") == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, content=rss(("A", "https://krebsonsecurity.com/a")), headers={"ETag": '"v1"'})
    web = FakeWeb({url: page})
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    second = collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    assert second.outcomes[0].status == "not_modified"


def test_headlines_only_licence_stores_no_summary(setup, config_dir, monkeypatch, tmp_path):
    import yaml
    from worldview.config import load_config
    path = config_dir / "sources.yaml"
    data = yaml.safe_load(path.read_text())
    for s in data["sources"]:
        if s["key"] == "krebs":
            s["licence"] = "headlines_only"
    path.write_text(yaml.safe_dump(data))
    cfg = load_config(config_dir)
    factory = make_session_factory(init_db(cfg))
    web = FakeWeb({src_url(cfg, "krebs"): rss(("Paywalled story", "https://krebsonsecurity.com/p"))})
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    with factory() as s:
        art = s.scalars(select(models.Article)).one()
    assert art.summary is None and art.content_access == models.ContentAccess.headline


def test_missing_date_is_marked_estimated(setup):
    cfg, factory = setup
    body = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>'
            b'<item><title>Undated</title><link>https://krebsonsecurity.com/u</link></item></channel></rss>')
    web = FakeWeb({src_url(cfg, "krebs"): body})
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    with factory() as s:
        assert s.scalars(select(models.Article)).one().published_at_estimated is True


def test_unknown_source_key_rejected(setup):
    cfg, factory = setup
    with pytest.raises(ValueError, match="unknown"):
        collect(cfg, factory, only=["nope"], fetcher=make_fetcher(FakeWeb({})), use_lock=False)


def test_full_text_search_finds_collected_article(setup):
    from sqlalchemy import text
    cfg, factory = setup
    web = FakeWeb({src_url(cfg, "krebs"): rss(("Zero-day exploited in VPN appliances", "https://krebsonsecurity.com/z"))})
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    with factory() as s:
        hits = s.execute(text("SELECT title FROM articles_fts WHERE articles_fts MATCH 'vpn'")).scalars().all()
    assert hits == ["Zero-day exploited in VPN appliances"]


def test_identifiers_are_removed_before_storage(setup):
    cfg, factory = setup
    web = FakeWeb({src_url(cfg, "krebs"): rss(("Order against ABC Ltd (PAN: AAACU1234K)", "https://krebsonsecurity.com/pan"))})
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    with factory() as s:
        art = s.scalars(select(models.Article)).one()
    assert "AAACU1234K" not in art.title and "[PAN removed]" in art.title
    with factory() as s:
        from sqlalchemy import text
        assert s.execute(text("SELECT count(*) FROM articles_fts WHERE articles_fts MATCH 'AAACU1234K'")).scalar() == 0


def test_refresh_dates_updates_in_place_and_keeps_missing(setup):
    from worldview.collect.runner import refresh_dates
    cfg, factory = setup
    url = src_url(cfg, "rbi_press")
    undated = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>'
               b'<item><title>Old item</title><link>https://www.rbi.org.in/old</link></item>'
               b'<item><title>New item</title><link>https://www.rbi.org.in/new</link></item></channel></rss>')
    collect(cfg, factory, only=["rbi_press"], fetcher=make_fetcher(FakeWeb({url: undated})), use_lock=False)
    dated = (b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>'
             b'<item><title>New item</title><link>https://www.rbi.org.in/new</link>'
             b'<pubDate>Tue, 01 Dec 2026 16:40:00</pubDate></item></channel></rss>')
    report = refresh_dates(cfg, factory, ["rbi_press"], fetcher=make_fetcher(FakeWeb({url: dated})))
    assert report["rbi_press"] == "1 items in feed, 1 stored dates corrected"
    with factory() as s:
        arts = {a.title: a for a in s.scalars(select(models.Article))}
    assert len(arts) == 2                                         # nothing deleted
    assert arts["New item"].published_at_estimated is False
    assert arts["New item"].published_at.strftime("%Y-%m-%d %H:%M") == "2026-12-01 11:10"   # IST -> UTC
    assert arts["Old item"].published_at_estimated is True        # not in feed: unchanged


def test_link_with_pan_is_flagged(setup):
    cfg, factory = setup
    web = FakeWeb({src_url(cfg, "krebs"): rss(("Order", "https://krebsonsecurity.com/order-aaacu1234k.html"),
                                              ("Normal", "https://krebsonsecurity.com/normal"))})
    collect(cfg, factory, only=["krebs"], fetcher=make_fetcher(web), use_lock=False)
    with factory() as s:
        flags = {a.title: a.link_has_identifier for a in s.scalars(select(models.Article))}
    assert flags == {"Order": True, "Normal": False}
