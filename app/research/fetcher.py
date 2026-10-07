"""Polite, bounded, cached website fetching.

Rules: robots.txt honored (unless explicitly disabled), one identifying
User-Agent, configurable delay between requests, bounded page count per site,
same-host crawling only, and a disk cache so re-runs do not refetch.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

from app.config.settings import Settings
from app.database.repository import utc_now
from app.logging_utils import get_logger
from app.research.text import extract_links, html_to_text

logger = get_logger(__name__)


@dataclass(frozen=True)
class FetchedPage:
    url: str
    status: int
    text: str
    html: str
    fetched_at: str
    from_cache: bool = False


def normalize_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        raise ValueError("url is required")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"unsupported url scheme: {parsed.scheme!r}")
    if not parsed.netloc:
        raise ValueError(f"invalid url: {url!r}")
    return f"{parsed.scheme}://{parsed.netloc.lower()}{parsed.path or '/'}" + (
        f"?{parsed.query}" if parsed.query else ""
    )


def _origin(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


class WebsiteFetcher:
    """Fetches a website breadth-first within strict politeness bounds."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session: Any = None,
        cache_dir: str | Path | None = None,
    ) -> None:
        self.settings = settings or Settings.from_env(env={})
        self._session = session
        self.cache_dir = Path(cache_dir or self.settings.cache_dir)
        self._robot_parsers: dict[str, RobotFileParser | None] = {}

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def fetch_site(self, start_url: str) -> list[FetchedPage]:
        start = normalize_url(start_url)
        origin = _origin(start)
        robots = self._robot_parser(origin) if self.settings.respect_robots else None
        user_agent = self.settings.user_agent

        pages: list[FetchedPage] = []
        visited: set[str] = set()
        queue: deque[str] = deque([start])

        while queue and len(pages) < self.settings.max_pages_per_site:
            url = queue.popleft()
            if url in visited:
                continue
            visited.add(url)

            if robots is not None and not robots.can_fetch(user_agent, url):
                logger.info("research.robots_blocked url=%s", url)
                continue

            page = self._load_page(url)
            if page is None:
                continue
            pages.append(page)
            if not page.from_cache and self.settings.request_delay_seconds > 0:
                time.sleep(self.settings.request_delay_seconds)

            for link in extract_links(url, page.html):
                if _origin(link) == origin and link not in visited:
                    queue.append(link)

        logger.info("research.fetch_complete url=%s pages=%s", start, len(pages))
        return pages

    # --- robots.txt -----------------------------------------------------

    def _robot_parser(self, origin: str) -> RobotFileParser | None:
        if origin in self._robot_parsers:
            return self._robot_parsers[origin]
        parser: RobotFileParser | None = None
        try:
            response = self.session.get(
                f"{origin}/robots.txt",
                headers={"User-Agent": self.settings.user_agent},
                timeout=self.settings.http_timeout,
            )
            if response.status_code == 200:
                parser = RobotFileParser()
                parser.parse(str(response.text).splitlines())
        except Exception as exc:  # noqa: BLE001 - unavailable robots.txt means no rules
            logger.warning("research.robots_unavailable origin=%s error=%s", origin, exc)
        self._robot_parsers[origin] = parser
        return parser

    # --- page loading + cache -------------------------------------------

    def _load_page(self, url: str) -> FetchedPage | None:
        cached = self._read_cache(url)
        if cached is not None:
            return replace(cached, from_cache=True)
        try:
            response = self.session.get(
                url,
                headers={"User-Agent": self.settings.user_agent},
                timeout=self.settings.http_timeout,
            )
        except Exception as exc:  # noqa: BLE001 - one bad page must not abort a site
            logger.warning("research.fetch_failed url=%s error=%s", url, exc)
            return None
        if response.status_code != 200:
            logger.info("research.http_error url=%s status=%s", url, response.status_code)
            return None
        content_type = str(response.headers.get("Content-Type", "")).lower()
        if content_type and "html" not in content_type:
            logger.info("research.skipped_non_html url=%s type=%s", url, content_type)
            return None
        html = str(response.text)
        page = FetchedPage(
            url=url,
            status=response.status_code,
            text=html_to_text(html),
            html=html,
            fetched_at=utc_now(),
        )
        self._write_cache(page)
        return page

    def _cache_path(self, url: str) -> Path:
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:40]
        return self.cache_dir / f"{digest}.json"

    def _read_cache(self, url: str) -> FetchedPage | None:
        path = self._cache_path(url)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            fetched_at = datetime.fromisoformat(payload["fetched_at"])
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return None
        age = (datetime.now(UTC) - fetched_at).total_seconds()
        if age > self.settings.cache_ttl_seconds:
            return None
        return FetchedPage(
            url=payload["url"],
            status=int(payload["status"]),
            text=payload["text"],
            html=payload["html"],
            fetched_at=payload["fetched_at"],
            from_cache=True,
        )

    def _write_cache(self, page: FetchedPage) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache_path(page.url).write_text(
                json.dumps(
                    {
                        "url": page.url,
                        "status": page.status,
                        "text": page.text,
                        "html": page.html,
                        "fetched_at": page.fetched_at,
                    }
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("research.cache_write_failed url=%s error=%s", page.url, exc)


__all__ = ["FetchedPage", "WebsiteFetcher", "normalize_url"]
