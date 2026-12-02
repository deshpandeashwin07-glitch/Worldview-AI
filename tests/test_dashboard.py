"""Dashboard queries (plain Python) and a headless run of every Streamlit page."""

from pathlib import Path

import pytest
from sqlalchemy import func, select

from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope
from worldview.dashboard import data
from worldview.intel.assess import assess_topics
from worldview.intel.topics import assign_topics
from worldview.intel.trends import compute_trends
from worldview.process.pipeline import process_articles
from tests.test_intel import _add, _src

APP = str(Path(__file__).resolve().parents[1] / "worldview" / "dashboard" / "app.py")


def _db(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep, sebi = _src(s, "krebs"), _src(s, "bleepingcomputer"), _src(s, "sebi")
        a = _add(s, krebs, "MegaBank data breach exposes 5 million customers",
                 "MegaBank said attackers stole customer records.", hours_ago=3)
        b = _add(s, bleep, "MegaBank data breach exposes 5 million customers, company says",
                 "The bank confirmed the breach on Monday.", hours_ago=2)
        c = _add(s, sebi, "Adjudication order in respect of Mr X", hours_ago=1)
        s.get(models.Article, c).url = "https://www.sebi.gov.in/order-ABCDE1234F.pdf"
        s.get(models.Article, c).link_has_identifier = True
    process_articles(cfg, factory)
    assign_topics(factory)
    compute_trends(factory)
    assess_topics(factory)
    return factory, (a, b, c)


def _counts(factory):
    with factory() as s:
        return [s.scalar(select(func.count()).select_from(m)) for m in
                (models.Article, models.Topic, models.Assessment, models.TrendPoint)]


def test_queries(cfg):
    factory, (a, b, c) = _db(cfg)
    with factory() as s:
        o = data.overview(s)
        assert o.articles_total == 3 and o.articles_24h == 3 and o.sources_active > 50
        rows = data.top_topics(s, include_uncategorised=True, limit=50)
        mega = [r for r in rows if "MegaBank" in r.title][0]
        assert mega.source_count == 2 and mega.has_brief
        assert data.top_topics(s, search="megabank", include_uncategorised=True)[0].id == mega.id
        assert data.top_topics(s, min_sources=3, include_uncategorised=True) == []
        d = data.topic_detail(s, mega.id)
        assert len(d.articles) == 2 and d.brief and not d.brief.stale
        assert all(src for label, _, src in d.brief.statements if label.startswith("REPORT"))
        assert data.topic_detail(s, 99999) is None
        latest = data.latest_articles(s, 10)
        withheld = [x for x in latest if x.id == c][0]
        assert withheld.link is None                       # personal data in link never shown
        assert len(data.daily_counts(s, 14)) == 14 and sum(n for _, n in data.daily_counts(s, 14)) == 3
        assert len(data.source_health(s)) > 50
        assert data.trends(s, "keyword").needed_days == 7
        assert len(data.categories(s)) == 5


def test_queries_change_nothing(cfg):
    factory, _ = _db(cfg)
    before = _counts(factory)
    with factory() as s:
        data.overview(s), data.top_topics(s), data.trends(s), data.latest_articles(s), data.source_health(s)
        for r in data.top_topics(s, include_uncategorised=True):
            data.topic_detail(s, r.id)
    assert _counts(factory) == before


@pytest.mark.parametrize("page", ["Overview", "Trends", "Latest articles", "Feed health"])
def test_every_page_renders(cfg, config_dir, monkeypatch, page):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    _db(cfg)
    monkeypatch.setenv("WORLDVIEW_CONFIG_DIR", str(config_dir))
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    at.sidebar.radio[0].set_value(page).run()
    assert not at.exception, at.exception
    if page == "Overview":
        assert any("MegaBank" in e.label for e in at.expander) or at.info


def test_empty_database_renders(cfg, config_dir, monkeypatch):
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest
    init_db(cfg)
    monkeypatch.setenv("WORLDVIEW_CONFIG_DIR", str(config_dir))
    for page in ["Overview", "Trends", "Latest articles", "Feed health"]:
        at = AppTest.from_file(APP, default_timeout=30)
        at.run()
        at.sidebar.radio[0].set_value(page).run()
        assert not at.exception, (page, at.exception)
