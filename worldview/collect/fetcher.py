"""Polite HTTP fetching.

- Checks robots.txt before every request (cached per site per run).
- Identifies itself with a clear User-Agent.
- Uses conditional requests (ETag / Last-Modified) so unchanged feeds cost nothing.
- Retries network errors, 429 and 5xx with backoff; never retries 4xx refusals.
- Never sends cookies or logins, so paywalls and sign-in pages are never bypassed.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

log = logging.getLogger(__name__)

MAX_BODY_BYTES = 15 * 1024 * 1024   # a feed larger than this is almost certainly wrong
RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(RuntimeError):
    pass


class RobotsDisallowed(FetchError):
    pass


@dataclass
class FetchResult:
    status: int
    body: bytes
    final_url: str
    etag: str | None = None
    last_modified: str | None = None

    @property
    def not_modified(self) -> bool:
        return self.status == 304


class RobotsCache:
    """robots.txt rules per site, fetched once per collection run.

    Rules follow common crawler practice:
      - robots.txt missing (404/410)  -> everything allowed
      - 401 / 403                     -> nothing allowed
      - server error or unreachable   -> nothing allowed (try again next run)
    """

    def __init__(self, client: httpx.Client, user_agent: str):
        self.client = client
        self.user_agent = user_agent
        self._cache: dict[str, RobotFileParser | bool] = {}
        self._lock = threading.Lock()

    def _load(self, base: str) -> RobotFileParser | bool:
        try:
            resp = self.client.get(f"{base}/robots.txt", timeout=15)
        except httpx.HTTPError as exc:
            log.warning("robots.txt unreachable for %s (%s); skipping site this run", base, exc)
            return False
        if resp.status_code in (401, 403):
            return False
        if resp.status_code >= 500:
            return False
        if resp.status_code >= 400:
            return True
        rp = RobotFileParser()
        rp.parse(resp.text.splitlines())
        return rp

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            if base not in self._cache:
                self._cache[base] = self._load(base)
            rules = self._cache[base]
        if isinstance(rules, bool):
            return rules
        return rules.can_fetch(self.user_agent, url)

    def crawl_delay(self, url: str) -> float:
        parts = urlsplit(url)
        rules = self._cache.get(f"{parts.scheme}://{parts.netloc}")
        if isinstance(rules, RobotFileParser):
            delay = rules.crawl_delay(self.user_agent)
            return float(delay) if delay else 0.0
        return 0.0


class Fetcher:
    def __init__(self, user_agent: str, timeout: float = 20, retries: int = 2,
                 backoff_seconds: float = 2.0, transport: httpx.BaseTransport | None = None):
        self.client = httpx.Client(
            headers={"User-Agent": user_agent,
                     "Accept": "application/rss+xml, application/atom+xml, application/xml, "
                               "application/json, text/xml;q=0.9, */*;q=0.5"},
            timeout=timeout, follow_redirects=True, transport=transport,
        )
        self.robots = RobotsCache(self.client, user_agent)
        self.retries = retries
        self.backoff = backoff_seconds

    def close(self) -> None:
        self.client.close()

    def fetch(self, url: str, etag: str | None = None, last_modified: str | None = None) -> FetchResult:
        if not self.robots.allowed(url):
            raise RobotsDisallowed(f"robots.txt does not allow fetching {url}")
        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        last_error = "unknown error"
        for attempt in range(self.retries + 1):
            if attempt:
                time.sleep(self.backoff * (2 ** (attempt - 1)))
            try:
                with self.client.stream("GET", url, headers=headers) as resp:
                    if resp.status_code in RETRY_STATUS:
                        last_error = f"HTTP {resp.status_code}"
                        retry_after = resp.headers.get("Retry-After", "")
                        if retry_after.isdigit() and int(retry_after) <= 60:
                            time.sleep(int(retry_after))
                        continue
                    if resp.status_code == 304:
                        return FetchResult(304, b"", str(resp.url), etag, last_modified)
                    if resp.status_code >= 400:
                        raise FetchError(f"HTTP {resp.status_code} from {url}")
                    chunks, size = [], 0
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > MAX_BODY_BYTES:
                            raise FetchError(f"response larger than {MAX_BODY_BYTES // 1_048_576} MB")
                        chunks.append(chunk)
                    return FetchResult(resp.status_code, b"".join(chunks), str(resp.url),
                                       resp.headers.get("ETag"), resp.headers.get("Last-Modified"))
            except httpx.HTTPError as exc:
                last_error = f"{exc.__class__.__name__}: {exc}"
        raise FetchError(f"failed after {self.retries + 1} attempts: {last_error}")
