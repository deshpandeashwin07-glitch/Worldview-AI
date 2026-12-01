"""Optional meaning check: tested with a fake embedder (no model, no download)."""

from sqlalchemy import select

from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope
from worldview.intel.embed import (embed_articles, embed_settings, from_bytes, run_embeddings, similarity,
                                   to_bytes)
from worldview.intel.topics import assign_topics
from worldview.process.pipeline import process_articles
from tests.test_intel import _add, _src

# Fake "meaning": texts mentioning megabank point one way, chrome another.
def fake_embedder(texts):
    for t in texts:
        low = t.lower()
        yield [1.0 if "megabank" in low else 0.0, 1.0 if "chrome" in low else 0.0, 0.05]


def test_vectors_round_trip_unit_length():
    v = from_bytes(to_bytes([3.0, 4.0]))
    assert abs(v[0] - 0.6) < 1e-6 and abs(v[1] - 0.8) < 1e-6
    assert abs(similarity(v, v) - 1.0) < 1e-6
    assert similarity(v, None) == 0.0 and similarity(v, from_bytes(to_bytes([1, 2, 3]))) == 0.0


def _stories(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep, hn = _src(s, "krebs"), _src(s, "bleepingcomputer"), _src(s, "thehackernews")
        ids = (_add(s, krebs, "MegaBank confirms ransomware attack disrupted payments", hours_ago=10),
               _add(s, bleep, "LockBit gang claims MegaBank intrusion", hours_ago=6),
               _add(s, hn, "Google patches Chrome zero-day", hours_ago=5),
               _add(s, hn, "Payments back online at MegaBank", hours_ago=2),
               _add(s, krebs, "Ransomware crew leaks hospital files", hours_ago=4))
    process_articles(cfg, factory)
    return factory, ids


def _topic_ids(factory, ids):
    with factory() as s:
        return [s.get(models.Article, i).topic_id for i in ids]


def test_meaning_check_joins_same_event_only_with_a_shared_word(cfg):
    factory, (a, b, c, d, e) = _stories(cfg)
    assert embed_articles(factory, fake_embedder, "fake").embedded == 5
    assert embed_articles(factory, fake_embedder, "fake").embedded == 0     # stored once
    assign_topics(factory, embed_model="fake", embed_threshold=0.9)
    ta, tb, tc, td, te = _topic_ids(factory, (a, b, c, d, e))
    assert ta == tb == td            # same meaning + a shared headline word (megabank)
    assert tc not in (ta,) and te not in (ta, tc)


def test_vectors_from_another_model_are_ignored(cfg):
    factory, (a, b, c, d, e) = _stories(cfg)
    embed_articles(factory, fake_embedder, "fake")
    assign_topics(factory, embed_model="other-model", embed_threshold=0.9)
    ta, tb, _, td, _ = _topic_ids(factory, (a, b, c, d, e))
    assert len({ta, tb, td}) == 3    # strict rules only


def test_off_by_default_and_dry_run_reports_placements(cfg):
    factory, (a, b, c, d, e) = _stories(cfg)
    embed_articles(factory, fake_embedder, "fake")
    r = assign_topics(factory, dry_run=True, embed_model="fake", embed_threshold=0.9)
    assert r.placements[a] == r.placements[b] == r.placements[d]
    assert _topic_ids(factory, (a,)) == [None]                 # rolled back
    assert not embed_settings(cfg).enabled


def test_skip_when_memory_low_or_packages_missing(cfg, monkeypatch):
    factory = make_session_factory(init_db(cfg))
    monkeypatch.setattr("worldview.intel.embed.free_memory_mb", lambda: 100.0)
    r = run_embeddings(cfg, factory)
    assert r.embedded == 0 and "free memory" in r.skipped_reason
    monkeypatch.setattr("worldview.intel.embed.free_memory_mb", lambda: 99999.0)
    import builtins
    real_import = builtins.__import__

    def no_fastembed(name, *args, **kw):
        if name == "fastembed":
            raise ImportError("no")
        return real_import(name, *args, **kw)
    monkeypatch.setattr(builtins, "__import__", no_fastembed)
    r = run_embeddings(cfg, factory)
    assert r.embedded == 0 and "requirements-embeddings" in r.skipped_reason


def test_same_source_never_joined_by_meaning(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        hn = _src(s, "thehackernews")
        a = _add(s, hn, "MegaBank outage hits customers", hours_ago=3)
        b = _add(s, hn, "MegaBank shares fall", hours_ago=2)
    process_articles(cfg, factory)
    embed_articles(factory, fake_embedder, "fake")
    assign_topics(factory, embed_model="fake", embed_threshold=0.9)
    ta, tb = _topic_ids(factory, (a, b))
    assert ta != tb
