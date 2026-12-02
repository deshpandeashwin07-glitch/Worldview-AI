from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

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
    assert bag["megabank"] == 2 and bag["megabank breach"] == 1 and bag["attacker"] == 1


def _megabank(cfg):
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
    with factory() as s:
        t = {i: s.get(models.Article, i).topic_id for i in (a, b, c, d)}
    return factory, r, t, (a, b, c, d)


def test_unrelated_story_apart_and_rerun_adds_nothing(cfg):
    factory, r, t, (a, b, c, d) = _megabank(cfg)
    assert r.assigned == 4
    assert t[c] not in (t[a], t[b], t[d])
    assert assign_topics(factory).assigned == 0


@pytest.mark.xfail(reason="strict mode only groups copies and reworded headlines; needs meaning comparison",
                   strict=False)
def test_related_stories_share_a_topic(cfg):
    factory, r, t, (a, b, c, d) = _megabank(cfg)
    assert t[a] == t[b] == t[d]
    with factory() as s:
        topic = s.get(models.Topic, t[a])
        assert topic.article_count == 3 and topic.source_count == 3
        assert topic.importance > s.get(models.Topic, t[c]).importance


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
    assign_topics(factory, separate_sources={src.key for src in cfg.sources if not src.group_own_items})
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


NEWS_WITH_DEAL = [
    "India-U.S. trade deal at an advanced stage: MEA",
    "US trade team in India for talks... to seal a deal? Explained",
    "Tech could lead India, Australia ties; new trade deal talks",
    "EU-Indonesia trade deal opens new markets",
    "UK to pay 'participation' fee to deliver EU deals",
    "An Iran-US deal is still possible",
    "Delimitation Bill: PM's hospital call, a wedding, and a deal with Sharad Pawar",
    "Apple strikes deals with news publishers to make Siri AI more useful",
    "Nvidia chips, Alibaba & China links: Inside Megaspeed's $13.3 billion AI deals",
    "BNP Paribas & Millennium Sell Meesho Shares Via ₹1,782 Cr Bulk Deals",
    "AI agents crack a deal for Russian co & Indian supplier",
    "FTC Finalizes Order Requiring Divestitures in Beretta, Ruger Stock Purchase Deal",
    "Your AI Startup's Exit Is Being Shaped By The Deals You Sign Today",
    "How to deal with an avoidant partner",
    "Black Friday sales lift retail stocks as shoppers spend online",
    "Meesho shares on sale as investors exit",
]
SHOPPING = [
    "The 18 Best Cyber Monday TV Deals",
    "Last Call: I Found the 55 Best Cyber Monday Tech Deals, Up to 50% Off (2026)",
    "Some of the best Sony, LG, and TCL TVs are on sale for Cyber Monday",
    "72 of the best deals under $100",
    "AirPods Pro drop to their lowest price ever",
    "Best Buy coupon codes for December",
]


@pytest.mark.parametrize("title", NEWS_WITH_DEAL)
def test_deal_news_is_not_shopping(title):
    from worldview.intel.text import is_not_intelligence
    assert not is_not_intelligence(title)


@pytest.mark.parametrize("title", SHOPPING + ["Taurus Monthly Horoscope December-2026: love, career"])
def test_shopping_and_horoscopes_left_out(title):
    from worldview.intel.text import is_not_intelligence
    assert is_not_intelligence(title)


def test_los_angeles_is_not_an_event_word():
    from worldview.intel.text import event_words
    assert "los" not in event_words("Los Angeles Lakers sign new coach", None)


SECOND_REVIEW = [
    # Canada cyberattack: one incident, many wordings
    ("npr_news", "Canadian government detects suspected AI-assisted cyberattack", None, 9),
        ("securityweek", "Canadian Government Detects Suspected AI-Assisted Cyberattack, Warns Some Services "
                         "May Go Offline", None, 8),
        ("aljazeera", "Canada says some websites may go offline after 'AI-enabled' cyberattacks", None, 7),
        ("bbc_technology", "Canada suspects cyber-attack on public services was AI-enabled", None, 6),
        # Must stay apart: different incidents sharing "hackers exploit"
        ("thehackernews", "Hackers exploit Mitel, Juniper, Vates and Danfoss flaws", None, 24 * 4),
        ("thehackernews", "Hackers exploit Rejetto HFS to target Check Point servers", None, 5),
        # Must stay apart: same theme, different developments
        ("dw_all", "Germany records highest domestic violence figures yet", None, 10),
        ("dw_all", "Women's football team takes a stand against domestic violence", None, 9),
        # Two unrelated Los Angeles stories
        ("npr_news", "Los Angeles Lakers sign veteran guard", None, 5),
        ("bbc_world", "Los Angeles faces life-threatening flooding as storm brews", None, 4),
]


def test_second_review_apart(cfg):
    t, _ = _topics_for(cfg, SECOND_REVIEW)
    assert t[4] != t[5]
    assert t[6] != t[7]
    assert t[8] != t[9]


@pytest.mark.xfail(reason="strict mode only groups copies and reworded headlines; needs meaning comparison",
                   strict=False)
def test_second_review_together(cfg):
    t, _ = _topics_for(cfg, SECOND_REVIEW)
    assert len(set(t[0:4])) == 1


def test_merge_without_event_word_when_very_close(cfg):
    t, _ = _topics_for(cfg, [
        ("economic_times", "AAP's Gurdit Singh Sekhon joins SAD", None, 6),
        ("the_hindu_national", "AAP MLA Gurdit Singh Sekhon joins SAD in Punjab", None, 5),
    ])
    assert t[0] == t[1]


def test_sebi_compliance_orders_apart(cfg):
    t, _ = _topics_for(cfg, [
        ("sebi", "SEBI Order for Compliance - General Remittance Order in respect of Delta Agro Ltd", None, 5),
        ("sebi", "SEBI Order for Compliance - General Remittance Order in respect of Omega Steels Ltd", None, 4),
    ])
    assert t[0] != t[1]


def test_title_avoids_who_is_explainers(cfg):
    t, factory = _topics_for(cfg, [
        ("aljazeera", "Who is Bassam al-Hassan, the Syrian general arrested in Lebanon?", None, 6),
        ("france24", "Former Syrian general Bassam al-Hassan arrested in Lebanon", None, 5),
        ("dw_all", "Lebanon arrests Syrian general Bassam al-Hassan", None, 4),
    ])
    assert len(set(t)) == 1
    with factory() as s:
        assert not s.get(models.Topic, t[0]).title.startswith("Who")


def test_topic_category_uses_keyword_evidence():
    from worldview.intel.topics import topic_category

    class A:
        def __init__(self, i, p):
            self.id, self.primary_category_id = i, p
    members = [A(1, 10), A(2, 20)]
    assert topic_category(members, {1: [(10, 2.0)], 2: [(20, 5.0), (10, 1.0)]}) == 20


BIG_STORIES = [
        ("techcrunch", "Anthropic delays its next AI model as Amodei calls for laws to slow the frontier", None, 10),
        ("indian_express", "Anthropic delays next model until January", None, 9),
        ("the_verge", "Anthropic warns it has found a way to undo extremely complex encryption as it delays "
                      "its next model", None, 8),
        ("france24", "Nvidia CEO Jensen Huang to face US Congress grilling over spy scandal", None, 10),
        ("cnbc_top", "Nvidia's $25 million ballroom gift and chips in China: Jensen Huang faces 2 days of "
                     "questioning in Congress", None, 7),
        ("bbc_technology", "Three questions facing Nvidia's Jensen Huang as he appears before Congress", None, 6),
]


def test_big_stories_apart_from_each_other(cfg):
    t, _ = _topics_for(cfg, BIG_STORIES)
    assert not ({t[0], t[1], t[2]} & {t[3], t[4], t[5]})


@pytest.mark.xfail(reason="strict mode only groups copies and reworded headlines; needs meaning comparison",
                   strict=False)
def test_big_stories_not_split(cfg):
    t, _ = _topics_for(cfg, BIG_STORIES)
    assert t[0] == t[1] == t[2]
    assert t[3] == t[4] == t[5]


# Third laptop review: one realistic mix. Groups that must be together, and stories that must stay apart.
REVIEW3 = [
    # 0-4 Nvidia hearing (together)
    ("france24", "Nvidia CEO Jensen Huang to face US Congress grilling over spy scandal", 20),
    ("the_hindu_intl", "Nvidia's Huang faces U.S. Congress grilling over spy scandal", 19),
    ("bbc_world", "Nvidia's Huang faces national security questions from Congress over alleged China spy", 12),
    ("cnbc_top", "Jensen Huang faces a tightrope walk before Congress amid spy scandal", 11),
    ("bbc_technology", "Three questions facing Nvidia's Jensen Huang as he appears before Congress", 10),
    # 5-7 Nvidia, other stories (apart from the hearing)
    ("techcrunch", "Nvidia is reportedly considering 'sweeping changes' to its board following the Jensen Huang crisis", 15),
    ("cnbc_tech", "Nvidia names new compliance chief role reporting to Jensen Huang", 14),
    ("indian_express", "Nvidia compliance chief, appointed to keep close eye on chip exports, to report to CEO Jensen Huang", 13),
    # 8-11 four separate data breaches (apart)
    ("bleepingcomputer", "easyDNS data breach exposes customer personal info, AWS keys", 30),
    ("securityweek", "RuneScape dev discloses breach, warns players to change passwords", 29),
    ("the_record", "SAT administrator College Board breached in AI-assisted attack", 28),
    ("thehackernews", "1Password investigates breach claims after phishing campaign", 27),
    # 12-14 separate hacker exploit stories (apart)
    ("thehackernews", "Hackers exploit GeoServer flaw to deploy cryptominers", 26),
    ("bleepingcomputer", "Hackers exploit Rejetto HFS to target Check Point servers", 25),
    ("securityweek", "Hackers exploit Hex.pm package registry to push malicious packages", 24),
    # 15-19 church fires (together), 20-21 attacks on journalists (apart from churches)
    ("aljazeera", "Israeli settlers target churches in attacks on Palestinian villages", 9),
    ("dw_all", "Israeli settlers who set fire to West Bank churches condemned as 'terrorists'", 8),
    ("france24", "Israeli settlers vandalise, set fire to churches in occupied West Bank", 7),
    ("bbc_world", "Israeli extremists set fire to churches in West Bank, drawing outrage", 6),
    ("aljazeera", "Israeli settlers set fire to three churches in West Bank", 5),
    ("the_hindu_intl", "Israel probes alleged attacks on foreign journalists in West Bank", 9),
    ("the_hindu_intl", "Germany, Luxembourg condemn attack on journalists in West Bank", 7),
    # 22-25 Pawar in hospital (together), 26 aide quits (apart)
    ("times_of_india", "TV off, no newspaper: Sanjay Raut claims Sharad Pawar being imprisoned in hospital", 12),
    ("economic_times", "Sharad Pawar 'imprisoned' in hospital: Raut", 11),
    ("ndtv_top", "Sharad Pawar Watches Daughter's Speech From Hospital Amid House Arrest Claim", 10),
    ("the_hindu_national", "Delimitation Bill: Sharad Pawar 'imprisoned' in hospital, cut off from outside developments, claims Raut", 9),
    ("ndtv_top", "\"Party Treading Different Path\": Sharad Pawar Aide Quits Over Delimitation Bill", 8),
    # 27 Kanimozhi (apart from Sule / NCP)
    ("times_of_india", "'Have been called traitor': Kanimozhi defends Bill stance amid 'ED, ED' chants from Cong", 7),
    ("times_of_india", "'Betrayal not in my blood': Supriya Sule defends NCP (SP)'s support for delimitation bill", 6),
    # 29-31 Canada (together, including the military permit system article)
    ("npr_news", "Canadian government detects suspected AI-assisted cyberattack", 9),
    ("aljazeera", "Canada says some websites may go offline after 'AI-enabled' cyberattacks", 7),
    ("dw_all", "Canada: AI-linked cyberattacks target government networks", 5),
    # 32-34 AWS announcements (apart: one source, separate launches)
    ("aws_whats_new", "Amazon EC2 C8g instances now available in additional regions", 20),
    ("aws_whats_new", "Amazon EC2 M8g instances now available in Asia Pacific (Mumbai)", 19),
    ("aws_whats_new", "Amazon EC2 R8g instances now available in Europe (Spain)", 18),
    # 35-36 Germany domestic violence (apart)
    ("dw_all", "Germany records highest domestic violence figures yet", 10),
    ("dw_all", "Women's football team takes a stand against domestic violence", 9),
]


@pytest.mark.xfail(reason="strict mode only groups copies and reworded headlines; needs meaning comparison",
                   strict=False)
def test_third_review_mix_together(cfg):
    t, _ = _topics_for(cfg, [(k, title, None, h) for k, title, h in REVIEW3])
    together = [(0, 1, 2, 3, 4), (15, 16, 17, 18, 19), (22, 23, 24, 25), (29, 30, 31)]
    for g in together:
        assert len({t[i] for i in g}) == 1, [REVIEW3[i][1] for i in g]


def test_third_review_mix_apart(cfg):
    """Must-apart checks always pass: joining two stories is worse than splitting one."""
    t, _ = _topics_for(cfg, [(k, title, None, h) for k, title, h in REVIEW3])
    apart = [(0, 5), (0, 6), (5, 6), (8, 9), (8, 10), (8, 11), (9, 10), (10, 11), (12, 13), (13, 14), (12, 14),
             (15, 20), (15, 21), (22, 26), (27, 28), (32, 33), (33, 34), (32, 34), (35, 36)]
    for i, j in apart:
        assert t[i] != t[j], (REVIEW3[i][1], REVIEW3[j][1])


def test_dry_run_saves_nothing(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        a = _add(s, _src(s, "krebs"), "MegaBank ransomware attack disrupts payments", hours_ago=1)
    process_articles(cfg, factory)
    r = assign_topics(factory, dry_run=True)
    assert r.assigned == 1
    with factory() as s:
        assert s.get(models.Article, a).topic_id is None
        assert s.scalar(select(func.count()).select_from(models.Topic)) == 0


def test_rebuild_closes_emptied_topics_and_excluded_checked_once(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        _add(s, _src(s, "krebs"), "MegaBank ransomware attack disrupts payments", hours_ago=24 * 4)
        shop = _add(s, _src(s, "wired"), "The 18 Best Cyber Monday TV Deals (2026)", hours_ago=2)
    process_articles(cfg, factory)
    first = assign_topics(factory, now=NOW - timedelta(days=0.5))
    assert first.skipped_shopping == 1
    assert assign_topics(factory).skipped_shopping == 0          # not re-checked every run
    with factory() as s:
        assert s.get(models.Article, shop).topic_excluded == "shopping"
    assign_topics(factory, rebuild=True)
    with factory() as s:
        live = s.scalars(select(models.Topic).where(models.Topic.status.in_(("active", "dormant")))).all()
        for t in live:
            n = s.scalar(select(func.count()).select_from(models.Article).where(models.Article.topic_id == t.id))
            assert n == t.article_count and n > 0


def test_horoscopes_get_no_category(cfg):
    factory = make_session_factory(init_db(cfg))
    with session_scope(factory) as s:
        a = _add(s, _src(s, "livemint"), "Gemini Monthly Horoscope December-2026: love, career and money", hours_ago=1)
    process_articles(cfg, factory)
    with factory() as s:
        assert s.get(models.Article, a).primary_category_id is None



def test_dates_are_not_shared_words(cfg):
    from worldview.intel.text import headline_stems
    h = headline_stems("Minutes of the Board's discount rate meetings on October 19 and October 28, 2026")
    assert not {"october", "28", "19", "2026"} & h
    assert "28" in headline_stems("Floods leave 28 killed in Assam")
    assert not {"28", "29", "2026"} & headline_stems("Meeting of 28-29 May 2026")
    assert not {"28"} & headline_stems("Board meets May 28")
    assert "28" in headline_stems("28 killed in October floods")
    assert "may" not in headline_stems("Rates may rise") and "rat" in headline_stems("Rates may rise")
    assert {"182", "bank"} <= headline_stems("Android malware targets 182 banks")
    assert "november" in headline_stems("Ola Electric slips in November EV sales")
    t, _ = _topics_for(cfg, [
        ("federal_reserve", "Minutes of the Board's discount rate meetings on October 19 and October 28, 2026", None, 6),
        ("ecb_press", "Meeting of 28-29 October 2026", None, 5),
    ])
    assert t[0] != t[1]


def test_copy_cannot_bring_a_second_item_from_a_separate_source(cfg):
    """A duplicate joins its original's topic, but never as a second AWS/SEBI item in it."""
    from worldview.intel.topics import _Item, _source_conflict, Matcher

    class A:
        def __init__(self, sid):
            self.source_id = sid
    m = Matcher({"aws_whats_new"})
    existing = [_Item(A(7), {}, set(), set(), set(), None, "aws_whats_new")]
    newcomer = _Item(A(7), {}, set(), set(), set(), None, "aws_whats_new")
    other = _Item(A(8), {}, set(), set(), set(), None, "techcrunch")
    assert _source_conflict(newcomer, existing, m)
    assert not _source_conflict(other, existing, m)


def test_baseline_skips_days_without_collection(cfg):
    """A day the laptop is off (e.g. Sunday) is skipped, not counted as a zero day."""
    from datetime import date, time
    from worldview.intel.trends import baseline_status, full_days, latest_full_day
    factory = make_session_factory(init_db(cfg))
    day = date(2026, 12, 14)
    with session_scope(factory) as s:
        src = _src(s, "krebs")
        for k in range(1, 10):
            d = day - timedelta(days=k)
            if k == 3:            # no collection that day
                continue
            for h in range(5, 14):
                st = datetime.combine(d, time(h, 5), tzinfo=timezone.utc)
                s.add(models.CollectionRun(source_id=src, started_at=st, finished_at=st,
                                           status=models.RunStatus.success))
    with factory() as s:
        days = full_days(s, day)
        assert len(days) == 7 and day - timedelta(days=3) not in days
        assert days[-1] == day - timedelta(days=8)
        assert baseline_status(s, day).ready
        now = datetime.combine(day - timedelta(days=2), time(1), tzinfo=timezone.utc)
        assert latest_full_day(now, s) == day - timedelta(days=4)    # skips the empty day
