from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from worldview.collect.parsers import RawItem
from worldview.collect.runner import _cap_items
from worldview.db import models
from worldview.db.session import init_db, make_session_factory, session_scope
from worldview.process.countries import find_countries
from worldview.process.dedupe import is_rewrite, tokens
from worldview.process.pipeline import process_articles
from worldview.process.tagger import CategoryTagger
from worldview.publish import citation, public_link, public_text


@pytest.fixture
def tagger(cfg):
    return CategoryTagger(cfg.categories)


@pytest.mark.parametrize("title,summary,expected", [
    ("Ransomware gang leaks hospital data", None, "cybersecurity"),
    ("OpenAI launches new AI agent for enterprises", None, "ai"),
    ("Fintech startup raises $40 million in Series B", None, "business_finance"),
    ("EDPB adopts guidelines on GDPR consent", None, "data_privacy"),
    ("Samsung unveils new smartphone chip", None, "technology"),
    ("India notifies DPDP Rules; consent managers to register", "MeitY said data fiduciaries must comply.", "data_privacy"),
])
def test_primary_category(tagger, title, summary, expected):
    tags = tagger.tag(title, summary)
    assert tags and tags[0].key == expected


def test_no_category_for_unrelated_story(tagger):
    assert tagger.tag("Monkey seen pushing SUV along mountain road", "Viral video amuses internet") == []


def test_exact_case_keyword_does_not_match_inside_words(tagger):
    keys = [t.key for t in tagger.tag("Said the chair, maintaining a fair stance", None)]
    assert "ai" not in keys


def test_source_hint_lowers_the_bar(tagger):
    assert tagger.tag("Weekly roundup", "a new exploit", ["cybersecurity"])        # 1 + hint = 2
    assert not tagger.tag("Weekly roundup", "a new exploit", [])                   # 1 < 2


def test_countries():
    found = find_countries("SEBI tightens rules as Sensex falls", "Regulators in Mumbai and the US Federal Reserve")
    assert set(found) == {"IN", "US"}
    assert found["IN"] > found["US"]
    assert "US" not in find_countries("Tell us what you think")
    assert set(find_countries("Seoul and South Korea respond")) == {"KR"}
    assert "IN" not in find_countries("Congress passes bill")   # ambiguous word not used


def test_rewrite_detection():
    a = tokens("Huge data breach at MegaBank exposes 5 million customers")
    b = tokens("MegaBank data breach exposes 5 million customers, company says")
    c = tokens("MegaBank shares rise after strong quarterly earnings")
    assert is_rewrite(a, b)
    assert not is_rewrite(a, c)
    assert not is_rewrite(tokens("AI news"), tokens("AI news today"))   # too short to judge


def test_cap_ranks_by_relevance_when_enabled(cfg, tagger):
    src = next(s for s in cfg.sources if s.key == "arxiv_rss")
    src.max_items = 2
    items = [RawItem(url=f"https://a/{i}", title=t) for i, t in enumerate(
        ["A study of soil bacteria", "Large language model agents for ransomware detection",
         "Protein folding in yeast", "Machine learning for LLM safety"])]
    kept = {i.title for i in _cap_items(items, src, tagger)}
    assert kept == {"Large language model agents for ransomware detection", "Machine learning for LLM safety"}
    src.rank_by_relevance = False
    assert [i.title for i in _cap_items(items, src, tagger)] == ["A study of soil bacteria",
                                                                 "Large language model agents for ransomware detection"]


def _add(s, src_id, title, summary=None, hours_ago=1, url=None):
    now = datetime.now(timezone.utc)
    url = url or f"https://ex.com/{abs(hash((src_id, title)))}"
    a = models.Article(source_id=src_id, url=url, canonical_url=url, url_hash=str(abs(hash(url))),
                       title=title, title_hash=str(abs(hash(title))), summary=summary,
                       published_at=now - timedelta(hours=hours_ago))
    s.add(a)
    s.flush()
    return a


def test_pipeline_tags_and_links_rewrites(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        krebs = s.scalar(select(models.Source).where(models.Source.key == "krebs")).id
        bleep = s.scalar(select(models.Source).where(models.Source.key == "bleepingcomputer")).id
        first = _add(s, krebs, "Huge data breach at MegaBank exposes 5 million customers", hours_ago=3).id
        second = _add(s, bleep, "MegaBank data breach exposes 5 million customers, company says", hours_ago=2).id
        other = _add(s, bleep, "India's RBI fines bank for KYC lapses", "Mumbai-based lender penalised", hours_ago=1).id
    r = process_articles(cfg, factory)
    assert r.processed == 3 and r.rewrites_found == 1
    with factory() as s:
        assert s.get(models.Article, second).duplicate_of_id == first
        cats = {c.category_id for c in s.scalars(select(models.ArticleCategory)
                                                 .where(models.ArticleCategory.article_id == first))}
        cyber = s.scalar(select(models.Category.id).where(models.Category.key == "cybersecurity"))
        assert cyber in cats
        india = s.scalar(select(models.Country.id).where(models.Country.code == "IN"))
        assert s.get(models.ArticleCountry, (other, india)) is not None
    # Running again does nothing; reprocess redoes all without duplicating tags.
    assert process_articles(cfg, factory).processed == 0
    assert process_articles(cfg, factory, reprocess=True).processed == 3
    with factory() as s:
        n = len(s.scalars(select(models.ArticleCategory).where(models.ArticleCategory.article_id == first)).all())
    assert n == len(cats)


def test_publish_guard():
    safe = models.Article(url="https://ex.com/story", title="t", link_has_identifier=False,
                          published_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    flagged = models.Article(url="https://sebi.gov.in/order-aaacu1234k.html", title="t", link_has_identifier=True,
                             published_at=datetime(2026, 12, 1, tzinfo=timezone.utc))
    unflagged_but_pan = models.Article(url="https://sebi.gov.in/x-abcpd1234e.pdf", title="t", link_has_identifier=False)
    assert public_link(safe) == "https://ex.com/story"
    assert public_link(flagged) is None
    assert public_link(unflagged_but_pan) is None        # checked again at publish time
    assert citation(safe, "BBC") == "BBC, 1 Dec 2026 - https://ex.com/story"
    assert "link withheld" in citation(flagged, "SEBI")
    assert public_text("PAN AAACU1234K") == "PAN [PAN removed]"
