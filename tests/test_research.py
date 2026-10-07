from __future__ import annotations

from app.research.fetcher import WebsiteFetcher
from app.research.text import extract_links, html_to_text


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
    WebsiteFetcher(settings, session=first_session).fetch_site("https://site.example/")

    class ExplodingSession:
        def get(self, url: str, **kwargs: object) -> StubResponse:
            raise AssertionError(f"unexpected network call: {url}")

    pages = WebsiteFetcher(settings, session=ExplodingSession()).fetch_site(
        "https://site.example/"
    )
    assert pages
    assert all(page.from_cache for page in pages)


def test_fetch_site_handles_missing_scheme(tmp_path) -> None:
    from app.config.settings import Settings

    session = StubSession(_site_routes())
    fetcher = WebsiteFetcher(
        Settings(cache_dir=str(tmp_path / "cache"), request_delay_seconds=0.0),
        session=session,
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
    )
    pages = fetcher.fetch_site("https://site.example/")
    assert {page.url for page in pages} >= {
        "https://site.example/",
        "https://site.example/about",
    }
