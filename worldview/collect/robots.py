"""robots.txt rules, following the official standard (RFC 9309).

Python's built-in robotparser applies the *first* matching rule, does not
understand * and $ wildcards, and so can block feeds that a site explicitly
allows (for example "Disallow: /" followed by "Allow: /feed"). This module
uses the standard's rules instead:
  - the most specific user-agent group wins (our product token, else "*")
  - the longest matching path rule wins; on a tie, Allow wins
  - "*" matches any characters, "$" anchors the end of the URL
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit


@dataclass
class Rule:
    allow: bool
    path: str
    regex: re.Pattern = field(repr=False, default=None)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        pattern = re.escape(_normalise_path(self.path)).replace(r"\*", ".*")
        if pattern.endswith(r"\$"):
            pattern = pattern[:-2] + "$"
        self.regex = re.compile(pattern)

    def matches(self, path: str) -> bool:
        return bool(self.regex.match(path))


@dataclass
class Decision:
    allowed: bool
    rule: str | None        # e.g. "Disallow: /api" ; None when no rule matched
    group: str | None       # user-agent group used


def _normalise_path(path: str) -> str:
    # Compare paths in one canonical percent-encoding so "%7E" and "~" match.
    return quote(unquote(path), safe="/*$?=&;:@!,+%~-._")


class RobotsRules:
    def __init__(self, groups: dict[str, list[Rule]], crawl_delays: dict[str, float]):
        self.groups = groups
        self.crawl_delays = crawl_delays

    @classmethod
    def parse(cls, text: str) -> "RobotsRules":
        groups: dict[str, list[Rule]] = {}
        delays: dict[str, float] = {}
        agents: list[str] = []
        in_rules = False
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (p.strip() for p in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if in_rules:            # a new group starts after rules
                    agents, in_rules = [], False
                agents.append(value.lower())
                for a in agents:
                    groups.setdefault(a, [])
            elif key in ("allow", "disallow"):
                in_rules = True
                if not agents or not value:   # empty Disallow means allow everything
                    continue
                for a in agents:
                    groups[a].append(Rule(key == "allow", value))
            elif key == "crawl-delay":
                in_rules = True
                try:
                    for a in agents:
                        delays[a] = float(value)
                except ValueError:
                    pass
        return cls(groups, delays)

    def _group_for(self, product_token: str) -> str | None:
        token = product_token.lower()
        if token in self.groups:
            return token
        return "*" if "*" in self.groups else None

    def decide(self, product_token: str, url: str) -> Decision:
        parts = urlsplit(url)
        path = _normalise_path(parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        group = self._group_for(product_token)
        if group is None:
            return Decision(True, None, None)
        best: Rule | None = None
        for rule in self.groups[group]:
            if rule.matches(path):
                if (best is None or len(rule.path) > len(best.path)
                        or (len(rule.path) == len(best.path) and rule.allow and not best.allow)):
                    best = rule
        if best is None:
            return Decision(True, None, group)
        return Decision(best.allow, f"{'Allow' if best.allow else 'Disallow'}: {best.path}", group)

    def crawl_delay(self, product_token: str) -> float:
        group = self._group_for(product_token)
        return self.crawl_delays.get(group, 0.0) if group else 0.0


def product_token(user_agent: str) -> str:
    """'WorldviewAI/0.1 (...)' -> 'worldviewai'."""
    return user_agent.split("/", 1)[0].split()[0].lower()
