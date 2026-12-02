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


# ---- Regression cases from the first laptop review (2026-12-01) -------------------------------

def _keys(tagger, title, summary=None, hints=None):
    return [t.key for t in tagger.tag(title, summary, hints)]


@pytest.mark.parametrize("title,summary,hints,wrong", [
    ("GST changes from today: Automatic registration cancellation, new refund rules", "New compliance regulation for traders", [], "data_privacy"),
    ("Washington couple's pigs, goats spark rat row; court backs $1k daily penalties", "Compliance with the order", [], "data_privacy"),
    ("Anthropic's bombshell cryptography breakthrough is kind of fine, actually", None, [], "data_privacy"),
    ("Wedding photographer misses events, court fines him", None, [], "data_privacy"),
    ("Nvidia compliance chief, appointed to keep close eye on chip exports", None, [], "data_privacy"),
    ("Why has the highway ministry proposed steep penalties for some vehicles", None, [], "data_privacy"),
    ("Harmfulness Remains Linearly Decodable While Refusal Behavior Degrades under Benign Fine-Tuning",
     "safety compliance of models", ["ai"], "data_privacy"),
    ("Israeli extremists set fire to churches in West Bank, drawing outrage", None, [], "business_finance"),
    ("Sons denied access to late father's bank locker; they approach court and win", None, [], "business_finance"),
    ("Scientists urge end to impasse over UN climate reports", None, [], "technology"),
    ("Many recent earthquakes are more coincidence than cause for concern, scientists say", None, [], "technology"),
])
def test_false_positives_from_laptop_review(tagger, title, summary, hints, wrong):
    assert wrong not in _keys(tagger, title, summary, hints)


@pytest.mark.parametrize("title,summary,hints,right", [
    ("GDPRhub Academy: noyb launches GDPR learning platform", None, ["data_privacy"], "data_privacy"),
    ("Where You Are Changes What You Get: How Geography Shapes Web Security and Privacy", None, ["ai"], "data_privacy"),
    ("EDPB fines company for unlawful processing of personal data", None, [], "data_privacy"),
    ("Tata Sons board backs listing amid Tata Trusts opposition", "Move towards a public listing", [], "business_finance"),
    ("PNB, Bank of India hike MCLR from December 1", None, [], "business_finance"),
    ("German startup Isar Aerospace to build heavy-lift rockets", None, [], "technology"),
])
def test_true_positives_still_tagged(tagger, title, summary, hints, right):
    assert right in _keys(tagger, title, summary, hints)


def test_keralam_counts_as_india():
    assert "IN" in find_countries("Family alleges medical negligence in Keralam's Kannur hospital")


# ---- Duplicate grouping --------------------------------------------------------------------

def _src_ids(s, *keys):
    return [s.scalar(select(models.Source.id).where(models.Source.key == k)) for k in keys]


def test_copies_point_at_the_first_published_not_first_collected(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        a, b, c = _src_ids(s, "krebs", "bleepingcomputer", "securityweek")
        # Collected in this order, but the third one was published first.
        x = _add(s, a, "Army base Fort Hood shooting leaves three soldiers wounded", hours_ago=2).id
        y = _add(s, b, "Fort Hood shooting leaves three soldiers wounded at army base", hours_ago=1).id
        z = _add(s, c, "Three soldiers wounded in Fort Hood army base shooting", hours_ago=5).id
    process_articles(cfg, factory)
    with factory() as s:
        assert s.get(models.Article, z).duplicate_of_id is None          # earliest is the original
        assert s.get(models.Article, x).duplicate_of_id == z
        assert s.get(models.Article, y).duplicate_of_id == z             # never a copy of a copy


def test_explainers_are_not_linked_to_news(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        a, b = _src_ids(s, "bbc_world", "aljazeera")
        news = _add(s, a, "Kim Jong Un arrives in China for talks with Xi Jinping", hours_ago=3).id
        why = _add(s, b, "Why is Kim Jong Un arriving in China for talks with Xi Jinping now?", hours_ago=2).id
    process_articles(cfg, factory)
    with factory() as s:
        assert s.get(models.Article, why).duplicate_of_id is None
        assert s.get(models.Article, news).duplicate_of_id is None


def test_window_is_checked_per_pair(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        a, b = _src_ids(s, "krebs", "bleepingcomputer")
        old = _add(s, a, "Major outage hits cloud provider across Europe and Asia", hours_ago=24 * 5).id
        new = _add(s, b, "Major outage hits cloud provider across Europe and Asia today", hours_ago=1).id
    process_articles(cfg, factory)
    with factory() as s:
        assert s.get(models.Article, new).duplicate_of_id is None
        assert s.get(models.Article, old).duplicate_of_id is None


def test_reprocess_repairs_wrong_links(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        a, b = _src_ids(s, "krebs", "bleepingcomputer")
        unrelated1 = _add(s, a, "Bank raises interest rates again", hours_ago=2).id
        unrelated2 = _add(s, b, "Volcano erupts on remote island chain", hours_ago=1)
        unrelated2.duplicate_of_id = unrelated1          # a bad link from an older version
        u2 = unrelated2.id
    process_articles(cfg, factory, reprocess=True)
    with factory() as s:
        assert s.get(models.Article, u2).duplicate_of_id is None


# ---- Regression cases from the second laptop review (random sample) -------------------------

@pytest.mark.parametrize("title,summary,wrong", [
    ("Woman shares old chat's screenshot on WhatsApp, internet reacts", None, "business_finance"),
    ("Actor shares what helped him lose 20 kg", None, "business_finance"),
    ("Critical Drupal flaw allows full site takeover", None, "business_finance"),
    ("New Android malware targets banking apps across Europe", None, "business_finance"),
    ("Critical WordPress WP Rocket vulnerability exploited days after patching", None, "technology"),
    ("Hex.pm package manager hacked; developers urged to rotate keys", "operating system packages affected", "technology"),
    ("Android TV boxes conscripted into botnet", None, "technology"),
    ("Jensen Huang faces a tightrope walk before Congress amid Nvidia spy scandal", None, "technology"),
    ("AWS Backup adds data protection for new storage types", None, "data_privacy"),
    ("Letting AI act without losing control: a study of agent oversight", None, "data_privacy"),
])
def test_second_review_false_positives(tagger, title, summary, wrong):
    assert wrong not in _keys(tagger, title, summary)


@pytest.mark.parametrize("title,summary,right", [
    ("Infosys shares jump 5% after strong quarterly guidance", None, "business_finance"),
    ("Rival launches hostile takeover bid for chipmaker", None, "business_finance"),
    ("EU AI Act obligations for general-purpose models take effect", None, "data_privacy"),
    ("Irish Data Protection Commission fines social network", None, "data_privacy"),
    ("German startup Isar Aerospace to build heavy-lift rockets", None, "technology"),
])
def test_second_review_true_positives(tagger, title, summary, right):
    assert right in _keys(tagger, title, summary)


def test_default_category_only_when_nothing_matches(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        sebi, arxiv = _src_ids(s, "sebi", "arxiv_rss")
        plain = _add(s, sebi, "Clarification regarding market infrastructure institutions").id
        paper = _add(s, arxiv, "Sparse attention for long-context sequence modelling").id
        sec_paper = _add(s, arxiv, "Detecting ransomware with system-call traces").id
    process_articles(cfg, factory)
    with factory() as s:
        def primary(aid):
            cid = s.get(models.Article, aid).primary_category_id
            return s.get(models.Category, cid).key if cid else None
        assert primary(plain) == "business_finance"
        assert primary(paper) == "ai"
        assert primary(sec_paper) == "cybersecurity"        # keywords win over the default


def test_preview_and_weak_matches_not_grouped(cfg):
    """The 'Xi to host Kim' case: previews stay separate; every copy matches its original directly."""
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        hindu, bbc, dw, f24 = _src_ids(s, "the_hindu_intl", "bbc_world", "dw_all", "france24")
        preview = _add(s, hindu, "Xi Jinping to host Kim Jong Un in Beijing for state visit", hours_ago=40).id
        meets = _add(s, bbc, "Kim Jong Un meets Xi Jinping in Beijing on state visit", hours_ago=12).id
        meets2 = _add(s, dw, "Xi Jinping meets Kim Jong Un in Beijing during state visit", hours_ago=11).id
        arrives = _add(s, f24, "Kim Jong Un arrives in Beijing by armoured train", hours_ago=13).id
        later_same_src = _add(s, hindu, "Kim Jong Un meets Xi Jinping in Beijing, state media say", hours_ago=10).id
    process_articles(cfg, factory)
    with factory() as s:
        dup = {i: s.get(models.Article, i).duplicate_of_id for i in (preview, meets, meets2, arrives, later_same_src)}
    assert dup[preview] is None                       # preview never grouped
    assert dup[meets] is None and dup[meets2] == meets
    assert dup[arrives] is None                       # too different from "meets"
    assert dup[later_same_src] in (None, meets)       # never linked to its own source's article
    targets = {v for v in dup.values() if v}
    assert all(dup[t] is None for t in targets)       # no chains


@pytest.mark.parametrize("title,summary,wrong", [
    ("Greek regulator fines hospital over GDPR breaches", None, "cybersecurity"),
    ("Disease outbreaks near gold mines worry health officials", "investors and locals alike", "business_finance"),
    ("Nasdaq-listed AI firm unveils new guardrails for chatbots", None, "business_finance"),
    ("New Android fraud toolkit sold on dark web", None, "technology"),
])
def test_third_review_false_positives(tagger, title, summary, wrong):
    assert wrong not in _keys(tagger, title, summary)


@pytest.mark.parametrize("title,summary,right", [
    ("Differentially Private statistics for ECG data", None, "data_privacy"),
    ("Greek regulator fines hospital over GDPR breaches", None, "data_privacy"),
    ("Two Meesho directors resign ahead of IPO", None, "business_finance"),
    ("Foreign investment in Indian property hits record", None, "business_finance"),
])
def test_third_review_true_positives(tagger, title, summary, right):
    assert right in _keys(tagger, title, summary)
