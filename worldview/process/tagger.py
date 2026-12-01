"""Rule-based category tagging (no AI model).

Each category's keywords (config/categories.yaml) are matched as whole words.
Title matches count double. A category is assigned when its score reaches the
category's min_score. The source's own declared categories add a small bonus,
so a security blog needs less evidence to be tagged Cybersecurity.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from worldview.config import Category

TITLE_WEIGHT = 2.0
SUMMARY_WEIGHT = 1.0
SOURCE_HINT_BONUS = 1.0
MAX_HITS_PER_KEYWORD = 2   # one word repeated many times should not dominate


def _compile(keyword: str) -> re.Pattern:
    exact = keyword.startswith("=")
    word = keyword[1:] if exact else keyword
    prefix = word.endswith("*")
    word = word.rstrip("*")
    body = re.escape(word).replace(r"\ ", r"\s+")
    # \b only works next to word characters; keywords like "s&p 500" or "$" need lookarounds.
    left = r"(?<![\w])"
    right = r"" if prefix else r"(?![\w])"
    flags = 0 if exact else re.IGNORECASE
    return re.compile(left + body + (r"[\w-]*" if prefix else "") + right, flags)


@dataclass
class CategoryScore:
    key: str
    score: float
    matched: list[str]


class CategoryTagger:
    def __init__(self, categories: list[Category]):
        self.categories = categories
        self.patterns = {c.key: [(k, _compile(k)) for k in c.keywords] for c in categories}
        self.min_scores = {c.key: c.min_score for c in categories}

    def score(self, title: str, summary: str | None = None,
              source_categories: list[str] | None = None) -> list[CategoryScore]:
        """All categories with any evidence, best first."""
        hints = set(source_categories or [])
        results = []
        for cat in self.categories:
            total, matched = 0.0, []
            for kw, pat in self.patterns[cat.key]:
                t_hits = min(len(pat.findall(title or "")), MAX_HITS_PER_KEYWORD)
                s_hits = min(len(pat.findall(summary or "")), MAX_HITS_PER_KEYWORD)
                if t_hits or s_hits:
                    total += t_hits * TITLE_WEIGHT + s_hits * SUMMARY_WEIGHT
                    matched.append(kw.lstrip("="))
            if total and cat.key in hints:
                total += SOURCE_HINT_BONUS
            if total:
                results.append(CategoryScore(cat.key, total, matched))
        results.sort(key=lambda r: (r.score, r.key in hints), reverse=True)
        return results

    def tag(self, title: str, summary: str | None = None,
            source_categories: list[str] | None = None) -> list[CategoryScore]:
        """Categories whose score reaches their threshold, best first."""
        return [r for r in self.score(title, summary, source_categories)
                if r.score >= self.min_scores[r.key]]

    def relevance(self, title: str, summary: str | None = None,
                  only: list[str] | None = None) -> float:
        """One number for ranking items (e.g. arXiv papers) by how relevant they are."""
        scores = self.score(title, summary)
        return sum(r.score for r in scores if not only or r.key in only)
