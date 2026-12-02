"""Collection while the laptop is off: inbox file merge and import."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from worldview.collect import inbox
from worldview.db import models
from worldview.db.session import init_db, make_session_factory

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


def _item(url, title="MegaBank breach exposes customers", source="krebs", hours_ago=1, **kw):
    seen = (NOW - timedelta(hours=hours_ago)).isoformat()
    d = {"source": source, "url": url, "title": title, "summary": "Short feed summary.",
         "published_at": seen, "estimated": False, "author": None, "language": "en", "collected_at": seen}
    d.update(kw)
    return d


def test_file_round_trip_and_merge_keeps_recent_unique():
    old = [_item("https://ex.com/a", hours_ago=100), _item("https://ex.com/b?utm_source=x", hours_ago=5)]
    new = [_item("https://ex.com/b", hours_ago=1), _item("https://ex.com/c", hours_ago=1)]
    merged = inbox.merge_inbox(old, new, NOW, keep_hours=96)
    assert [m["url"] for m in merged] == ["https://ex.com/b?utm_source=x", "https://ex.com/c"]   # a dropped, b once
    assert inbox.read_inbox(inbox.write_inbox(merged)) == merged
    assert inbox.write_inbox(merged) == inbox.write_inbox(merged)        # stable bytes: no needless commits
    assert inbox.read_inbox(b"") == []


def test_import_stores_new_only_and_respects_rules(cfg):
    factory = make_session_factory(init_db(cfg))
    items = [_item("https://ex.com/1"), _item("https://ex.com/1"),
             _item("https://ex.com/2", title="No date here", published_at=None, estimated=True),
             _item("https://ex.com/3", source="no_such_source"),
             _item("https://www.sebi.gov.in/x-AAACU1234K.pdf", source="sebi", title="Order")]
    r = inbox.import_items(cfg, factory, items, now=NOW)
    assert r.new == 3 and r.skipped_sources == 1
    assert inbox.import_items(cfg, factory, items, now=NOW).new == 0            # second import adds nothing
    with factory() as s:
        assert s.scalar(select(func.count()).select_from(models.Article)) == 3
        nodate = s.scalar(select(models.Article).where(models.Article.title == "No date here"))
        assert nodate.published_at_estimated
        dated = s.scalar(select(models.Article).where(models.Article.url == "https://ex.com/1"))
        assert not dated.published_at_estimated
        assert s.scalar(select(models.Article).where(models.Article.source_id ==
                                                     select(models.Source.id).where(models.Source.key == "sebi")
                                                     .scalar_subquery())).link_has_identifier


def test_export_reads_back_what_was_collected(cfg):
    factory = make_session_factory(init_db(cfg))
    inbox.import_items(cfg, factory, [_item("https://ex.com/9")], now=NOW)
    out = inbox.export_items(factory)
    assert len(out) == 1 and out[0]["source"] == "krebs" and out[0]["url"] == "https://ex.com/9"


def test_remote_failure_never_raises(cfg, monkeypatch):
    factory = make_session_factory(init_db(cfg))

    def boom(*a, **k):
        raise FileNotFoundError("git not found")
    monkeypatch.setattr(inbox, "fetch_remote_inbox", boom)
    r = inbox.import_remote(cfg, factory)
    assert r.error and r.new == 0
    monkeypatch.setattr(inbox, "fetch_remote_inbox", lambda *a, **k: b"not gzip")
    assert inbox.import_remote(cfg, factory).error
    assert inbox.remote_settings(cfg) == (True, "collected")
