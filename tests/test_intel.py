from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope
from worldview.intel.text import article_terms, words
from worldview.intel.topics import assign_topics, importance
from worldview.intel.trends import compute_trends, rising, trend_score
from worldview.process.pipeline import process_articles

NOW = datetime.now(timezone.utc)


def _src(s, key):
    return s.scalar(select(models.Source).where(models.Source.key == key)).id


def _add(s, src, title, summary=None, hours_ago=1):
    url = f"https://ex.com/{abs(hash((src, title, hours_ago)))}"
    a = models.Article(source_id=src, url=url, canonical_url=url, url_hash=str(abs(hash(url))),
                       title=title, title_hash=str(abs(hash(title))), summary=summary,
                       published_at=NOW - timedelta(hours=hours_ago))
    s.add(a)
    s.flush()
    return a.id


def test_words_drop_stopwords_and_generic_terms():
    assert words("The latest report: MegaBank breach hits 5 million") == ["megabank", "breach", "hits"]
    bag = article_terms("MegaBank breach", "Attackers stole data")
    assert bag["megabank"] == 2 and bag["megabank breach"] == 1 and bag["attackers"] == 1


def test_related_stories_share_a_topic_and_unrelated_do_not(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep, hn = _src(s, "krebs"), _src(s, "bleepingcomputer"), _src(s, "thehackernews")
        a = _add(s, krebs, "MegaBank confirms ransomware attack disrupted payments",
                 "MegaBank said ransomware hit its payment systems", hours_ago=10)
        b = _add(s, bleep, "MegaBank ransomware attack claimed by LockBit gang",
                 "LockBit listed MegaBank on its leak site after the ransomware attack", hours_ago=6)
        c = _add(s, hn, "Google releases Chrome update fixing zero-day exploited in the wild",
                 "Chrome zero-day patched", hours_ago=5)
        d = _add(s, hn, "MegaBank restores payments days after ransomware attack",
                 "Payments back online at MegaBank", hours_ago=2)
    process_articles(cfg, factory)
    r = assign_topics(factory)
    assert r.assigned == 4 and r.new_topics == 2
    with factory() as s:
        t = {i: s.get(models.Article, i).topic_id for i in (a, b, c, d)}
        assert t[a] == t[b] == t[d] != t[c]
        topic = s.get(models.Topic, t[a])
        assert topic.article_count == 3 and topic.source_count == 3
        assert "MegaBank" in topic.title and "ransomware" in topic.title
        assert topic.importance > s.get(models.Topic, t[c]).importance
    # Second run assigns nothing new.
    assert assign_topics(factory).assigned == 0


def test_duplicate_joins_its_originals_topic(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep = _src(s, "krebs"), _src(s, "bleepingcomputer")
        a = _add(s, krebs, "Huge data breach at MegaBank exposes 5 million customers", hours_ago=3)
        b = _add(s, bleep, "MegaBank data breach exposes 5 million customers, company says", hours_ago=2)
    process_articles(cfg, factory)
    assign_topics(factory)
    with factory() as s:
        assert s.get(models.Article, b).duplicate_of_id == a
        assert s.get(models.Article, a).topic_id == s.get(models.Article, b).topic_id


def test_old_topics_go_dormant_and_are_not_joined(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep = _src(s, "krebs"), _src(s, "bleepingcomputer")
        a = _add(s, krebs, "MegaBank ransomware attack disrupts payments", hours_ago=24 * 5)
    process_articles(cfg, factory)
    assign_topics(factory, now=NOW - timedelta(days=4))
    with session_scope(factory) as s:
        b = _add(s, bleep, "MegaBank ransomware attack disrupts payments again", hours_ago=1)
    process_articles(cfg, factory)
    r = assign_topics(factory)
    assert r.dormant == 1 and r.new_topics == 1
    with factory() as s:
        assert s.get(models.Article, a).topic_id != s.get(models.Article, b).topic_id


def test_importance_prefers_sources_over_volume():
    assert importance(5, 5, NOW, NOW) > importance(1, 20, NOW, NOW)
    assert importance(3, 3, NOW - timedelta(days=2), NOW) < importance(3, 3, NOW, NOW)


def test_trend_score():
    assert trend_score(10, 1) > 6
    assert trend_score(2, 2) == 0


def test_trends_count_sources_not_articles(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep, hn = _src(s, "krebs"), _src(s, "bleepingcomputer"), _src(s, "thehackernews")
        for i in range(5):   # one busy source repeating a term
            _add(s, krebs, f"Kubernetes tip number {i} for platform teams", hours_ago=1 + i * 0.1)
        for src in (krebs, bleep, hn):
            _add(s, src, f"Salt Typhoon hackers breached telecom networks says {src}", hours_ago=1)
    process_articles(cfg, factory)
    compute_trends(factory, days=2, today=NOW.date())
    with factory() as s:
        terms = {}
        for d in {NOW.date(), (NOW - timedelta(hours=2)).date()}:
            for p in rising(s, d, limit=100, min_count=1):
                terms[p.term] = max(terms.get(p.term, 0), p.count)
        assert terms.get("salt typhoon") == 3
        assert "kubernetes" not in terms      # only one source
        assert compute_trends(factory, days=2, today=NOW.date()) > 0   # rerun replaces, no unique errors


def test_same_company_different_stories_stay_apart(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep, hn = _src(s, "krebs"), _src(s, "bleepingcomputer"), _src(s, "thehackernews")
        a = _add(s, krebs, "Microsoft patches Exchange Server zero-day exploited by Chinese hackers",
                 "Exchange flaw used in espionage campaign", hours_ago=8)
        b = _add(s, bleep, "Microsoft Teams outage disrupts users across Europe",
                 "Teams service restored after hours", hours_ago=6)
        c = _add(s, hn, "Apple App Store fined by EU regulators", "Commission fines Apple", hours_ago=5)
        d = _add(s, hn, "Apple App Store adds new games section", "Arcade titles highlighted", hours_ago=4)
    process_articles(cfg, factory)
    assign_topics(factory)
    with factory() as s:
        t = [s.get(models.Article, i).topic_id for i in (a, b, c, d)]
    assert len(set(t)) == 4


def test_analyse_topics_trends_commands(cfg, config_dir, capsys):
    from worldview.__main__ import main
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs, bleep = _src(s, "krebs"), _src(s, "bleepingcomputer")
        _add(s, krebs, "MegaBank ransomware attack disrupts payments", hours_ago=1)
        _add(s, bleep, "LockBit claims MegaBank ransomware attack", hours_ago=1)
    process_articles(cfg, factory)
    args = ["--config-dir", str(config_dir)]
    assert main(args + ["analyse"]) == 0
    assert "articles placed" in capsys.readouterr().out
    assert main(args + ["topics"]) == 0
    assert "MegaBank" in capsys.readouterr().out
    assert main(args + ["trends", "--type", "category", "--today"]) == 0
    assert "Building baseline" in capsys.readouterr().out
    assert main(args + ["topics", "--all"]) == 0
    assert main(args + ["topics", "--category", "nope"]) == 2



def _topics_for(cfg, items):
    """items: list of (source_key, title, summary, hours_ago). Returns topic id per item."""
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        ids = [_add(s, _src(s, k), t, summ, h) for k, t, summ, h in items]
    process_articles(cfg, factory)
    assign_topics(factory)
    with factory() as s:
        return [s.get(models.Article, i).topic_id for i in ids], factory


def test_laptop_review_missed_matches_now_grouped(cfg):
    t, _ = _topics_for(cfg, [
        ("npr_news", "Canadian government detects suspected AI-assisted cyberattack", None, 9),
        ("securityweek", "Canadian Government Detects Suspected AI-Assisted Cyberattack, Warns Some Services "
                         "May Go Offline", None, 4),
        ("france24", "Families say farewell as Estonia shuts its border with Russia", None, 14),
        ("dw_all", "Estonia shuts border with Russia over alleged Russian sabotage plot", None, 2),
        ("bbc_world", "Estonia's border shutdown with Russia poses dilemma for families", None, 3),
    ])
    assert t[0] == t[1]
    assert t[2] == t[3] == t[4]
    assert t[0] != t[2]


def test_laptop_review_wrong_groups_now_apart(cfg):
    t, factory = _topics_for(cfg, [
        ("sebi", "Adjudication Order in the matter of Alpha Traders Ltd", None, 6),
        ("sebi", "Adjudication Order in the matter of Beta Securities Pvt Ltd", None, 5),
        ("sebi", "Recovery Certificate in the matter of Gamma Infra Ltd", None, 4),
        ("aljazeera", "UN investigation says Israel committed war crimes in Lebanon", None, 5),
        ("france24", "Former Syrian general wanted for crimes against humanity arrested in Lebanon", None, 4),
        ("wired", "The 18 Best Cyber Monday TV Deals", None, 3),
        ("the_verge", "Some of the best Sony, LG, and TCL TVs are on sale for Cyber Monday", None, 2),
    ])
    assert len(set(t[:3])) == 3
    assert t[3] != t[4]
    assert t[5] is None and t[6] is None      # shopping guides are not topics


def test_topic_title_avoids_live_blogs(cfg):
    t, factory = _topics_for(cfg, [
        ("indian_express", "US Iran War Live Updates: Israel committed war crimes of murder in Lebanon, "
                           "says UN investigation", None, 6),
        ("aljazeera", "UN investigation says Israel committed war crimes in Lebanon", None, 5),
        ("times_of_india", "Israel committed war crimes in Lebanon, UN investigation finds", None, 4),
    ])
    assert len(set(t)) == 1
    with factory() as s:
        assert "Live" not in s.get(models.Topic, t[0]).title


def test_rebuild_only_touches_last_seven_days(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        old = _add(s, _src(s, "krebs"), "MegaBank ransomware attack disrupts payments", hours_ago=24 * 10)
        new = _add(s, _src(s, "krebs"), "Chrome zero-day exploited in attacks", hours_ago=1)
    process_articles(cfg, factory)
    assign_topics(factory, now=NOW - timedelta(days=9))
    assign_topics(factory)
    with factory() as s:
        old_topic = s.get(models.Article, old).topic_id
    r = assign_topics(factory, rebuild=True)
    assert r.assigned == 1
    with factory() as s:
        assert s.get(models.Article, old).topic_id == old_topic
        assert s.get(models.Article, new).topic_id is not None



def test_trend_terms_drop_noise():
    from worldview.intel.trends import keyword_terms
    t = keyword_terms("UN says 15 killed as Kim Jong Un faces December storm in India")
    assert not {"un", "15", "faces", "december", "india"} & t
    assert {"kim", "jong", "storm", "kim jong", "jong un"} <= t


def test_trend_rows_are_updated_not_deleted(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        for k in ("krebs", "bleepingcomputer"):
            _add(s, _src(s, k), "Salt Typhoon breached telecom networks", hours_ago=1)
    process_articles(cfg, factory)
    compute_trends(factory, days=2, today=NOW.date())
    with factory() as s:
        ids = {p.id for p in s.scalars(select(models.TrendPoint))}
    compute_trends(factory, days=2, today=NOW.date())
    with factory() as s:
        assert {p.id for p in s.scalars(select(models.TrendPoint))} == ids
