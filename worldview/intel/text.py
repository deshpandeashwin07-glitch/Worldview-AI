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
time back know like also another other own see sees look looks call calls plan plans move moves
he she they his her their them we our you your i me my reportedly reporting considering following according""".split())

_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-']+|\d+(?:\.\d+)?%?")

# Legal and notice boilerplate that regulators repeat in every title (SEBI, RBI ...).
# Removed before comparing, so two unrelated orders do not look alike.
BOILERPLATE_RE = re.compile(
    r"\b(adjudication orders?|settlement orders?|final orders?|interim orders?|release orders?|"
    r"recovery certificates?|notices? of demand|demand notices?|notices? of attachment|completion notices?|"
    r"in the matters? of|in respect of|press release|order against|orders? under section \d+\w*|"
    r"orders? for compliance|general remittance orders?|appeal no\.?\s*\d+(/\d+)?|filed by)\b",
    re.IGNORECASE)

# Ordinary news-event words. Matched on their stem, whatever the capitalisation,
# because Title Case headlines capitalise everything.
EVENT_STEMS = set("""attack cyberattack breach hack hacker leak exploit vulnerability vulnerabilities flaw patch
ransomware malware phishing outage disrupt steal stole stolen expose fine penalty sanction ban block suspend arrest
charge sentence convict jail court judge sue lawsuit rule ruling verdict appeal investigation investigate probe raid
detect warn alert launch release unveil announce acquire acquisition merge merger deal buy sell sold sale ipo listing
fund funding raise invest stake layoff cut resign quit appoint hire fire elect election vote win won lost defeat
kill dead die death injure injury strike bomb missile war ceasefire truce protest riot storm flood earthquake
wildfire crash collapse shut shutdown close closure open reopen border visit meet summit talks agreement treaty pact tariff tax rate
inflation recession default bankrupt bankruptcy delay postpone pause cancel recall approve reject veto pass
execute execution extradite deport""".split())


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
_EVENT_PREFIX = ("vulnerab", "investigat", "cyberattack")


def is_event_word(w: str) -> bool:
    """Exact stem match (so "bank" is not "ban"); long stems also match as prefixes."""
    st = stem(w)
    return st in _EVENT_EXACT or st.startswith(_EVENT_PREFIX)


def strip_boilerplate(text: str | None) -> str:
    return BOILERPLATE_RE.sub(" ", text or "")


# Country adjectives -> country, so "Canadian government" matches "Canada". A fixed list:
# guessing from spelling maps "eurozone" to the EU and misses "British", "French".
DEMONYMS = {
    "canadian": "canada", "indian": "india", "chinese": "china", "american": "united states",
    "british": "britain", "english": "britain", "french": "france", "german": "germany", "spanish": "spain",
    "italian": "italy", "dutch": "netherlands", "swiss": "switzerland", "japanese": "japan", "korean": "korea",
    "russian": "russia", "ukrainian": "ukraine", "israeli": "israel", "palestinian": "palestine",
    "iranian": "iran", "iraqi": "iraq", "syrian": "syria", "lebanese": "lebanon", "turkish": "turkey",
    "saudi": "saudi arabia", "emirati": "uae", "pakistani": "pakistan", "bangladeshi": "bangladesh",
    "afghan": "afghanistan", "nepali": "nepal", "sri lankan": "sri lanka", "australian": "australia",
    "brazilian": "brazil", "mexican": "mexico", "estonian": "estonia", "polish": "poland", "swedish": "sweden",
    "norwegian": "norway", "danish": "denmark", "finnish": "finland", "irish": "ireland", "egyptian": "egypt",
    "nigerian": "nigeria", "south african": "south africa", "taiwanese": "taiwan", "vietnamese": "vietnam",
    "indonesian": "indonesia", "singaporean": "singapore", "malaysian": "malaysia", "filipino": "philippines",
    "thai": "thailand", "venezuelan": "venezuela", "argentine": "argentina", "argentinian": "argentina",
}



def words(text: str | None) -> list[str]:
    """Lower-case content words, stopwords, generic words and legal boilerplate removed.

    Possessives are dropped (Estonia's -> estonia), hyphens joined (cyber-attack ->
    cyberattack) and country adjectives mapped to the country (Canadian -> canada).
    """
    out = []
    for w in _WORD_RE.findall(strip_boilerplate(text)):
        w = w.lower().replace("\u2019", "'")
        if w.endswith("'s"):
            w = w[:-2]
        w = w.strip("-'").replace("-", "")
        w = DEMONYMS.get(w, w)
        if len(w) > 1 and w not in STOPWORDS and w not in GENERIC:
            out.append(w)
    return out


def bigrams(ws: list[str]) -> list[str]:
    return [f"{a} {b}" for a, b in zip(ws, ws[1:])]


def article_terms(title: str, summary: str | None, summary_chars: int = 400) -> Counter:
    """Weighted bag of word stems: headline words count double, plus headline word pairs.

    Stems make "suspects"/"suspected" and "cyberattacks"/"cyberattack" match.
    """
    tw = [stem(w) for w in words(title)]
    c = Counter()
    for w in tw:
        c[w] += 2.0
    for b in bigrams(tw):
        c[b] += 1.0
    for w in words((summary or "")[:summary_chars]):
        c[stem(w)] += 1.0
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


_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?")
_DAY = r"\d{1,2}(?:st|nd|rd|th)?(?:\s*[-\u2013]\s*\d{1,2}(?:st|nd|rd|th)?)?"
_YEAR = r"(?:19|20)\d{2}"
DATE_RE = re.compile(
    rf"\b{_DAY}\s+(?:of\s+)?{_MONTH}(?:,?\s+{_YEAR})?\b"          # 28 October 2026, 28-29 May
    rf"|\b{_MONTH}\s+{_DAY}(?:,?\s+{_YEAR})?\b"                   # October 28, 2026 / May 28
    rf"|\b{_MONTH}\s+{_YEAR}\b"                                     # October 2026
    rf"|\b{_YEAR}\b",                                                # 2026
    re.IGNORECASE)


def strip_dates(text: str | None) -> str:
    """Remove full dates (day + month, month + year, years) from the raw text.

    Done before stopwords are removed, so "28-29 May 2026" is caught (the verb
    "may" alone is not a month), and "28 killed in October floods" keeps 28.
    """
    return DATE_RE.sub(" ", text or "")


def headline_stems(title: str) -> set[str]:
    """Headline word stems used for matching. Dates are left out: two routine notices
    "dated 28 October 2026" share words but not a story. Other numbers ("182 banks",
    "28 killed") and plain month names ("November sales") still count."""
    return {stem(w) for w in words(strip_dates(title))}


def event_words(title: str, summary: str | None, ordinary: set[str] | None = None) -> set[str]:
    """Stems of headline words that describe what happened, not who.

    A word counts when it is a known event word ("shuts", "Cyberattack",
    "fined"), whatever its case, or when it appears in lower case somewhere in
    the title or summary, or in other articles (`ordinary`), so it is an
    ordinary word, not a name. Names such as
    Apple or App Store do not count, so two stories that only share a company
    name stay apart.
    """
    lower_seen = {w.lower() for w in _WORD_RE.findall(f"{title} {summary or ''}") if w[:1].islower()}
    if ordinary:
        lower_seen |= ordinary          # Title Case headlines: words other articles use in lower case
    return {stem(w) for w in words(title)
            if is_event_word(w) or (w in lower_seen and w not in WEAK_WORDS)}


# Ordinary words too vague to show two headlines describe the same event.
WEAK_WORDS = set("""against word words back board government officials official state country party leader leaders
home public services service users user people news questions question claims claim role amid plan plans team
need needs life way part case cases issue issues bill bills law laws act model models policy rate rates""".split())


SHOPPING_RE = re.compile(
    r"\b(black friday|cyber monday|prime day|boxing day|holiday|christmas|memorial day|labor day|presidents'? day)"
    r"\b[\w\s,&'-]{0,30}\bdeals?\b"
    r"|\bbest\b[\w\s,&'-]{0,40}\bdeals?\b|\bdeals? (under|from) [$£€₹]|\bdeals? of the (day|week)\b"
    r"|\b(coupons?|promo codes?|discount codes?|gift guide|gift ideas|buying guide|stocking stuffers)\b"
    r"|\bup to \d+% off\b|[$£€₹]\d+ off\b|\b(lowest|all-time low|best) price\b"
    r"|\b(are|is) on sale\b|\bon sale (for|now|right now)\b"
    r"|^\s*(the\s+)?\d+\s+best\b|^\s*(the\s+)?best\b.*\b(to buy|for \d{4}|right now|we'?ve tested|\(\d{4}\))",
    re.IGNORECASE)
NEWS_ABOUT_SALES_RE = re.compile(r"\b(spending|shoppers spent|record sales|sales (rose|fell|hit|jump|drop)|"
                                 r"retail(er)? stocks?|retailers?)\b", re.IGNORECASE)
NOT_INTELLIGENCE_RE = re.compile(r"\b(horoscopes?|astrolog\w*|zodiac|tarot|numerology|lucky (number|colou?r))\b",
                                 re.IGNORECASE)


def is_shopping(title: str | None) -> bool:
    """Deal round-ups and buying guides: useful to readers, but not intelligence.

    "deal" alone is NOT enough: trade deals, takeovers and share deals are news.
    """
    t = title or ""
    return bool(SHOPPING_RE.search(t)) and not NEWS_ABOUT_SALES_RE.search(t)


def exclusion_reason(title: str | None) -> str | None:
    """Why an article is not intelligence ("shopping", "horoscope"), or None."""
    if is_shopping(title):
        return "shopping"
    if NOT_INTELLIGENCE_RE.search(title or ""):
        return "horoscope"
    return None


def is_not_intelligence(title: str | None) -> bool:
    """Shopping guides, horoscopes and similar: left out of topics and trends."""
    return exclusion_reason(title) is not None


LIVE_OR_ROUNDUP_RE = re.compile(r"^\s*(who|what|why|how|where|when) (is|was|are|were|did|does)\b|\blive\b|live updates|as it happened|\bnewsletter\b|\bbriefing\b|"
                                r"morning brief|top stories|week in review|\bvideo:", re.IGNORECASE)


def ordinary_words(articles, min_articles: int = 2) -> set[str]:
    """Words seen in lower case in at least `min_articles` titles or summaries: not names."""
    seen: Counter = Counter()
    for a in articles:
        seen.update({w.lower() for w in _WORD_RE.findall(f"{a.title} {a.summary or ''}") if w[:1].islower()})
    return {w for w, n in seen.items() if n >= min_articles}


def anchor_words(title: str, ordinary: set[str]) -> set[str]:
    """Stems of headline names and numbers ("who/what"): words never used as ordinary words."""
    out = set()
    for w in words(title):
        if any(ch.isdigit() for ch in w) or (w not in ordinary and w not in WEAK_WORDS and not is_event_word(w)):
            out.add(stem(w))
    return out
