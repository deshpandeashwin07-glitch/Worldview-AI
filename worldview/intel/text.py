"""Small text helpers shared by the intelligence modules. Pure Python, no models."""

from __future__ import annotations

import math
import re
from collections import Counter

from worldview.process.dedupe import STOPWORDS

# Words too common in news headlines to say anything about a topic or trend.
GENERIC = set("""report reports reported update updates news today week year years day days first last latest
first big top key major help helps make makes get gets set sets via amid group company companies firm firms
people world global launch launches launched use uses using now one two three million billion per cent percent
time back know like also another other own see sees look looks call calls plan plans move moves""".split())

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-']+|\d+(?:\.\d+)?%?")

# Legal and notice boilerplate that regulators repeat in every title (SEBI, RBI ...).
# Removed before comparing, so two unrelated orders do not look alike.
BOILERPLATE_RE = re.compile(
    r"\b(adjudication orders?|settlement orders?|final orders?|interim orders?|release orders?|"
    r"recovery certificates?|notices? of demand|demand notices?|notices? of attachment|completion notices?|"
    r"in the matters? of|in respect of|press release|order against|orders? under section \d+\w*)\b",
    re.IGNORECASE)

# Ordinary news-event words. Matched on their stem, whatever the capitalisation,
# because Title Case headlines capitalise everything.
EVENT_STEMS = set("""attack cyberattack breach hack hacker leak exploit vulnerability vulnerabilities flaw patch
ransomware malware phishing outage disrupt steal stole stolen expose fine penalty sanction ban block suspend arrest
charge sentence convict jail court judge sue lawsuit rule ruling verdict appeal investigation investigate probe raid
detect warn alert launch release unveil announce acquire acquisition merge merger deal buy sell sold sale ipo listing
fund funding raise invest stake layoff cut resign quit appoint hire fire elect election vote win won lose loss defeat
kill dead die death injure injury strike bomb missile war ceasefire truce protest riot storm flood earthquake
wildfire crash collapse shut shutdown close closure open reopen border visit meet summit talks agreement treaty pact tariff tax rate
inflation recession default bankrupt bankruptcy delay postpone pause cancel recall approve reject veto pass bill law
act regulation regulator policy guideline consultation opt train model execute execution extradite deport""".split())


def stem(w: str) -> str:
    """Very light English stemmer: shuts/shut, closes/closing/closed/close, fines/fined."""
    for suf in ("ings", "ing", "edly", "ed", "es", "s"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: -len(suf)]
            break
    if w.endswith("e") and len(w) > 3:
        w = w[:-1]
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiou":
        w = w[:-1]                                   # banned -> bann -> ban
    return w


_EVENT_EXACT = {stem(e) for e in EVENT_STEMS}
_EVENT_PREFIX = ("vulnerab", "investigat", "regulat", "cyberattack")


def is_event_word(w: str) -> bool:
    """Exact stem match (so "bank" is not "ban"); long stems also match as prefixes."""
    st = stem(w)
    return st in _EVENT_EXACT or st.startswith(_EVENT_PREFIX)


def strip_boilerplate(text: str | None) -> str:
    return BOILERPLATE_RE.sub(" ", text or "")


def words(text: str | None) -> list[str]:
    """Lower-case content words, stopwords, generic words and legal boilerplate removed."""
    out = []
    for w in _WORD_RE.findall(strip_boilerplate(text)):
        w = w.lower().replace("\u2019", "'")
        if w.endswith("'s"):
            w = w[:-2]                       # Estonia's -> estonia
        w = w.strip("-'")
        if len(w) > 1 and w not in STOPWORDS and w not in GENERIC:
            out.append(w)
    return out


def bigrams(ws: list[str]) -> list[str]:
    return [f"{a} {b}" for a, b in zip(ws, ws[1:])]


def article_terms(title: str, summary: str | None, summary_chars: int = 400) -> Counter:
    """Weighted bag of words: headline words count double, plus headline bigrams."""
    tw = words(title)
    c = Counter()
    for w in tw:
        c[w] += 2.0
    for b in bigrams(tw):
        c[b] += 1.0
    for w in words((summary or "")[:summary_chars]):
        c[w] += 1.0
    return c


def tfidf(bag: Counter, idf: dict[str, float], default_idf: float) -> dict[str, float]:
    vec = {t: (1.0 + math.log(n)) * idf.get(t, default_idf) for t, n in bag.items() if n > 0}
    norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
    return {t: v / norm for t, v in vec.items()}


def cosine(a: dict[str, float], b: dict[str, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(v * b.get(t, 0.0) for t, v in a.items())


def build_idf(bags: list[Counter]) -> tuple[dict[str, float], float]:
    df = Counter()
    for bag in bags:
        df.update(bag.keys())
    n = max(len(bags), 1)
    idf = {t: math.log((1 + n) / (1 + d)) + 1.0 for t, d in df.items()}
    return idf, math.log(1 + n) + 1.0


def headline_stems(title: str) -> set[str]:
    return {stem(w) for w in words(title)}


def event_words(title: str, summary: str | None) -> set[str]:
    """Stems of headline words that describe what happened, not who.

    A word counts when it is a known event word ("shuts", "Cyberattack",
    "fined"), whatever its case, or when it appears in lower case somewhere in
    the title or summary (so it is an ordinary word, not a name). Names such as
    Apple or App Store do not count, so two stories that only share a company
    name stay apart.
    """
    lower_seen = {w.lower() for w in _WORD_RE.findall(f"{title} {summary or ''}") if w[:1].islower()}
    return {stem(w) for w in words(title) if w in lower_seen or is_event_word(w)}


SHOPPING_RE = re.compile(
    r"\b(deals?|coupons?|promo codes?|discount codes?|gift guide|gift ideas|buying guide|price drop|"
    r"on sale|% off|percent off)\b|^\s*(the\s+)?\d+\s+best\b|^\s*(the\s+)?best\b.*\b(to buy|for \d{4}|right now|"
    r"we'?ve tested|\(\d{4}\))", re.IGNORECASE)
NEWS_ABOUT_SALES_RE = re.compile(r"\b(spending|shoppers spent|record sales|sales (rose|fell|hit|jump|drop))\b",
                                 re.IGNORECASE)


def is_shopping(title: str | None) -> bool:
    """Deal round-ups and buying guides: useful to readers, but not intelligence."""
    t = title or ""
    return bool(SHOPPING_RE.search(t)) and not NEWS_ABOUT_SALES_RE.search(t)


LIVE_OR_ROUNDUP_RE = re.compile(r"\blive\b|live updates|as it happened|\bnewsletter\b|\bbriefing\b|"
                                r"morning brief|top stories|week in review|\bvideo:", re.IGNORECASE)
