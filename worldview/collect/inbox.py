"""Collection while the laptop is off: GitHub runs the collector, the laptop imports the result.

GitHub side (`python -m worldview remote-export --inbox inbox.jsonl.gz`):
  collects into a throwaway database, then merges the new items into the inbox
  file, keeping only the last `keep_hours`. The workflow force-pushes that one
  file to the `collected` branch, so the branch never grows.

Laptop side (`python -m worldview import-remote`, also part of run-cycle when
collection.remote_inbox.enabled): reads the file from the `collected` branch
with git and stores any article not already in the database, through the same
code path as normal collection (same duplicate checks and redaction).

Same rules as on the laptop: robots.txt respected, headlines-only sources keep
no summary, links with personal identifiers are flagged.
"""

from __future__ import annotations

import gzip
import json
import logging
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from worldview.collect.normalise import canonical_url, sha256
from worldview.collect.parsers import RawItem
from worldview.config import PROJECT_ROOT, Config
from worldview.db import models
from worldview.db.session import session_scope

log = logging.getLogger(__name__)

INBOX_FILE = "inbox.jsonl.gz"
DEFAULT_KEEP_HOURS = 96          # covers Saturday evening to Monday morning with room to spare


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _dt(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


def read_inbox(raw: bytes | None) -> list[dict]:
    if not raw:
        return []
    return [json.loads(line) for line in gzip.decompress(raw).decode("utf-8").splitlines() if line.strip()]


def write_inbox(items: list[dict]) -> bytes:
    body = "\n".join(json.dumps(i, ensure_ascii=False, sort_keys=True) for i in items) + "\n"
    return gzip.compress(body.encode("utf-8"), mtime=0)


def export_items(factory: sessionmaker[Session]) -> list[dict]:
    """Everything in the (throwaway) collection database, as plain records."""
    with factory() as s:
        keys = {r.id: r.key for r in s.scalars(select(models.Source))}
        return [{"source": keys[a.source_id], "url": a.url, "title": a.title, "summary": a.summary,
                 "published_at": _iso(a.published_at), "estimated": bool(a.published_at_estimated),
                 "author": a.author, "language": a.language, "collected_at": _iso(a.collected_at)}
                for a in s.scalars(select(models.Article))]


def merge_inbox(old: list[dict], new: list[dict], now: datetime,
                keep_hours: int = DEFAULT_KEEP_HOURS) -> list[dict]:
    """Union by (source, canonical link); the first time an item was seen wins; old items dropped."""
    cutoff = now - timedelta(hours=keep_hours)
    out: dict[tuple[str, str], dict] = {}
    for item in old + new:
        key = (item["source"], sha256(canonical_url(item["url"])))
        if key in out:
            continue
        seen = _dt(item.get("collected_at")) or now
        if seen >= cutoff:
            out[key] = item
    return sorted(out.values(), key=lambda i: (i.get("collected_at") or "", i["source"], i["url"]))


@dataclass
class ImportSummary:
    in_file: int = 0
    new: int = 0
    skipped_sources: int = 0
    error: str | None = None


def import_items(cfg: Config, factory: sessionmaker[Session], items: list[dict],
                 now: datetime | None = None) -> ImportSummary:
    """Store inbox items that are not already in the database."""
    from worldview.collect.runner import _store_items
    now = now or datetime.now(timezone.utc)
    summary = ImportSummary(in_file=len(items))
    active = {s.key: s for s in cfg.active_sources()}
    by_source: dict[str, list[dict]] = {}
    for it in items:
        by_source.setdefault(it["source"], []).append(it)
    with session_scope(factory) as s:
        rows = {r.key: r for r in s.scalars(select(models.Source))}
        for key, group in by_source.items():
            src, row = active.get(key), rows.get(key)
            if src is None or row is None:          # source switched off or removed since
                summary.skipped_sources += 1
                continue
            raw = []
            for it in group:
                r = RawItem(url=it["url"], title=it["title"], summary=it.get("summary"),
                            published_at=_dt(it.get("published_at")), author=it.get("author"),
                            language=it.get("language"))
                r.estimated = bool(it.get("estimated"))     # date was the collector's, not the source's
                raw.append(r)
            new, _dup = _store_items(s, row, src, raw, now)
            summary.new += new
    log.info("Remote inbox: %d items in file, %d new articles stored", summary.in_file, summary.new)
    return summary


def fetch_remote_inbox(branch: str = "collected", repo: Path = PROJECT_ROOT, timeout: int = 90) -> bytes:
    """Read the inbox file from the remote branch with git (uses the laptop's existing GitHub sign-in)."""
    subprocess.run(["git", "fetch", "--quiet", "origin", branch], cwd=repo, check=True, timeout=timeout,
                   capture_output=True)
    return subprocess.run(["git", "show", f"FETCH_HEAD:{INBOX_FILE}"], cwd=repo, check=True, timeout=timeout,
                          capture_output=True).stdout


def remote_settings(cfg: Config) -> tuple[bool, str]:
    raw = (cfg.settings.get("collection") or {}).get("remote_inbox") or {}
    return bool(raw.get("enabled", False)), str(raw.get("branch", "collected"))


def import_remote(cfg: Config, factory: sessionmaker[Session]) -> ImportSummary:
    """Fetch and import. Never raises: a failure is logged and returned, so the hourly cycle continues."""
    _enabled, branch = remote_settings(cfg)
    try:
        raw = fetch_remote_inbox(branch)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError) as exc:
        err = getattr(exc, "stderr", b"") or b""
        msg = f"could not read the '{branch}' branch: {err.decode('utf-8', 'replace').strip()[:200] or exc}"
        log.warning("Remote inbox skipped: %s", msg)
        return ImportSummary(error=msg)
    try:
        return import_items(cfg, factory, read_inbox(raw))
    except Exception as exc:  # a damaged file must not stop the laptop's own collection
        log.exception("Remote inbox import failed")
        return ImportSummary(error=f"{exc.__class__.__name__}: {exc}")
