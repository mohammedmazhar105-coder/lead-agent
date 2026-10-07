"""HTML → plain text and link extraction (stdlib only, no dependencies)."""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin, urlparse

# Files browsers fetch as assets; never crawled as research pages.
ASSET_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico",
    ".pdf", ".zip", ".gz",
    ".css", ".js", ".mjs",
    ".mp3", ".mp4", ".webm",
    ".woff", ".woff2", ".ttf", ".eot",
    ".xml", ".rss", ".json",
)

_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})


class _HtmlScanner(HTMLParser):
    """Collects visible text and same-document anchor hrefs in one pass."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.chunks: list[str] = []
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "a" and not self._skip_depth:
            for name, value in attrs:
                if name == "href" and value:
                    self.hrefs.append(value.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip_depth and data.strip():
            self.chunks.append(data)


def _scan(html: str) -> _HtmlScanner:
    scanner = _HtmlScanner()
    try:
        scanner.feed(html or "")
        scanner.close()
    except Exception:  # noqa: BLE001 - malformed HTML must not abort research
        pass
    return scanner


def html_to_text(html: str) -> str:
    """Visible page text: tags and scripts removed, entities decoded."""
    scanner = _scan(html or "")
    return " ".join(" ".join(scanner.chunks).split())


def _same_host(host_a: str, host_b: str) -> bool:
    """Compare netlocs ignoring a leading ``www.`` (www and bare are one site)."""
    stripped_a = host_a[4:] if host_a.startswith("www.") else host_a
    stripped_b = host_b[4:] if host_b.startswith("www.") else host_b
    return stripped_a == stripped_b


def extract_links(base_url: str, html: str) -> list[str]:
    """Absolute, same-host, non-asset http(s) links found in ``html``."""
    scanner = _scan(html or "")
    base = urlparse(base_url)
    results: list[str] = []
    seen: set[str] = set()
    for href in scanner.hrefs:
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        absolute, _ = urldefrag(urljoin(base_url, href))
        parsed = urlparse(absolute)
        if parsed.scheme not in ("http", "https"):
            continue
        if not _same_host(parsed.netloc.lower(), base.netloc.lower()):
            continue
        path = parsed.path.lower()
        if path.endswith(ASSET_EXTENSIONS):
            continue
        if absolute not in seen:
            seen.add(absolute)
            results.append(absolute)
    return results


__all__ = ["extract_links", "html_to_text"]
