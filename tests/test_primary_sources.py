from datetime import date
from time import monotonic

import httpx

from axiom.discovery import Candidate, DiscoveryRouter
from axiom.multihop import expand
from axiom.primary_sources import FederalRegisterDiscovery, PyPIDiscovery
from axiom.providers import PublicDiscovery
from axiom.ranking import rank


def test_federal_register_keeps_publisher_and_official_pdf():
    def handler(request):
        assert request.url.params["conditions[term]"] == "accessible equipment"
        return httpx.Response(200, json={"results": [
            {"html_url": "https://www.federalregister.gov/documents/fixture",
             "pdf_url": "https://www.govinfo.gov/content/pkg/fixture.pdf",
             "publication_date": "2024-07-25", "title": "Accessible Equipment",
             "agencies": [{"name": "Access Board"}], "type": "Rule", "document_number": "2024-00000"},
            {"html_url": "https://www.federalregister.gov.fake.example/documents/fixture"},
        ]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        sources = FederalRegisterDiscovery(client, "fixture")(
            "Federal Register accessible equipment", search_url=None, account=None, deadline=monotonic() + 4
        )
    assert len(sources) == 1
    assert sources[0].published_at == date(2024, 7, 25)
    assert sources[0].links == ("https://www.govinfo.gov/content/pkg/fixture.pdf",)


def test_pypi_uses_explicit_version_and_first_upload_date():
    def handler(request):
        assert request.url.path == "/pypi/uvicorn/0.34.0/json"
        return httpx.Response(200, json={
            "info": {"name": "uvicorn", "version": "0.34.0", "summary": "ASGI server"},
            "urls": [{"upload_time_iso_8601": "2025-01-02T07:00:00Z"},
                     {"upload_time_iso_8601": "2025-01-01T07:00:00Z"}],
        })

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        provider = PyPIDiscovery(client, "fixture")
        source, = provider("Find the Uvicorn 0.34.0 release on PyPI", search_url=None, account=None, deadline=monotonic() + 4)
    assert source.url == "https://pypi.org/project/uvicorn/0.34.0/"
    assert source.versions == ("0.34.0",)
    assert source.published_at == date(2025, 1, 1)


def test_pypi_unknown_distribution_returns_no_source():
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(404))) as client:
        result = PyPIDiscovery(client, "fixture")(
            "PyPI no-such-distribution", search_url=None, account=None, deadline=monotonic() + 4)
    assert result == ()


def test_exact_paper_title_beats_survey():
    title = "Robust detection in airborne imagery"
    survey = Candidate("https://doi.org/10.1000/survey", title + ": A Survey",
                       "Paper on robust detection in airborne imagery", source_kind="scholarly")
    original = Candidate("https://doi.org/10.1000/original", title, source_kind="scholarly")
    assert rank(title + " paper", [survey, original], max_age_days=None)[0][0] == original


def test_public_intent_routes_to_one_specialist_and_never_handles_site_account():
    def provider(name):
        def search(query, *, search_url, account, deadline):
            assert search_url is None and account is None
            return [Candidate(f"https://{name}.example/", name)]
        return search

    public = PublicDiscovery(provider("wiki"), provider("doi"), provider("github"),
                             regulatory=provider("regulatory"), packages=provider("packages"))
    router = DiscoveryRouter(public, lambda query, **kwargs: [
        Candidate(kwargs["search_url"], kwargs["account"]["username"]),
    ])
    request = dict(search_url=None, account=None, deadline=monotonic() + 4)
    assert [item.title for item in router("Federal Register proposed rule", **request)] == ["wiki", "regulatory"]
    assert [item.title for item in router("release on PyPI", **request)] == ["wiki", "packages"]
    site = router("Federal Register proposed rule", search_url="https://site.example/search",
                  account={"username": "fixture"}, deadline=monotonic() + 4)
    assert [item.title for item in site] == ["fixture"]


def test_account_scoped_multihop_never_calls_foreign_origins():
    site = "https://generated.example/search"
    expected = "https://generated.example:443/evidence"
    account = {"cookie": "fixture"}
    initial = [Candidate(site, "Evidence", links=(
        "https://outside.example/evidence", "http://generated.example/evidence", expected,
    ))]
    visited = []

    def follow(url, **kwargs):
        visited.append(url)
        assert kwargs["account"] is account
        return Candidate("https://outside.example/redirected", "Rejected result")

    assert expand("evidence", initial, follow, search_url=site, account=account,
                  deadline=monotonic() + 4) == []
    assert visited == [expected]


def test_manufacturer_lookup_ranks_official_sources_without_assuming_the_query_year():
    from axiom.product_sources import ManufacturerDiscovery

    ns = "http://www.sitemaps.org/schemas/sitemap/0.9"
    global_specs = "https://www.oppo.com/en/smartphones/series-a/a5x/specs/"
    india_specs = "https://www.oppo.com/in/smartphones/series-a/a5x/specs/"
    press = "https://www.oppo.com/in/newsroom/press/oppo-launches-a5x-5g/"
    five_g = "https://www.oppo.com/in/smartphones/series-a/a5x-5g/specs/"
    other_model = "https://www.oppo.com/en/smartphones/series-a/a5x2/specs/"
    outside = "https://example.org/en/smartphones/series-a/a5x/specs/"
    requested = []

    def respond(request):
        requested.append(str(request.url))
        assert request.url.host == "www.oppo.com" and not request.url.query
        urls = ((global_specs, other_model, outside) if request.url.path.startswith("/en/")
                else (india_specs, press, five_g))
        xml = f'<urlset xmlns="{ns}">' + "".join(
            f"<url><loc>{url}</loc><lastmod>2026-01-01</lastmod></url>" for url in urls
        ) + "</urlset>"
        return httpx.Response(200, text=xml)

    query = "Which processor was used in Oppo A5X in 2017?"
    general = lambda *args, **kwargs: [Candidate("https://en.wikipedia.org/wiki/Oppo", "Oppo product list")]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        official = ManufacturerDiscovery(client, "fixture")
        discovery = PublicDiscovery(general, general, general, manufacturer=official)
        kwargs = dict(search_url=None, account=None, deadline=monotonic() + 5)
        candidates = discovery(query, **kwargs)
        ordered = [candidate for candidate, _ in rank(query, candidates, max_age_days=None)]
        assert {item.url for item in ordered[:3]} == {global_specs, press, five_g}
        assert all(item.published_at is None for item in ordered[:3])
        assert official(query, **{**kwargs, "account": {"cookie": "synthetic"}}) == ()
        assert len(requested) == 2


def test_apple_sitemap_uses_exact_official_model_specifications():
    from axiom.product_sources import ManufacturerDiscovery

    base = "https://www.apple.com/iphone-17/specs/"
    other = "https://www.apple.com/iphone-17e/specs/"
    outside = "https://example.org/iphone-17/specs/"
    xml = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
        f"<url><loc>{url}</loc></url>" for url in (other, outside, base)
    ) + "</urlset>"

    def respond(request):
        assert str(request.url) == "https://www.apple.com/sitemap.xml"
        return httpx.Response(200, text=xml)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider = ManufacturerDiscovery(client, "fixture")
        candidates = provider("What chip is in the iPhone 17?", search_url=None,
                              account=None, deadline=monotonic() + 3)
    assert [item.url for item in candidates] == [base]


def test_optional_web_search_key_stays_on_the_index_and_private_queries_are_skipped():
    from axiom.providers import WebDiscovery

    requests = []

    def respond(request):
        requests.append(request)
        assert request.url.host == "api.search.brave.com"
        assert request.headers["X-Subscription-Token"] == "synthetic-test-value"
        return httpx.Response(200, json={"web": {"results": [
            {"title": "Manufacturer page", "url": "https://example.org/spec", "description": "Official specs"},
        ]}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        provider = WebDiscovery(client, "fixture", "synthetic-test-value")
        kwargs = dict(search_url=None, account=None, deadline=monotonic() + 4)
        assert [item.url for item in provider("public specs", **kwargs)] == ["https://example.org/spec"]
        assert provider("private", **{**kwargs, "search_url": "https://example.org/search"}) == ()
        assert provider("private", **{**kwargs, "account": {"cookie": "synthetic"}}) == ()
    assert len(requests) == 1
