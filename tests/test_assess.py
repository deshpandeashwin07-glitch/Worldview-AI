from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope
from worldview.intel.assess import assess_topics, build_statements, figures, find_conflicts, sentences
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


def test_figures_and_sentences():
    assert figures("data of 5 million customers and 1,200 accounts; 28 killed") == [
        ("customers", 5e6, "5 million customers"), ("users", 1200.0, "1,200 accounts"), ("killed", 28.0, "28 killed")]
    assert sentences("The first sentence is here. The second one is here too. Third one.") == [
        "The first sentence is here.", "The second one is here too."]


def test_corroborated_is_fact_single_source_is_claim():
    class A:
        def __init__(self, i, src, title, summary):
            self.id, self.source_id, self.title, self.summary = i, src, title, summary
            self.published_at = NOW
    arts = [A(1, 1, "t", "MegaBank said attackers stole customer records from its servers. The CEO apologised."),
            A(2, 2, "t", "Attackers stole customer records from MegaBank servers, the bank said."),
            A(3, 3, "t", "A ransom of $5m was demanded, according to a person familiar.")]
    st = build_statements(arts, {1: "Krebs", 2: "BleepingComputer", 3: "The Record"})
    facts = [x for x in st if x["label"] == models.StatementLabel.fact]
    claims = [x for x in st if x["label"] == models.StatementLabel.claim]
    assert len(facts) == 1 and "BleepingComputer" in facts[0]["attributed_to"] and "Krebs" in facts[0]["attributed_to"]
    assert any(c["attributed_to"] == "The Record" for c in claims)


def test_conflicting_figures_between_sources_only():
    class A:
        def __init__(self, i, src, text, h):
            self.id, self.source_id, self.title, self.summary = i, src, text, None
            self.published_at = NOW - timedelta(hours=h)
    arts = [A(1, 1, "Breach hits 5 million customers", 5), A(2, 2, "Breach hits 7 million customers", 3),
            A(3, 1, "Update: breach hits 7 million customers", 1), A(4, 3, "Breach: 40% of staff affected", 1)]
    c = find_conflicts(arts, {1: "A", 2: "B", 3: "C"})
    assert c == {}            # source A updated itself to 7 million: no remaining disagreement
    arts[2].title = "Update: breach hits 6 million customers"
    c = find_conflicts(arts, {1: "A", 2: "B", 3: "C"})
    assert set(c) == {"customers"} and {d["source"] for d in c["customers"]} == {"A", "B"}


def test_assess_topics_end_to_end(cfg, config_dir, capsys):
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
    assert r.built == 1 and r.conflicts == 1
    assert assess_topics(factory).unchanged == 1       # nothing changed: not rebuilt
    with factory() as s:
        t = s.scalar(select(models.Topic).where(models.Topic.source_count == 2))
        assert t.has_conflicts
        labels = {st.label for st in s.scalar(select(models.Assessment)).statements}
        assert models.StatementLabel.assessment in labels
        assert s.scalar(select(func.count()).select_from(models.Conflict)) == 1
    from worldview.__main__ import main
    assert main(["--config-dir", str(config_dir), "brief", str(t.id)]) == 0
    out = capsys.readouterr().out
    assert "ASSESSMENT (system)" in out and "different figures" in out and "Sources:" in out
