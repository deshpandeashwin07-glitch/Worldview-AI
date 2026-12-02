"""Load and validate Worldview AI configuration.

Settings come from three places, in this order of priority:
  1. Environment variables / the .env file (secrets and overrides)
  2. config/*.yaml files (everything else, editable without code)
  3. Built-in defaults below
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_DIR = PROJECT_ROOT / "config"

VALID_SOURCE_TYPES = {"rss", "api", "page"}
VALID_LICENCES = {"open", "headlines_only", "non_commercial"}
VALID_USAGE_MODES = {"commercial", "non_commercial"}
VALID_AI_PROVIDERS = {"none", "ollama"}
VALID_PARSERS = {"feed", "cisa_kev"}   # must match worldview.collect.parsers.PARSERS


class ConfigError(ValueError):
    """Raised when a config file is missing or invalid."""


@dataclass
class Source:
    key: str
    name: str
    type: str
    url: str
    licence: str
    categories: list[str] = field(default_factory=list)
    country: str | None = None
    reliability: float = 0.7
    enabled: bool = True
    verified: bool = False
    min_seconds_between_requests: float = 0.0
    parser: str = "feed"
    max_items: int = 200        # cap per run (e.g. CISA KEV holds 1,000+ entries)
    timezone: str = "UTC"       # zone of dates the source publishes without one, e.g. "+05:30"
    rank_by_relevance: bool = False  # keep the most relevant items (not the first) when capping
    default_category: str | None = None  # used only when no keyword tags an article (specialist feeds)
    group_own_items: bool = True  # false: items from this source never form a topic with each other
    snippet_complete: bool = False  # feed snippets are whole sentences even without a final full stop
    newsletter_feed: bool = False   # snippets may open with a newsletter line ("Everything you need to know...")
    notes: str = ""

    def allowed_for(self, usage_mode: str) -> bool:
        """A non-commercial source may not be used when usage is commercial."""
        return not (usage_mode == "commercial" and self.licence == "non_commercial")


@dataclass
class Category:
    key: str
    name: str
    description: str
    keywords: list[str] = field(default_factory=list)
    subtopics: list[str] = field(default_factory=list)
    min_score: float = 2.0
    exclude: list[str] = field(default_factory=list)


@dataclass
class Config:
    settings: dict[str, Any]
    categories: list[Category]
    sources: list[Source]
    config_dir: Path

    # ---- convenience accessors ------------------------------------------
    @property
    def usage_mode(self) -> str:
        return self.settings["usage"]["mode"]

    @property
    def data_dir(self) -> Path:
        raw = os.getenv("WORLDVIEW_DATA_DIR") or self.settings["app"]["data_dir"]
        path = Path(raw)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def database_url(self) -> str:
        db = self.settings["database"]
        if db.get("url"):
            return db["url"]
        return f"sqlite:///{(self.data_dir / db['filename']).as_posix()}"

    @property
    def ai_provider(self) -> str:
        return os.getenv("WORLDVIEW_AI_PROVIDER") or self.settings["ai"]["provider"]

    def active_sources(self) -> list[Source]:
        """Enabled sources whose licence fits the usage mode."""
        return [s for s in self.sources if s.enabled and s.allowed_for(self.usage_mode)]

    def refused_sources(self) -> list[Source]:
        """Enabled sources that are blocked by their licence."""
        return [s for s in self.sources if s.enabled and not s.allowed_for(self.usage_mode)]


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"Config file not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path.name}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must contain a mapping at the top level")
    return data


def _validate_settings(s: dict[str, Any]) -> None:
    for section in ("app", "usage", "collection", "database", "ai", "resources", "logging"):
        if section not in s:
            raise ConfigError(f"settings.yaml is missing the '{section}' section")
    if s["usage"].get("mode") not in VALID_USAGE_MODES:
        raise ConfigError(f"usage.mode must be one of {sorted(VALID_USAGE_MODES)}")
    if s["ai"].get("provider") not in VALID_AI_PROVIDERS:
        raise ConfigError(f"ai.provider must be one of {sorted(VALID_AI_PROVIDERS)}")
    interval = s["collection"].get("interval_minutes")
    if not isinstance(interval, int) or interval < 5:
        raise ConfigError("collection.interval_minutes must be a whole number of at least 5")
    if s["collection"].get("respect_robots_txt") is not True:
        raise ConfigError("collection.respect_robots_txt must stay true")


def _parse_categories(data: dict[str, Any]) -> list[Category]:
    items = data.get("categories") or []
    cats: list[Category] = []
    seen: set[str] = set()
    for raw in items:
        try:
            cat = Category(
                key=raw["key"],
                name=raw["name"],
                description=raw.get("description", ""),
                keywords=[k if k.lstrip("+").startswith("=") else k.lower() for k in raw.get("keywords", [])],
                exclude=[e.lower() for e in raw.get("exclude", [])],
                subtopics=list(raw.get("subtopics", [])),
                min_score=float(raw.get("min_score", 2.0)),
            )
        except KeyError as exc:
            raise ConfigError(f"categories.yaml: a category is missing {exc}") from exc
        if cat.key in seen:
            raise ConfigError(f"categories.yaml: duplicate key '{cat.key}'")
        seen.add(cat.key)
        cats.append(cat)
    if not cats:
        raise ConfigError("categories.yaml defines no categories")
    return cats


def _parse_sources(data: dict[str, Any], category_keys: set[str]) -> list[Source]:
    items = data.get("sources") or []
    sources: list[Source] = []
    seen: set[str] = set()
    for raw in items:
        try:
            src = Source(
                key=raw["key"],
                name=raw["name"],
                type=raw["type"],
                url=raw["url"],
                licence=raw["licence"],
                categories=list(raw.get("categories") or []),
                country=raw.get("country"),
                reliability=float(raw.get("reliability", 0.7)),
                enabled=bool(raw.get("enabled", True)),
                verified=bool(raw.get("verified", False)),
                min_seconds_between_requests=float(raw.get("min_seconds_between_requests", 0)),
                parser=raw.get("parser") or "feed",
                max_items=int(raw.get("max_items", 200)),
                timezone=str(raw.get("timezone") or "UTC"),
                rank_by_relevance=bool(raw.get("rank_by_relevance", False)),
                default_category=raw.get("default_category"),
                group_own_items=bool(raw.get("group_own_items", True)),
                snippet_complete=bool(raw.get("snippet_complete", False)),
                newsletter_feed=bool(raw.get("newsletter_feed", False)),
                notes=raw.get("notes", ""),
            )
        except KeyError as exc:
            raise ConfigError(f"sources.yaml: a source is missing {exc}") from exc
        where = f"sources.yaml [{src.key}]"
        if src.key in seen:
            raise ConfigError(f"{where}: duplicate key")
        if src.type not in VALID_SOURCE_TYPES:
            raise ConfigError(f"{where}: type must be one of {sorted(VALID_SOURCE_TYPES)}")
        if src.licence not in VALID_LICENCES:
            raise ConfigError(f"{where}: licence must be one of {sorted(VALID_LICENCES)}")
        if not src.url.startswith(("http://", "https://")):
            raise ConfigError(f"{where}: url must start with http:// or https://")
        if src.parser not in VALID_PARSERS:
            raise ConfigError(f"{where}: parser must be one of {sorted(VALID_PARSERS)}")
        try:
            from worldview.collect.normalise import parse_tz
            parse_tz(src.timezone)
        except ValueError as exc:
            raise ConfigError(f"{where}: {exc}") from exc
        if src.max_items < 1:
            raise ConfigError(f"{where}: max_items must be at least 1")
        if not 0.0 <= src.reliability <= 1.0:
            raise ConfigError(f"{where}: reliability must be between 0 and 1")
        unknown = (set(src.categories) | ({src.default_category} if src.default_category else set())) - category_keys
        if unknown:
            raise ConfigError(f"{where}: unknown categories {sorted(unknown)}")
        seen.add(src.key)
        sources.append(src)
    return sources


def load_config(config_dir: Path | str | None = None) -> Config:
    """Load .env and all YAML config files, validating as we go."""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    cdir = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR

    settings = _read_yaml(cdir / "settings.yaml")
    _validate_settings(settings)
    categories = _parse_categories(_read_yaml(cdir / "categories.yaml"))
    sources = _parse_sources(_read_yaml(cdir / "sources.yaml"), {c.key for c in categories})
    return Config(settings=settings, categories=categories, sources=sources, config_dir=cdir)
