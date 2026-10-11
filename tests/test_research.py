from __future__ import annotations

import pytest

from app.config.settings import Settings
from app.research.fetcher import (
    BlockedTargetError,
    WebsiteFetcher,
    _SsrfGuardAdapter,
    is_public_ip,
)
from app.research.text import extract_links, html_to_text


def _public_resolver(host: str) -> list[str]:
    """Deterministic public answer so offline tests never touch real DNS."""
    return ["93.184.216.34"]


def test_html_to_text_strips_tags_and_scripts() -> None:
    html = """
    <html><head><title>Home</title><script>var x = 1;</script></head>
    <body><h1>Glow Med Spa</h1><p>We offer <b>facials</b> &amp; peels.</p></body></html>
    """
    text = html_to_text(html)
    assert "Glow Med Spa" in text
    assert "facials" in text
    assert "&" in text
    assert "&amp;" not in text
    assert "var x" not in text
    assert "<h1>" not in text


def test_extract_links_same_domain_only() -> None:
    html = """
    <a href="/about">About</a>
    <a href="https://site.example/services">Services</a>
    <a href="https://other.example/page">Other</a>
    <a href="mailto:hi@site.example">Mail</a>
    <a href="tel:+15125550100">Call</a>
    <a href="/images/photo.png">Photo</a>
    <a href="#top">Anchor</a>
    """
    links = extract_links("https://site.example/", html)
    assert "https://site.example/about" in links
    assert "https://site.example/services" in links
    assert all("other.example" not in link for link in links)
    assert all(not link.endswith(".png") for link in links)
    assert all(not link.startswith("mailto:") for link in links)


class StubResponse:
    def __init__(self, status: int, body: str, content_type: str = "text/html") -> None:
        self.status_code = status
        self.text = body
        self.headers = {"Content-Type": content_type}


class StubSession:
    def __init__(self, routes: dict[str, StubResponse]) -> None:
        self.routes = routes
        self.requested: list[str] = []

    def get(self, url: str, **kwargs: object) -> StubResponse:
        self.requested.append(url)
        if url not in self.routes:
            return StubResponse(404, "not found", "text/plain")
        return self.routes[url]


def _site_routes() -> dict[str, StubResponse]:
    return {
        "https://site.example/": StubResponse(
            200,
            '<html><body><a href="/about">About</a><a href="/services">Services</a>'
            '<a href="/book">Book</a></body></html>',
        ),
        "https://site.example/about": StubResponse(
            200, "<html><body><p>About us</p></body></html>"
        ),
        "https://site.example/services": StubResponse(
            200, "<html><body><p>Our services</p></body></html>"
        ),
        "https://site.example/book": StubResponse(
            200, "<html><body><p>Book online</p></body></html>"
        ),
        "https://site.example/robots.txt": StubResponse(404, "no robots", "text/plain"),
    }


def test_fetch_site_respects_max_pages(tmp_path) -> None:
    from app.config.settings import Settings

    session = StubSession(_site_routes())
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            max_pages_per_site=2,
            request_delay_seconds=0.0,
        ),
        session=session,
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://site.example/")
    assert len(pages) == 2
    assert pages[0].url == "https://site.example/"


def test_fetch_site_skips_external_and_assets(tmp_path) -> None:
    from app.config.settings import Settings

    routes = _site_routes()
    routes["https://site.example/"] = StubResponse(
        200,
        '<a href="https://evil.example/x">x</a><a href="/about">about</a>'
        '<a href="/logo.png">logo</a>',
    )
    session = StubSession(routes)
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://site.example/")
    urls = {page.url for page in pages}
    assert urls == {"https://site.example/", "https://site.example/about"}


def test_fetch_site_respects_robots_txt(tmp_path) -> None:
    from app.config.settings import Settings

    routes = _site_routes()
    routes["https://site.example/robots.txt"] = StubResponse(
        200, "User-agent: *\nDisallow: /services\n", "text/plain"
    )
    session = StubSession(routes)
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://site.example/")
    urls = {page.url for page in pages}
    assert "https://site.example/services" not in urls
    assert "https://site.example/about" in urls


def test_fetch_site_uses_cache_on_second_run(tmp_path) -> None:
    from app.config.settings import Settings

    routes = _site_routes()
    first_session = StubSession(routes)
    settings = Settings(
        cache_dir=str(tmp_path / "cache"),
        request_delay_seconds=0.0,
        respect_robots=False,
    )
    WebsiteFetcher(
        settings, session=first_session, resolver=_public_resolver
    ).fetch_site("https://site.example/")

    class ExplodingSession:
        def get(self, url: str, **kwargs: object) -> StubResponse:
            raise AssertionError(f"unexpected network call: {url}")

    pages = WebsiteFetcher(
        settings, session=ExplodingSession(), resolver=_public_resolver
    ).fetch_site("https://site.example/")
    assert pages
    assert all(page.from_cache for page in pages)


def test_fetch_site_handles_missing_scheme(tmp_path) -> None:
    from app.config.settings import Settings

    session = StubSession(_site_routes())
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("site.example")
    assert pages[0].url == "https://site.example/"


def test_fetch_site_respects_robots_false_setting(tmp_path) -> None:
    from app.config.settings import Settings

    routes = _site_routes()
    routes["https://site.example/robots.txt"] = StubResponse(
        200, "User-agent: *\nDisallow: /\n", "text/plain"
    )
    session = StubSession(routes)
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=session,
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://site.example/")
    assert {page.url for page in pages} >= {
        "https://site.example/",
        "https://site.example/about",
    }


class RedirectStubResponse(StubResponse):
    """StubResponse that reports a final URL after redirects."""

    def __init__(
        self,
        status: int,
        body: str,
        content_type: str = "text/html",
        final_url: str | None = None,
    ) -> None:
        super().__init__(status, body, content_type)
        if final_url is not None:
            self.url = final_url


class FlakyStubSession(StubSession):
    """StubSession that raises ConnectionError for configured URLs."""

    def __init__(self, routes: dict[str, StubResponse], error_urls: set[str]) -> None:
        super().__init__(routes)
        self.error_urls = error_urls

    def get(self, url: str, **kwargs: object) -> StubResponse:
        if url in self.error_urls:
            raise ConnectionError("boom")
        return super().get(url, **kwargs)


def test_fetch_site_outcome_reports_failure_reasons(tmp_path) -> None:
    from app.config.settings import Settings

    routes = {
        "https://site.example/": StubResponse(
            200,
            '<a href="/ok">ok</a><a href="/missing">m</a>'
            '<a href="/broken">b</a><a href="/pdf">p</a>',
        ),
        "https://site.example/ok": StubResponse(200, "<p>ok</p>"),
        "https://site.example/missing": StubResponse(404, "nope", "text/plain"),
        "https://site.example/pdf": StubResponse(200, "binary", "application/pdf"),
    }
    session = FlakyStubSession(routes, {"https://site.example/broken"})
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=session,
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    assert {page.url for page in outcome.pages} == {
        "https://site.example/",
        "https://site.example/ok",
    }
    reasons = dict(outcome.failures)
    assert reasons["https://site.example/missing"] == "HTTP 404"
    assert reasons["https://site.example/broken"] == "request error: boom"
    assert reasons["https://site.example/pdf"] == "non-html content: application/pdf"


def test_fetch_site_outcome_records_robots_blocked(tmp_path) -> None:
    from app.config.settings import Settings

    routes = _site_routes()
    routes["https://site.example/robots.txt"] = StubResponse(
        200, "User-agent: *\nDisallow: /services\n", "text/plain"
    )
    session = StubSession(routes)
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    reasons = dict(outcome.failures)
    assert reasons.get("https://site.example/services") == "robots blocked"
    assert "https://site.example/about" in {page.url for page in outcome.pages}


def test_fetch_site_follows_www_variant_links(tmp_path) -> None:
    from app.config.settings import Settings

    routes = {
        "https://site.example/": StubResponse(
            200, '<a href="https://www.site.example/about">a</a>'
        ),
        "https://www.site.example/about": StubResponse(200, "<p>about</p>"),
    }
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=StubSession(routes),
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://site.example/")
    assert "https://www.site.example/about" in {page.url for page in pages}


def test_fetch_site_records_final_url_and_crawls_redirect_target(tmp_path) -> None:
    from app.config.settings import Settings

    routes = {
        "https://old.example/": RedirectStubResponse(
            200,
            '<a href="https://new.example/about">a</a>',
            final_url="https://new.example/home",
        ),
        "https://new.example/about": StubResponse(200, "<p>about</p>"),
    }
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=StubSession(routes),
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://old.example/")
    urls = {page.url for page in pages}
    assert "https://new.example/home" in urls
    assert "https://new.example/about" in urls


class RedirectingStubResponse(StubResponse):
    """A 3xx response carrying a Location header for redirect tests."""

    def __init__(self, status: int, location: str) -> None:
        super().__init__(status, "", "text/html")
        self.headers = {"Content-Type": "text/html", "Location": location}


def _guarded_fetcher(tmp_path, session, resolver=None) -> WebsiteFetcher:
    return WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
        resolver=resolver or _public_resolver,
    )


def test_blocks_private_and_reserved_ipv4_literals(tmp_path) -> None:
    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session)
    for url in (
        "http://127.0.0.1/",
        "http://10.0.0.5/",
        "http://172.16.0.9/",
        "http://192.168.1.10/",
        "http://169.254.169.254/latest/meta-data/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
    ):
        outcome = fetcher.fetch_site_outcome(url)
        assert outcome.pages == [], url
        assert outcome.failures, url
        assert outcome.failures[0][1].startswith("blocked target"), url
    assert session.requested == []


def test_blocks_localhost_hostname(tmp_path) -> None:
    session = StubSession({})
    # The default resolver handles ``localhost`` via the hosts file, offline.
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
    )
    outcome = fetcher.fetch_site_outcome("http://localhost/")
    assert outcome.pages == []
    assert outcome.failures and outcome.failures[0][1].startswith("blocked target")
    assert session.requested == []


def test_blocks_ipv6_local_literals(tmp_path) -> None:
    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session)
    for url in (
        "http://[::1]/",
        "http://[fe80::1]/",
        "http://[fc00::1]/",
        "http://[::ffff:127.0.0.1]/",
    ):
        outcome = fetcher.fetch_site_outcome(url)
        assert outcome.pages == [], url
        assert outcome.failures and outcome.failures[0][1].startswith("blocked target"), url
    assert session.requested == []


def test_blocks_public_hostname_resolving_to_private_ip(tmp_path) -> None:
    def resolver(host: str) -> list[str]:
        return ["10.1.2.3"]

    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session, resolver=resolver)
    outcome = fetcher.fetch_site_outcome("https://intranet.example/")
    assert outcome.pages == []
    assert outcome.failures and outcome.failures[0][1].startswith("blocked target")
    assert session.requested == []


def test_blocks_hostname_with_any_private_address(tmp_path) -> None:
    # Rebinding-style answer: a public record hiding a private one is rejected.
    def resolver(host: str) -> list[str]:
        return ["93.184.216.34", "10.0.0.1"]

    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session, resolver=resolver)
    outcome = fetcher.fetch_site_outcome("https://rebind.example/")
    assert outcome.pages == []
    assert outcome.failures and outcome.failures[0][1].startswith("blocked target")
    assert session.requested == []


def test_fails_safe_when_resolution_fails(tmp_path) -> None:
    def resolver(host: str) -> list[str]:
        raise OSError("no such host")

    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session, resolver=resolver)
    outcome = fetcher.fetch_site_outcome("https://unresolvable.example/")
    assert outcome.pages == []
    assert outcome.failures and outcome.failures[0][1].startswith("blocked target")
    assert session.requested == []


def test_allows_public_ip_literal(tmp_path) -> None:
    routes = {"http://93.184.216.34/": StubResponse(200, "<p>hi</p>")}
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=StubSession(routes),
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("http://93.184.216.34/")
    assert [page.url for page in pages] == ["http://93.184.216.34/"]


def test_blocks_redirect_to_private_literal(tmp_path) -> None:
    routes = {
        "https://public.example/": RedirectingStubResponse(302, "http://127.0.0.1/"),
    }
    session = StubSession(routes)
    fetcher = _guarded_fetcher(tmp_path, session)
    outcome = fetcher.fetch_site_outcome("https://public.example/")
    assert outcome.pages == []
    assert any("blocked target" in reason for _, reason in outcome.failures)
    assert "http://127.0.0.1/" not in session.requested


def test_blocks_redirect_to_hostname_resolving_private(tmp_path) -> None:
    def resolver(host: str) -> list[str]:
        return ["10.0.0.9"] if host == "internal.example" else ["93.184.216.34"]

    routes = {
        "https://public.example/": RedirectingStubResponse(
            302, "https://internal.example/"
        ),
        "https://internal.example/": StubResponse(200, "<p>secret</p>"),
    }
    session = StubSession(routes)
    fetcher = _guarded_fetcher(tmp_path, session, resolver=resolver)
    outcome = fetcher.fetch_site_outcome("https://public.example/")
    assert outcome.pages == []
    assert any("blocked target" in reason for _, reason in outcome.failures)
    assert "https://internal.example/" not in session.requested


def test_follows_redirect_to_public_target(tmp_path) -> None:
    routes = {
        "https://public.example/": RedirectingStubResponse(
            302, "https://public.example/home"
        ),
        "https://public.example/home": StubResponse(200, "<p>home</p>"),
    }
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=StubSession(routes),
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://public.example/")
    assert {page.url for page in outcome.pages} == {"https://public.example/home"}


def test_redirect_without_location_fails_cleanly(tmp_path) -> None:
    for location in ("", "   "):
        routes = {
            "https://public.example/": RedirectingStubResponse(302, location),
        }
        session = StubSession(routes)
        fetcher = WebsiteFetcher(
            Settings(
                cache_dir=str(tmp_path / "cache"),
                request_delay_seconds=0.0,
                respect_robots=False,
            ),
            session=session,
            resolver=_public_resolver,
        )
        outcome = fetcher.fetch_site_outcome("https://public.example/")
        assert outcome.pages == []
        assert any("redirect without location" in r for _, r in outcome.failures), location
        # No destination is guessed or contacted beyond the requested URL.
        assert session.requested == ["https://public.example/"]


def test_redirect_loop_is_bounded_and_reported(tmp_path) -> None:
    class LoopingSession:
        def get(self, url: str, **kwargs: object) -> RedirectingStubResponse:
            return RedirectingStubResponse(302, "https://public.example/")

    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=LoopingSession(),
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://public.example/")
    assert outcome.pages == []
    assert any("redirect loop" in r for _, r in outcome.failures)


def test_redirect_chain_is_bounded(tmp_path) -> None:
    class CountingSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, url: str, **kwargs: object) -> RedirectingStubResponse:
            self.calls += 1
            target = f"https://public.example/hop{self.calls}"
            return RedirectingStubResponse(302, target)

    session = CountingSession()
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=session,
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://public.example/")
    assert outcome.pages == []
    assert any("too many redirects" in r for _, r in outcome.failures)
    # Bounded: we never follow an unbounded chain.
    assert session.calls <= 6


def test_public_hostname_still_researched_normally(tmp_path) -> None:
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=StubSession(_site_routes()),
        resolver=_public_resolver,
    )
    pages = fetcher.fetch_site("https://site.example/")
    assert pages and pages[0].url == "https://site.example/"


def test_is_public_ip_classifies_special_ranges() -> None:
    assert is_public_ip("8.8.8.8") is True
    assert is_public_ip("93.184.216.34") is True
    assert is_public_ip("2606:4700:4700::1111") is True
    assert is_public_ip("10.0.0.1") is False
    assert is_public_ip("172.16.0.1") is False
    assert is_public_ip("192.168.0.1") is False
    assert is_public_ip("127.0.0.1") is False
    assert is_public_ip("169.254.169.254") is False
    assert is_public_ip("100.64.0.1") is False
    assert is_public_ip("0.0.0.0") is False
    assert is_public_ip("224.0.0.1") is False
    assert is_public_ip("255.255.255.255") is False
    assert is_public_ip("::1") is False
    assert is_public_ip("fe80::1") is False
    assert is_public_ip("fc00::1") is False
    assert is_public_ip("::ffff:127.0.0.1") is False
    assert is_public_ip("not-an-address") is False


def test_blocks_resolver_returning_no_addresses(tmp_path) -> None:
    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session, resolver=lambda host: [])
    outcome = fetcher.fetch_site_outcome("https://empty.example/")
    assert outcome.pages == []
    assert outcome.failures and outcome.failures[0][1].startswith("blocked target")
    assert session.requested == []


def test_blocks_resolver_returning_unusable_address(tmp_path) -> None:
    session = StubSession({})
    fetcher = _guarded_fetcher(tmp_path, session, resolver=lambda host: ["not-an-ip"])
    outcome = fetcher.fetch_site_outcome("https://garbage.example/")
    assert outcome.pages == []
    assert outcome.failures and outcome.failures[0][1].startswith("blocked target")
    assert session.requested == []


def test_ssrf_adapter_pins_validated_ip_and_preserves_hostname() -> None:
    import requests

    captured: dict = {}

    class RecordingPool:
        def connection_from_host(self, **kwargs: object) -> object:
            captured.update(kwargs)
            return object()

    adapter = _SsrfGuardAdapter(_public_resolver)
    adapter.poolmanager = RecordingPool()  # type: ignore[assignment]
    request = requests.Request("GET", "https://public.example/page").prepare()
    adapter.get_connection_with_tls_context(
        request, verify=True, proxies=None, cert=None
    )
    # Connection goes to the validated IP; TLS/SNI still checks the real host.
    assert captured["host"] == "93.184.216.34"
    assert captured["pool_kwargs"]["server_hostname"] == "public.example"
    assert captured["pool_kwargs"]["assert_hostname"] == "public.example"
    # The virtual-host Host header must stay the hostname, not the pinned IP.
    assert request.headers["Host"] == "public.example"


def test_ssrf_adapter_refuses_non_public_target() -> None:
    import requests

    adapter = _SsrfGuardAdapter(lambda host: ["10.0.0.1"])
    request = requests.Request("GET", "https://evil.example/").prepare()
    with pytest.raises(BlockedTargetError):
        adapter.get_connection_with_tls_context(
            request, verify=True, proxies=None, cert=None
        )


def _recording_adapter(resolver=_public_resolver):
    """Adapter whose poolmanager records the pool key instead of connecting."""

    captured: dict = {}

    class RecordingPool:
        def connection_from_host(self, **kwargs: object) -> object:
            captured.update(kwargs)
            return object()

    adapter = _SsrfGuardAdapter(resolver)
    adapter.poolmanager = RecordingPool()  # type: ignore[assignment]
    return adapter, captured


def test_ssrf_adapter_host_header_keeps_port_and_existing_value() -> None:
    import requests

    adapter, captured = _recording_adapter()
    request = requests.Request(
        "GET", "https://public.example:8443/page"
    ).prepare()
    adapter.get_connection_with_tls_context(request, verify=True, proxies=None)
    assert captured["host"] == "93.184.216.34"
    assert captured["port"] == 8443
    assert request.headers["Host"] == "public.example:8443"

    # An explicitly set Host header is never overwritten.
    request2 = requests.Request(
        "GET", "https://public.example/page", headers={"Host": "custom.example"}
    ).prepare()
    adapter.get_connection_with_tls_context(request2, verify=True, proxies=None)
    assert request2.headers["Host"] == "custom.example"


def test_ssrf_adapter_fails_closed_on_selected_proxy() -> None:
    import requests

    adapter, captured = _recording_adapter()
    proxies = {"https": "http://proxy.invalid:8080"}
    request = requests.Request("GET", "https://public.example/page").prepare()

    # Every supported connection entry point refuses a proxy that would make
    # urllib3 resolve/connect to the target itself, and never falls back to an
    # unpinned pool.
    with pytest.raises(BlockedTargetError, match="proxy"):
        adapter.get_connection_with_tls_context(
            request, verify=True, proxies=proxies, cert=None
        )
    with pytest.raises(BlockedTargetError, match="proxy"):
        adapter.get_connection("https://public.example/page", proxies=proxies)
    with pytest.raises(BlockedTargetError, match="proxy"):
        adapter._get_connection(request, verify=True, proxies=proxies, cert=None)
    assert captured == {}


def test_ssrf_adapter_ignores_proxies_that_do_not_apply() -> None:
    import requests

    adapter, captured = _recording_adapter()
    request = requests.Request("GET", "https://public.example/page").prepare()
    # http-only and empty-string proxy entries select no proxy for this URL.
    adapter.get_connection_with_tls_context(
        request,
        verify=True,
        proxies={"http": "http://proxy.invalid:8080", "https": ""},
    )
    assert captured["host"] == "93.184.216.34"


def test_ssrf_adapter_get_connection_pins_destination() -> None:
    adapter, captured = _recording_adapter()
    adapter.get_connection("https://public.example/page", proxies=None)
    assert captured["host"] == "93.184.216.34"
    assert captured["pool_kwargs"]["server_hostname"] == "public.example"


def test_ssrf_adapter_supports_requests_2_32_0_connection_path(monkeypatch) -> None:
    """requests 2.32.0/2.32.1 send() calls ``_get_connection`` with only the
    private three/four-argument ``_urllib3_request_context`` helper available."""
    import requests.adapters as adapters

    adapter, captured = _recording_adapter()
    monkeypatch.delattr(adapters.HTTPAdapter, "build_connection_pool_key_attributes")

    real_helper = adapters._urllib3_request_context

    def legacy_helper(request, verify, cert):  # requests 2.32.0/2.32.1 signature
        return real_helper(request, verify, cert, adapter.poolmanager)

    monkeypatch.setattr(adapters, "_urllib3_request_context", legacy_helper)

    import requests

    request = requests.Request("GET", "https://public.example/page").prepare()
    adapter._get_connection(request, verify=True, proxies=None, cert=None)
    assert captured["host"] == "93.184.216.34"
    assert captured["pool_kwargs"]["server_hostname"] == "public.example"
    assert captured["pool_kwargs"]["assert_hostname"] == "public.example"


def test_ssrf_adapter_fails_closed_when_urllib3_cannot_preserve_sni(
    monkeypatch,
) -> None:
    import requests

    import app.research.fetcher as fetcher_mod

    monkeypatch.setattr(fetcher_mod, "_https_connection_supports_pinned_sni", lambda: False)
    adapter, captured = _recording_adapter()
    request = requests.Request("GET", "https://public.example/page").prepare()
    with pytest.raises(BlockedTargetError, match="urllib3"):
        adapter.get_connection_with_tls_context(
            request, verify=True, proxies=None, cert=None
        )
    assert captured == {}


def test_session_disables_trust_env_and_starts_without_proxies(tmp_path) -> None:
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        resolver=_public_resolver,
    )
    session = fetcher.session
    # Environment proxies/CA-bundle/netrc are ignored for this client.
    assert session.trust_env is False
    assert session.proxies == {}


def test_session_ignores_environment_proxies(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://env-proxy.invalid:8080")
    monkeypatch.setenv("HTTPS_PROXY", "http://env-proxy.invalid:8080")
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        resolver=_public_resolver,
    )
    merged = fetcher.session.merge_environment_settings(
        "https://public.example/", {}, None, True, None
    )
    assert merged["proxies"] == {}
    assert merged["verify"] is True


def test_session_with_proxies_fails_closed_without_connecting(tmp_path) -> None:
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        resolver=_public_resolver,
    )
    fetcher.session.proxies = {"https": "http://proxy.invalid:8080"}
    outcome = fetcher.fetch_site_outcome("https://public.example/")
    assert outcome.pages == []
    assert outcome.failures
    assert "blocked target" in outcome.failures[0][1]


def test_blocks_robots_txt_redirect_to_private_target(tmp_path) -> None:
    routes = _site_routes()
    routes["https://site.example/robots.txt"] = RedirectingStubResponse(
        302, "http://169.254.169.254/robots.txt"
    )
    session = StubSession(routes)
    fetcher = _guarded_fetcher(tmp_path, session)
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    # The redirect destination is refused, so robots rules are unknown and the
    # crawl fails closed: no page is fetched at all.
    assert outcome.pages == []
    reasons = dict(outcome.failures)
    assert reasons["https://site.example/robots.txt"].startswith("blocked target")
    # The blocked destination and every site page were never contacted.
    assert "http://169.254.169.254/robots.txt" not in session.requested
    assert session.requested == ["https://site.example/robots.txt"]


def test_blocks_robots_txt_redirect_to_internal_hostname(tmp_path) -> None:
    def resolver(host: str) -> list[str]:
        return ["10.0.0.9"] if host == "internal.example" else ["93.184.216.34"]

    routes = _site_routes()
    routes["https://site.example/robots.txt"] = RedirectingStubResponse(
        302, "https://internal.example/robots.txt"
    )
    session = StubSession(routes)
    fetcher = _guarded_fetcher(tmp_path, session, resolver=resolver)
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    assert outcome.pages == []
    reasons = dict(outcome.failures)
    assert reasons["https://site.example/robots.txt"].startswith("blocked target")
    assert "https://internal.example/robots.txt" not in session.requested
    assert session.requested == ["https://site.example/robots.txt"]


def test_robots_txt_ordinary_fetch_failure_still_crawls(tmp_path) -> None:
    # A network error fetching robots.txt is not an SSRF block, so the
    # historical crawl-on behaviour is preserved.
    session = FlakyStubSession(_site_routes(), {"https://site.example/robots.txt"})
    fetcher = _guarded_fetcher(tmp_path, session)
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    assert {page.url for page in outcome.pages} >= {
        "https://site.example/",
        "https://site.example/about",
    }
    assert all("blocked target" not in reason for _, reason in outcome.failures)


def test_respect_robots_false_never_fetches_robots_txt(tmp_path) -> None:
    routes = _site_routes()
    routes["https://site.example/robots.txt"] = RedirectingStubResponse(
        302, "http://169.254.169.254/robots.txt"
    )
    session = StubSession(routes)
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
        ),
        session=session,
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    assert outcome.pages
    assert "https://site.example/robots.txt" not in session.requested
    assert "http://169.254.169.254/robots.txt" not in session.requested


def test_pinned_connection_preserves_host_header_end_to_end(tmp_path, monkeypatch) -> None:
    """Real socket: pin to the validated loopback IP but keep the Host header."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import app.research.fetcher as fetcher_mod

    captured: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            captured["host"] = self.headers.get("Host")
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html><body>ok</body></html>")

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        # Only the probe server's loopback address counts as "public" here.
        monkeypatch.setattr(
            fetcher_mod,
            "is_public_ip",
            lambda address: str(address).split("%")[0] == "127.0.0.1",
        )
        fetcher = WebsiteFetcher(
            Settings(
                cache_dir=str(tmp_path / "cache"),
                request_delay_seconds=0.0,
                respect_robots=False,
            ),
            resolver=lambda host: ["127.0.0.1"],
        )
        pages = fetcher.fetch_site(f"http://virtualhost.example:{port}/")
        assert [page.url for page in pages] == [
            f"http://virtualhost.example:{port}/"
        ]
        assert captured["host"] == f"virtualhost.example:{port}"
    finally:
        server.shutdown()
        server.server_close()


def test_normalize_url_strips_userinfo_credentials() -> None:
    from app.research.fetcher import normalize_url

    assert normalize_url("https://user:secret@site.example/path") == (
        "https://site.example/path"
    )
    assert normalize_url("http://user@site.example/") == "http://site.example/"
    # A host-only URL is unchanged.
    assert normalize_url("https://site.example/") == "https://site.example/"


def test_fetch_site_outcome_rejects_oversized_response(tmp_path) -> None:
    routes = {"https://site.example/": StubResponse(200, "x" * 5000)}
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
            max_response_bytes=1000,
        ),
        session=StubSession(routes),
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    assert outcome.pages == []
    assert any("response too large" in reason for _, reason in outcome.failures)


def test_fetch_site_outcome_rejects_oversized_content_length(tmp_path) -> None:
    class ContentLengthResponse(StubResponse):
        def __init__(self, status: int, body: str, length: int) -> None:
            super().__init__(status, body)
            self.headers = {
                "Content-Type": "text/html",
                "Content-Length": str(length),
            }

    routes = {"https://site.example/": ContentLengthResponse(200, "hi", 10_000_000)}
    fetcher = WebsiteFetcher(
        Settings(
            cache_dir=str(tmp_path / "cache"),
            request_delay_seconds=0.0,
            respect_robots=False,
            max_response_bytes=1000,
        ),
        session=StubSession(routes),
        resolver=_public_resolver,
    )
    outcome = fetcher.fetch_site_outcome("https://site.example/")
    assert outcome.pages == []
    assert any("response too large" in reason for _, reason in outcome.failures)
