"""Find which countries an article is about, from names, demonyms and major cities.

Matching is case-sensitive (country names are capitalised) and on whole words,
which avoids "china" (porcelain) or "us" (the pronoun). The source's own country
is NOT used: a British outlet often reports on other countries.
"""

from __future__ import annotations

import re
from collections import Counter

# code -> words that indicate it. Extend freely.
ALIASES: dict[str, list[str]] = {
    "IN": ["India", "Indian", "Indians", "New Delhi", "Delhi", "Mumbai", "Bengaluru", "Bangalore", "Chennai",
           "Hyderabad", "Kolkata", "Pune", "Ahmedabad", "Maharashtra", "Karnataka", "Tamil Nadu", "Kerala", "Keralam",
           "Gujarat", "Uttar Pradesh", "Andhra Pradesh", "Telangana", "Rajasthan", "Punjab", "Bihar", "Odisha",
           "West Bengal", "Assam", "Modi", "Lok Sabha", "Rajya Sabha", "MeitY", "SEBI", "RBI", "Sensex", "Nifty",
           "DPDP", "CERT-In", "UIDAI", "NSE", "BSE"],
    "US": ["United States", "U.S.", "USA", "American", "Americans", "Washington, D.C.", "White House", "US Congress",
           "US Senate", "Pentagon", "New York", "California", "Texas", "Silicon Valley", "San Francisco", "Federal Reserve",
           "FTC", "SEC", "FBI", "CISA", "Wall Street", "Trump", "Biden"],
    "GB": ["United Kingdom", "U.K.", "Britain", "British", "England", "Scotland", "Wales", "London", "Downing Street",
           "NCSC", "ICO", "Ofcom", "Bank of England"],
    "EU": ["European Union", "EU", "Brussels", "European Commission", "European Parliament", "EDPB", "ECB", "GDPR",
           "AI Act", "Eurozone", "eurozone"],
    "CN": ["China", "Chinese", "Beijing", "Shanghai", "Shenzhen", "Hong Kong-listed", "Xi Jinping", "Huawei", "Alibaba",
           "Tencent", "Baidu", "ByteDance"],
    "JP": ["Japan", "Japanese", "Tokyo", "Osaka", "Nikkei"],
    "KR": ["South Korea", "South Korean", "Seoul", "Samsung", "SK Hynix"],
    "DE": ["Germany", "German", "Berlin", "Munich", "Frankfurt", "Bundestag"],
    "FR": ["France", "French", "Paris", "Macron", "CNIL"],
    "IT": ["Italy", "Italian", "Rome", "Milan"],
    "ES": ["Spain", "Spanish", "Madrid", "Barcelona"],
    "NL": ["Netherlands", "Dutch", "Amsterdam", "The Hague"],
    "IE": ["Ireland", "Irish", "Dublin"],
    "CH": ["Switzerland", "Swiss", "Geneva", "Zurich"],
    "SE": ["Sweden", "Swedish", "Stockholm"],
    "RU": ["Russia", "Russian", "Russians", "Moscow", "Kremlin", "Putin"],
    "UA": ["Ukraine", "Ukrainian", "Kyiv", "Zelensky", "Zelenskyy"],
    "TR": ["Turkey", "Turkish", "Türkiye", "Ankara", "Istanbul", "Erdogan"],
    "IL": ["Israel", "Israeli", "Tel Aviv", "Jerusalem", "Netanyahu", "Knesset"],
    "PS": ["Palestine", "Palestinian", "Palestinians", "Gaza", "West Bank", "Ramallah"],
    "AE": ["United Arab Emirates", "UAE", "Emirati", "Dubai", "Abu Dhabi"],
    "SA": ["Saudi Arabia", "Saudi", "Riyadh"],
    "IR": ["Iran", "Iranian", "Tehran"],
    "QA": ["Qatar", "Qatari", "Doha"],
    "SG": ["Singapore", "Singaporean", "PDPC"],
    "ID": ["Indonesia", "Indonesian", "Jakarta"],
    "MY": ["Malaysia", "Malaysian", "Kuala Lumpur"],
    "VN": ["Vietnam", "Vietnamese", "Hanoi"],
    "TH": ["Thailand", "Thai", "Bangkok"],
    "PH": ["Philippines", "Filipino", "Manila"],
    "TW": ["Taiwan", "Taiwanese", "Taipei", "TSMC"],
    "HK": ["Hong Kong"],
    "PK": ["Pakistan", "Pakistani", "Islamabad", "Karachi", "Lahore"],
    "BD": ["Bangladesh", "Bangladeshi", "Dhaka"],
    "LK": ["Sri Lanka", "Sri Lankan", "Colombo"],
    "AU": ["Australia", "Australian", "Sydney", "Melbourne", "Canberra"],
    "NZ": ["New Zealand", "Wellington", "Auckland"],
    "CA": ["Canada", "Canadian", "Ottawa", "Toronto", "Vancouver"],
    "MX": ["Mexico", "Mexican", "Mexico City"],
    "BR": ["Brazil", "Brazilian", "Brasília", "Sao Paulo", "São Paulo", "Lula"],
    "AR": ["Argentina", "Argentine", "Buenos Aires", "Milei"],
    "ZA": ["South Africa", "South African", "Johannesburg", "Cape Town", "Pretoria"],
    "NG": ["Nigeria", "Nigerian", "Lagos", "Abuja"],
    "KE": ["Kenya", "Kenyan", "Nairobi"],
    "EG": ["Egypt", "Egyptian", "Cairo"],
}

# Longest alias first so "South Korea" is matched before "Korea"-like shorter words.
_PATTERNS = sorted(((alias, code) for code, names in ALIASES.items() for alias in names),
                   key=lambda p: len(p[0]), reverse=True)
_REGEX = re.compile("|".join(r"(?<![\w.])" + re.escape(a) + r"(?![\w])" for a, _ in _PATTERNS))
_LOOKUP = {a: c for a, c in _PATTERNS}


def find_countries(title: str, summary: str | None = None) -> Counter:
    """Country code -> number of mentions (title mentions count double)."""
    found: Counter = Counter()
    for text, weight in ((title or "", 2), (summary or "", 1)):
        for m in _REGEX.finditer(text):
            found[_LOOKUP[m.group(0)]] += weight
    return found
