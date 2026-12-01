import hashlib

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope


@pytest.fixture
def factory(cfg):
    return make_session_factory(init_db(cfg))


def _article(source_id, url, title="Ransomware hits hospital network", summary="Attack disrupted services"):
    h = hashlib.sha256(url.encode()).hexdigest()
    return models.Article(source_id=source_id, url=url, canonical_url=url, url_hash=h,
                          title=title, title_hash=hashlib.sha256(title.lower().encode()).hexdigest(),
                          summary=summary)


def test_init_is_idempotent_and_seeds_reference_data(cfg):
    engine = init_db(cfg)
    init_db(cfg, engine)  # second run must not fail or duplicate
    with make_session_factory(engine)() as s:
        assert s.scalar(select(func.count()).select_from(models.Category)) == 5
        assert s.scalar(select(func.count()).select_from(models.Source)) == len(cfg.sources)
        assert s.scalar(select(func.count()).select_from(models.Country)) > 40
        guardian = s.scalar(select(models.Source).where(models.Source.key == "guardian_api"))
        assert guardian.enabled is False


def test_duplicate_url_rejected(factory):
    with session_scope(factory) as s:
        src = s.scalar(select(models.Source).limit(1))
        s.add(_article(src.id, "https://example.com/a"))
    with pytest.raises(IntegrityError):
        with session_scope(factory) as s:
            s.add(_article(src.id, "https://example.com/a"))


def test_full_text_search_tracks_inserts_updates_deletes(factory):
    with session_scope(factory) as s:
        src = s.scalar(select(models.Source).limit(1))
        a = _article(src.id, "https://example.com/b")
        s.add(a)
    def search(term):
        with factory() as s:
            return s.execute(text("SELECT rowid FROM articles_fts WHERE articles_fts MATCH :q"),
                             {"q": term}).scalars().all()
    assert search("ransomware") == [a.id]
    assert search("hospitals") == [a.id]          # porter stemming
    with session_scope(factory) as s:
        s.get(models.Article, a.id).title = "Data breach at bank"
    assert search("ransomware") == []
    assert search("breach") == [a.id]
    with session_scope(factory) as s:
        s.delete(s.get(models.Article, a.id))
    assert search("breach") == []


def test_assessment_statements_carry_labels(factory):
    with session_scope(factory) as s:
        topic = models.Topic(title="Hospital ransomware")
        s.add(topic)
        s.flush()
        a = models.Assessment(topic_id=topic.id, headline="Hospital network hit by ransomware")
        a.statements = [
            models.Statement(label=models.StatementLabel.fact, text="Services were disrupted", article_ids=[1, 2]),
            models.Statement(label=models.StatementLabel.claim, text="1.2 million records stolen",
                             attributed_to="BleepingComputer"),
            models.Statement(label=models.StatementLabel.assessment, text="Other hospitals face elevated risk"),
        ]
        s.add(a)
    with factory() as s:
        labels = sorted(st.label.value for st in s.scalars(select(models.Statement)))
    assert labels == ["assessment", "claim", "fact"]


def test_trend_point_unique_per_term_and_day(factory):
    import datetime as dt
    with session_scope(factory) as s:
        s.add(models.TrendPoint(term="ransomware", term_type="keyword", day=dt.date(2026, 12, 1), count=3))
    with pytest.raises(IntegrityError):
        with session_scope(factory) as s:
            s.add(models.TrendPoint(term="ransomware", term_type="keyword", day=dt.date(2026, 12, 1), count=4))


def test_old_database_is_upgraded_with_new_columns(cfg):
    import sqlite3
    from worldview.db.session import add_missing_columns, make_engine
    engine = init_db(cfg)
    path = engine.url.database
    con = sqlite3.connect(path)
    # Simulate a database created before the column existed.
    con.execute("ALTER TABLE articles DROP COLUMN link_has_identifier")
    con.commit()
    con.close()
    engine.dispose()
    added = add_missing_columns(make_engine(cfg))
    assert added == ["articles.link_has_identifier"]
    assert add_missing_columns(make_engine(cfg)) == []
