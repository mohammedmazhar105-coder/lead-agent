"""Polite, bounded, cached website fetching.

Rules: robots.txt honored (unless explicitly disabled), one identifying
User-Agent, configurable delay between requests, bounded page count per site,
same-host crawling only, and a disk cache so re-runs do not refetch.
"""

from __future__ import annotations

import hashlib
import inspect
import ipaddress
import json
import socket
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from requests import Request
from requests.adapters import HTTPAdapter
from requests.utils import select_proxy

from app.config.settings import Settings
from app.database.repository import utc_now
from app.logging_utils import get_logger
from app.research.text import extract_links, html_to_text

logger = get_logger(__name__)

# Redirect hops we are willing to follow manually so every destination can be
# re-validated before we connect to it.
_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

# A resolver maps a hostname to the IP address strings it currently resolves
# to. It is injectable so tests can exercise DNS-dependent paths offline.
Resolver = Callable[[str], Sequence[str]]


@dataclass(frozen=True)
class FetchedPage:
    url: str
    status: int
    text: str
    html: str
    fetched_at: str
    from_cache: bool = False


@dataclass(frozen=True)
class FetchOutcome:
    """Pages fetched plus (url, reason) pairs for every failed fetch."""

    pages: list[FetchedPage]
    failures: list[tuple[str, str]]


def _netloc_without_userinfo(netloc: str) -> str:
    """Drop any ``user:password@`` userinfo from a URL authority."""
    if "@" in netloc:
        return netloc.rsplit("@", 1)[1]
    return netloc


def redact_url_credentials(url: str) -> str:
    """Return ``url`` with userinfo removed. Never raises, preserves the rest.

    Used before persisting any URL so credentials embedded by a source are
    never stored or exported.
    """
    raw = (url or "").strip()
    if not raw or "://" not in raw:
        return raw
    parsed = urlparse(raw)
    if "@" not in parsed.netloc:
        return raw
    netloc = _netloc_without_userinfo(parsed.netloc)
    return parsed._replace(netloc=netloc).geturl()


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
    netloc = _netloc_without_userinfo(parsed.netloc).lower()
    if not netloc:
        raise ValueError(f"invalid url: {url!r}")
    return f"{parsed.scheme}://{netloc}{parsed.path or '/'}" + (
        f"?{parsed.query}" if parsed.query else ""
    )


def _origin(url: str) -> str:
    parsed = urlparse(url)
    netloc = _netloc_without_userinfo(parsed.netloc).lower()
    return f"{parsed.scheme}://{netloc}"


def _host(url: str) -> str:
    """Lowercased host with a leading ``www.`` stripped, for identity checks."""
    netloc = _netloc_without_userinfo(urlparse(url).netloc).lower()
    return netloc[4:] if netloc.startswith("www.") else netloc


def _parse_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse an IP literal, tolerating an IPv6 zone id (``fe80::1%eth0``)."""
    candidate = host.split("%", 1)[0] if "%" in host else host
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def is_public_ip(address: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for globally routable, non-special-purpose addresses.

    Rejects loopback, private (RFC 1918 / ULA), link-local, reserved,
    multicast, unspecified, and shared (100.64/10) space for both families.
    IPv4-mapped IPv6 addresses are judged by their embedded IPv4 address.
    """
    if isinstance(address, str):
        parsed = _parse_ip(address)
        if parsed is None:
            return False
    else:
        parsed = address
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    return (
        parsed.is_global
        and not parsed.is_private
        and not parsed.is_loopback
        and not parsed.is_link_local
        and not parsed.is_reserved
        and not parsed.is_multicast
        and not parsed.is_unspecified
    )


def _default_resolver(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for family, _type, _proto, _canon, sockaddr in infos:
        if family in (socket.AF_INET, socket.AF_INET6):
            address = str(sockaddr[0])
            if address not in addresses:
                addresses.append(address)
    return addresses


class BlockedTargetError(ValueError):
    """A destination is non-public, unresolvable, or otherwise unsafe."""


def _is_blocked_target(reason: str) -> bool:
    """True when ``reason`` reports an SSRF-guard refusal of a destination.

    The guard can refuse before connecting (target validation) or while
    connecting (proxy, IP pinning); the latter surfaces wrapped in a
    ``request error:`` prefix, so the marker is matched anywhere in the
    reason. Ordinary fetch failures (timeouts, HTTP errors, malformed
    redirects) never carry it.
    """
    return "blocked target" in reason


def _validated_addresses(host: str, resolver: Resolver) -> list[str]:
    """Validate ``host`` and return its resolved public IPs.

    Returns an empty list when ``host`` is itself a public IP literal (no DNS
    needed). Raises :class:`BlockedTargetError` for non-public destinations and
    when resolution fails. Every resolved address must be public: a host that
    returns any private address is rejected, so a rebinding answer cannot hide
    a private record next to a public one.
    """
    literal = _parse_ip(host)
    if literal is not None:
        if not is_public_ip(literal):
            raise BlockedTargetError(f"blocked target: non-public address {host}")
        return []
    try:
        addresses = [str(address) for address in resolver(host)]
    except BlockedTargetError:
        raise
    except Exception as exc:  # noqa: BLE001 - any resolver failure means "do not connect"
        detail = " ".join(str(exc).split()) or exc.__class__.__name__
        raise BlockedTargetError(
            f"blocked target: could not resolve host {host}: {detail}"
        ) from exc
    if not addresses:
        raise BlockedTargetError(f"blocked target: could not resolve host {host}")
    for address in addresses:
        parsed = _parse_ip(address)
        if parsed is None:
            raise BlockedTargetError(
                f"blocked target: host {host} resolved to an unusable address {address!r}"
            )
        if not is_public_ip(parsed):
            raise BlockedTargetError(
                f"blocked target: host {host} resolves to non-public address {address}"
            )
    return addresses


_PROXY_BYPASS_REASON = (
    "blocked target: a configured proxy would connect without destination IP pinning"
)


@lru_cache(maxsize=1)
def _https_connection_supports_pinned_sni() -> bool:
    """True when urllib3 lets a pooled TLS connection override SNI.

    urllib3 >= 2 accepts ``server_hostname``/``assert_hostname`` on
    ``HTTPSConnection``, so the socket can be pinned to a validated IP while
    SNI and certificate hostname checks stay on the real hostname. Older
    urllib3 releases would reject the keyword or send the pinned IP as SNI,
    so pinning is refused instead of degrading silently.
    """
    from urllib3.connection import HTTPSConnection

    try:
        parameters = inspect.signature(HTTPSConnection.__init__).parameters
    except (TypeError, ValueError):  # pragma: no cover - exotic interpreters
        return False
    return "server_hostname" in parameters


def _pool_key_attributes(
    adapter: HTTPAdapter, request: Any, verify: Any, cert: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build urllib3 pool key attributes across supported requests releases.

    requests >= 2.32.2 exposes ``build_connection_pool_key_attributes``; the
    supported 2.32.0/2.32.1 releases only ship the private
    ``_urllib3_request_context`` helper, whose signature also changed.
    """
    builder = getattr(adapter, "build_connection_pool_key_attributes", None)
    if callable(builder):
        return builder(request, verify, cert)
    # Private helper on requests 2.32.x; not declared by types-requests.
    from requests.adapters import _urllib3_request_context  # type: ignore[attr-defined]

    try:
        return _urllib3_request_context(request, verify, cert, adapter.poolmanager)
    except TypeError:  # requests 2.32.0/2.32.1 three-argument form
        return _urllib3_request_context(request, verify, cert)


def _ensure_host_header(request: Any, hostname: str, port: Any, scheme: str) -> None:
    """Keep the original hostname in ``Host`` once the socket is pinned.

    Without this, urllib3 would emit ``Host: <pinned-ip>`` and servers behind
    virtual hosting would answer for the wrong site.
    """
    headers = getattr(request, "headers", None)
    if headers is None or any(str(key).lower() == "host" for key in headers):
        return
    default_port = 443 if scheme == "https" else 80
    try:
        port_number = int(port) if port is not None else default_port
    except (TypeError, ValueError):
        port_number = default_port
    headers["Host"] = (
        hostname if port_number == default_port else f"{hostname}:{port_number}"
    )


class _SsrfGuardAdapter(HTTPAdapter):
    """HTTP adapter that validates and pins every connection's destination.

    Resolving here, rather than only before the request, closes the
    DNS-rebinding window: urllib3 connects to the exact IP that was validated,
    so a second lookup cannot swap in a private address. The original hostname
    is preserved for the ``Host`` header and for TLS SNI/verification.

    Proxy use fails closed: a proxy resolves the target itself, so a pinned
    connection cannot be guaranteed through one. The research client disables
    proxies at the session level; if a proxy is nevertheless configured for a
    request, we refuse instead of silently connecting unpinned.
    """

    def __init__(self, resolver: Resolver, **kwargs: Any) -> None:
        self._resolver = resolver
        super().__init__(**kwargs)

    def get_connection_with_tls_context(
        self,
        request: Any,
        verify: Any,
        proxies: Mapping[str, str] | None = None,
        cert: Any = None,
    ) -> Any:
        url = str(getattr(request, "url", "") or "")
        if select_proxy(url, dict(proxies) if proxies else None):
            raise BlockedTargetError(_PROXY_BYPASS_REASON)
        host = urlparse(url).hostname or ""
        if not host:
            raise BlockedTargetError("blocked target: missing host")
        addresses = _validated_addresses(host, self._resolver)
        host_params, pool_kwargs = _pool_key_attributes(self, request, verify, cert)
        scheme = str(host_params.get("scheme") or "")
        if addresses and scheme in ("http", "https"):
            hostname = str(host_params.get("host") or host)
            if scheme == "https" and not _https_connection_supports_pinned_sni():
                raise BlockedTargetError(
                    "blocked target: installed urllib3 cannot preserve TLS SNI and "
                    "certificate hostname checks while pinning a validated IP "
                    "(urllib3>=2 required)"
                )
            _ensure_host_header(request, hostname, host_params.get("port"), scheme)
            if scheme == "https":
                pool_kwargs = {
                    **pool_kwargs,
                    # Extra conn_kw urllib3 accepts to keep SNI/cert checks on
                    # the original hostname while connecting to the pinned IP.
                    "server_hostname": hostname,
                    "assert_hostname": hostname,
                }
            host_params = {**host_params, "host": addresses[0]}
        return self.poolmanager.connection_from_host(
            **host_params, pool_kwargs=pool_kwargs
        )

    def _get_connection(
        self,
        request: Any,
        verify: Any,
        proxies: Mapping[str, str] | None = None,
        cert: Any = None,
    ) -> Any:
        """requests 2.32.0/2.32.1 call this private helper from ``send``.

        Overriding it keeps those supported releases on the guarded path
        instead of letting them connect through an unpinned pool.
        """
        return self.get_connection_with_tls_context(
            request, verify, proxies=proxies, cert=cert
        )

    def get_connection(
        self, url: str | bytes, proxies: Mapping[str, str] | None = None
    ) -> Any:
        """Legacy extension point; routed through the same guarded logic."""
        target = url.decode("ascii") if isinstance(url, bytes) else url
        if select_proxy(target, dict(proxies) if proxies else None):
            raise BlockedTargetError(_PROXY_BYPASS_REASON)
        return self.get_connection_with_tls_context(
            Request("GET", target).prepare(), verify=True, proxies=proxies
        )


class WebsiteFetcher:
    """Fetches a website breadth-first within strict politeness bounds."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        session: Any = None,
        cache_dir: str | Path | None = None,
        resolver: Resolver | None = None,
    ) -> None:
        self.settings = settings or Settings.from_env(env={})
        self._session = session
        self._resolver: Resolver = resolver or _default_resolver
        self.cache_dir = Path(cache_dir or self.settings.cache_dir)
        self._robot_parsers: dict[str, tuple[RobotFileParser | None, str]] = {}

    @property
    def session(self) -> Any:
        if self._session is None:
            import requests

            session = requests.Session()
            # Proxies resolve and connect to the target themselves, which
            # would break destination IP pinning. This client never uses one:
            # ignore proxy/CA-bundle/netrc environment settings, start with no
            # configured proxies, and let _SsrfGuardAdapter fail closed if a
            # proxy is configured anyway (per request or on the session).
            session.trust_env = False
            session.proxies = {}
            adapter = _SsrfGuardAdapter(self._resolver)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            self._session = session
        return self._session

    def _target_reason(self, url: str) -> str:
        """Return a human-readable reason if ``url`` is unsafe, else ``""``.

        Every non-empty reason is an SSRF-guard refusal and carries the
        ``blocked target`` marker (see :func:`_is_blocked_target`).
        """
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return f"blocked target: unsupported url scheme: {parsed.scheme!r}"
        host = parsed.hostname
        if not host:
            return f"blocked target: invalid url: {url!r}"
        try:
            _validated_addresses(host, self._resolver)
        except BlockedTargetError as exc:
            return str(exc)
        return ""

    def fetch_site(self, start_url: str) -> list[FetchedPage]:
        return self.fetch_site_outcome(start_url).pages

    def fetch_site_outcome(self, start_url: str) -> FetchOutcome:
        start = normalize_url(start_url)
        blocked = self._target_reason(start)
        if blocked:
            logger.warning("research.blocked_target url=%s reason=%s", start, blocked)
            return FetchOutcome(pages=[], failures=[(start, blocked)])
        origin = _origin(start)
        robots: RobotFileParser | None = None
        if self.settings.respect_robots:
            robots, robots_blocked = self._robot_parser(origin)
            if robots_blocked:
                # The guard refused robots.txt or a redirect it pointed to, so
                # this site's rules are unknown. Fail closed: crawl nothing
                # instead of behaving as if robots.txt allowed everything.
                return FetchOutcome(
                    pages=[], failures=[(f"{origin}/robots.txt", robots_blocked)]
                )
        user_agent = self.settings.user_agent
        allowed_hosts = {_host(start)}

        pages: list[FetchedPage] = []
        failures: list[tuple[str, str]] = []
        visited: set[str] = set()
        queue: deque[str] = deque([start])

        while queue and len(pages) < self.settings.max_pages_per_site:
            url = queue.popleft()
            if url in visited:
                continue
            visited.add(url)

            if robots is not None and not robots.can_fetch(user_agent, url):
                logger.info("research.robots_blocked url=%s", url)
                failures.append((url, "robots blocked"))
                continue

            page, reason = self._load_page(url)
            if page is None:
                failures.append((url, reason))
                continue
            pages.append(page)
            if not page.from_cache and self.settings.request_delay_seconds > 0:
                time.sleep(self.settings.request_delay_seconds)

            allowed_hosts.add(_host(page.url))
            for link in extract_links(page.url, page.html):
                if _host(link) in allowed_hosts and link not in visited:
                    queue.append(link)

        logger.info("research.fetch_complete url=%s pages=%s", start, len(pages))
        return FetchOutcome(pages=pages, failures=failures)

    # --- robots.txt -----------------------------------------------------

    def _robot_parser(self, origin: str) -> tuple[RobotFileParser | None, str]:
        """Return ``(parser, blocked_reason)`` for ``origin``.

        ``blocked_reason`` is non-empty only when robots.txt could not be
        fetched because the SSRF guard refused the request or one of its
        redirect destinations; the caller must then fail closed instead of
        crawling without rules. Ordinary failures (network errors, non-200
        responses) keep returning ``(None, "")`` and leave crawling behaviour
        unchanged.
        """
        if origin in self._robot_parsers:
            return self._robot_parsers[origin]
        parser: RobotFileParser | None = None
        blocked_reason = ""
        # The same validated, redirect-aware GET as page fetches: a robots.txt
        # that redirects to a blocked destination can never be followed.
        response, _final_url, reason = self._get_validated(f"{origin}/robots.txt")
        if response is None:
            if _is_blocked_target(reason):
                blocked_reason = reason
                logger.warning(
                    "research.robots_blocked_target origin=%s reason=%s",
                    origin,
                    reason,
                )
            else:
                logger.warning(
                    "research.robots_unavailable origin=%s reason=%s", origin, reason
                )
        elif getattr(response, "status_code", 0) == 200:
            parser = RobotFileParser()
            parser.parse(str(response.text).splitlines())
        else:
            logger.info(
                "research.robots_unavailable origin=%s status=%s",
                origin,
                response.status_code,
            )
        self._robot_parsers[origin] = (parser, blocked_reason)
        return parser, blocked_reason

    # --- page loading + cache -------------------------------------------

    def _get_validated(self, url: str) -> tuple[Any, str, str]:
        """GET ``url``, re-validating every redirect hop before connecting.

        Returns ``(response, final_url, reason)``; ``response`` is ``None``
        when the fetch failed and ``reason`` explains why. Redirects are
        followed manually with ``allow_redirects=False`` so no hop - including
        one found via robots.txt - can reach a destination we have not
        validated.
        """
        current = url
        visited: set[str] = set()
        for _ in range(_MAX_REDIRECTS + 1):
            if current in visited:
                logger.warning("research.redirect_loop url=%s", current)
                return None, current, "redirect loop"
            visited.add(current)
            reason = self._target_reason(current)
            if reason:
                logger.warning("research.blocked_target url=%s reason=%s", current, reason)
                return None, current, reason
            try:
                response = self.session.get(
                    current,
                    headers={"User-Agent": self.settings.user_agent},
                    timeout=self.settings.http_timeout,
                    allow_redirects=False,
                )
            except Exception as exc:  # noqa: BLE001 - one bad page must not abort a site
                detail = " ".join(str(exc).split())
                logger.warning("research.fetch_failed url=%s error=%s", current, detail)
                return None, current, f"request error: {detail}"
            if getattr(response, "status_code", 0) not in _REDIRECT_STATUSES:
                return response, current, ""
            try:
                location = str(response.headers.get("Location") or "").strip()
            except Exception:  # noqa: BLE001 - one bad page must not abort a site
                return None, current, "redirect without location"
            if not location:
                return None, current, "redirect without location"
            current = urljoin(current, location)
        return None, current, "too many redirects"

    @staticmethod
    def _declared_length(response: Any) -> int | None:
        """Parse a trustworthy ``Content-Length`` header, else ``None``."""
        try:
            raw = response.headers.get("Content-Length")
        except (AttributeError, TypeError):
            return None
        if raw is None:
            return None
        try:
            length = int(str(raw).strip())
        except (TypeError, ValueError):
            return None
        return length if length >= 0 else None

    def _load_page(self, url: str) -> tuple[FetchedPage | None, str]:
        cached = self._read_cache(url)
        if cached is not None:
            return replace(cached, from_cache=True), ""

        response, final_url, reason = self._get_validated(url)
        if response is None:
            return None, reason

        if response.status_code != 200:
            logger.info("research.http_error url=%s status=%s", url, response.status_code)
            return None, f"HTTP {response.status_code}"
        content_type = str(response.headers.get("Content-Type", "")).lower()
        if content_type and "html" not in content_type:
            logger.info("research.skipped_non_html url=%s type=%s", url, content_type)
            return None, f"non-html content: {content_type}"
        limit = self.settings.max_response_bytes
        if limit > 0:
            declared = self._declared_length(response)
            if declared is not None and declared > limit:
                logger.warning(
                    "research.response_too_large url=%s bytes=%s", url, declared
                )
                return None, f"response too large: {declared} bytes"
        html = str(response.text)
        if limit > 0 and len(html) > limit:
            logger.warning(
                "research.response_too_large url=%s chars=%s", url, len(html)
            )
            return None, f"response too large: {len(html)} chars"
        # Provenance is the final URL after redirects, itself validated above.
        provenance_url = str(getattr(response, "url", "") or final_url)
        reason = self._target_reason(provenance_url)
        if reason:
            logger.warning("research.blocked_target url=%s reason=%s", provenance_url, reason)
            return None, reason
        page = FetchedPage(
            url=provenance_url,
            status=response.status_code,
            text=html_to_text(html),
            html=html,
            fetched_at=utc_now(),
        )
        # Cache under the requested URL so re-runs hit without re-fetching.
        self._write_cache(url, page)
        return page, ""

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

    def _write_cache(self, request_url: str, page: FetchedPage) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache_path(request_url).write_text(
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
            logger.warning("research.cache_write_failed url=%s error=%s", request_url, exc)


__all__ = [
    "BlockedTargetError",
    "FetchOutcome",
    "FetchedPage",
    "WebsiteFetcher",
    "is_public_ip",
    "normalize_url",
    "redact_url_credentials",
]
