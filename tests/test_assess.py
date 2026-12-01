from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope
from worldview.intel.assess import assess_topics, build_statements, clean_snippet, figures, sentences
from worldview.intel.topics import assign_topics
from worldview.process.pipeline import process_articles

NOW = datetime.now(timezone.utc)


def _src(s, key):
    return s.scalar(select(models.Source).where(models.Source.key == key)).id


def _add(s, src, title, summary, hours_ago):
    url = f"https://ex.com/{abs(hash((src, title)))}"
    a = models.Article(source_id=src, url=url, canonical_url=url, url_hash=str(abs(hash(url))), title=title,
                       title_hash=str(abs(hash(title))), summary=summary, published_at=NOW - timedelta(hours=hours_ago))
    s.add(a)
    s.flush()
    return a


class _A:
    def __init__(self, i, src, title, summary=None, h=1):
        self.id, self.source_id, self.title, self.summary = i, src, title, summary
        self.published_at = NOW - timedelta(hours=h)


def test_sentences_handle_abbreviations_footers_and_cut_offs():
    assert sentences("Mr. Huang met U.S. lawmakers on Tuesday in Washington. More later.") == [
        "Mr. Huang met U.S. lawmakers on Tuesday in Washington."]
    assert sentences("Attackers exploited the flaw in thousands of sites and the vendor") == []   # cut off
    assert clean_snippet("A flaw was patched. The post Critical Flaw appeared first on SecurityWeek.") == \
        "A flaw was patched."
    assert sentences("Welcome to the Eye on AI newsletter edition. Anthropic delayed its model on Monday.") == [
        "Anthropic delayed its model on Monday."]
    assert "[" not in clean_snippet("Settlers set fire to churches [...]")


def test_no_merging_no_fact_labels():
    """A related sentence from another source must never 'support' a longer one."""
    arts = [_A(1, 1, "Settlers set fire to churches", "Settler violence has risen sharply in recent years.", 3),
            _A(2, 2, "Churches set on fire in West Bank", "Settlers set fire to three churches on Monday.", 2)]
    st = build_statements(arts, {1: "DW", 2: "France 24"})
    assert all(x["label"] == models.StatementLabel.claim for x in st)
    assert all(len(x["article_ids"]) == 1 for x in st)
    by_source = {x["attributed_to"] for x in st if "risen sharply" in x["text"]}
    assert by_source == {"DW"}
    assert any("Churches set on fire" in x["text"] and x["attributed_to"] == "France 24" for x in st)  # headline kept


def test_figures_parsing_kept_for_future_use():
    assert figures("data of 5 million customers and 1,200 accounts; 28 killed") == [
        ("customers", 5e6, "5 million customers"), ("users", 1200.0, "1,200 accounts"), ("killed", 28.0, "28 killed")]


def test_briefs_end_to_end(cfg, config_dir, capsys):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        k, b = _src(s, "krebs"), _src(s, "bleepingcomputer")
        _add(s, k, "Huge data breach at MegaBank exposes 5 million customers",
             "MegaBank said attackers stole records of 5 million customers. The bank is notifying regulators.", 3)
        _add(s, b, "MegaBank data breach exposes 5 million customers, company says",
             "Attackers stole records of 6 million customers from MegaBank, a researcher said.", 2)
    process_articles(cfg, factory)
    assign_topics(factory)
    r = assess_topics(factory)
    assert r.built == 1 and r.conflicts == 0          # figure comparison disabled
    assert assess_topics(factory).unchanged == 1
    with factory() as s:
        t = s.scalar(select(models.Topic).where(models.Topic.source_count == 2))
        a = s.scalar(select(models.Assessment))
        assert a.executive_summary is None
        assert models.StatementLabel.fact not in {st.label for st in a.statements}
        assert s.scalar(select(func.count()).select_from(models.Conflict)) == 0
    from worldview.__main__ import main
    assert main(["--config-dir", str(config_dir), "brief", str(t.id)]) == 0
    out = capsys.readouterr().out
    assert "INTERNAL RESEARCH ONLY" in out and "not verified" in out and "Countries mentioned" in out
    assert "FACT" not in out


def test_rules_change_rebuilds_and_stale_brief_is_hidden(cfg, config_dir, capsys, monkeypatch):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        k, b = _src(s, "krebs"), _src(s, "bleepingcomputer")
        _add(s, k, "Huge data breach at MegaBank exposes 5 million customers", None, 3)
        _add(s, b, "MegaBank data breach exposes 5 million customers, company says", None, 2)
    process_articles(cfg, factory)
    assign_topics(factory)
    assess_topics(factory)
    import worldview.intel.assess as assess
    monkeypatch.setattr(assess, "RULES_VERSION", "test-next")
    with factory() as s:
        tid = s.scalar(select(models.Topic.id).where(models.Topic.source_count == 2))
    from worldview.__main__ import main
    assert main(["--config-dir", str(config_dir), "brief", str(tid)]) == 2
    assert "out of date" in capsys.readouterr().out
    assert assess.assess_topics(factory).built == 1


def test_newsletter_lines_removed_but_news_kept():
    opener = "Everything you need to know about AI today, in one email. Anthropic delayed its model."
    assert clean_snippet(opener, newsletter=True) == "Anthropic delayed its model."      # newsletter feeds only
    assert clean_snippet("Everything you need to know about the new tax rules.") == \
        "Everything you need to know about the new tax rules."                            # other feeds keep it
    assert clean_snippet("Engineers report record demand. This article also appeared in IEEE's careers newsletter.") \
        == "Engineers report record demand."
    assert clean_snippet("Hiring is slowing. This article is crossposted from IEEE Spectrum's careers newsletter.") \
        == "Hiring is slowing."
    assert clean_snippet("Substack said its newsletter platform grew 40% this year.") == \
        "Substack said its newsletter platform grew 40% this year."
    news = "Regulators said everything you need to know about the fine will be published on Friday."
    assert clean_snippet(news) == news            # only removed at the very start


def test_complete_snippet_feeds_keep_unpunctuated_sentences():
    hindu = "Netflix has been given three working days to remove the content, officials said"
    assert sentences(hindu) == []                                  # unknown feed: could be cut off
    assert sentences(hindu, complete=True) == [hindu]               # trusted feed: kept, nothing added
    assert sentences("The minister said the plan would cover farmers and", complete=True) == []   # cut off
    assert sentences("Officials confirmed the closure of the border crossing...", complete=True) == []


def test_every_headline_kept_when_over_the_limit(monkeypatch):
    import worldview.intel.assess as assess
    monkeypatch.setattr(assess, "MAX_STATEMENTS", 5)
    arts = [_A(i, i, f"Headline number {i} about the same event", f"Sentence number {i} explains what happened.", 10 - i)
            for i in range(1, 8)]
    st = build_statements(arts, {i: f"S{i}" for i in range(1, 8)})
    heads = [x for x in st if x["text"].startswith("Headline")]
    assert len(heads) == 7                       # all headlines, even above the limit
    assert len(st) == 7                          # no room left for sentences



def test_feed_setting_change_rebuilds_brief():
    from worldview.intel.assess import _fingerprint
    arts = [_A(1, 1, "Headline one about the event"), _A(2, 2, "Headline two about the event")]
    assert _fingerprint(arts) != _fingerprint(arts, complete_sources={1})
    assert _fingerprint(arts) != _fingerprint(arts, newsletter_sources={2})
