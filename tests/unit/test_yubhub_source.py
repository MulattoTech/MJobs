"""YubHub adapter contract tests; all HTTP requests use synthetic fixtures."""
from copy import deepcopy
import json

import httpx
import pytest

from services.discovery.sources.contract import CollectionStrategy, SourceCapability
from services.discovery.sources.errors import SourceError
from services.discovery.sources.yubhub import (
    API_URL, MAX_PAGE_ITEMS, MAX_RESPONSE_BYTES, YubHub, company_identity,
    listing_url,
)


def row(**overrides):
    result = {
        "id": "job_325efb42-19c",
        "title": "Backend Engineer",
        "company": "Stripe",
        "location": "Remote, United States",
        "salary_range": "$180,000–$220,000 USD per year",
        "work_arrangement": "remote",
        "experience_level": "senior",
        "category": "Technology",
        "industry": "Financial Services",
        "source_url": "https://job-boards.greenhouse.io/stripe/jobs/6042172",
        "enriched_at": "2026-12-01T12:00:00Z",
        "company_logo_url": "https://cdn.yubhub.co/stripe.png",
        "rank_tier": "high",
    }
    result.update(overrides)
    return result


def adapter_for(payload, requests=None, **kwargs):
    requests = [] if requests is None else requests

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json=payload)

    return YubHub(transport=httpx.MockTransport(respond), **kwargs)


def test_search_makes_one_fixed_get_and_preserves_raw_provider_rows():
    payload = {"data": {"jobs": [row()]}, "links": {"next": "http://127.0.0.1/"}}
    original = deepcopy(payload)
    requests = []
    adapter = adapter_for(payload, requests)

    batch = adapter.search()

    assert len(requests) == 1
    assert requests[0].method == "GET"
    assert str(requests[0].url) == API_URL
    assert requests[0].headers["accept"] == "application/json"
    assert "authorization" not in requests[0].headers
    assert batch.endpoint == API_URL
    assert batch.complete_inventory is False
    assert batch.source_company is None
    assert batch.items[0].raw == original["data"]["jobs"][0]
    assert payload == original
    assert adapter.health() == "HEALTHY"


def test_sample_normalizes_truthfully_with_manual_submission_and_attribution():
    raw = row()
    normalized = YubHub().normalize(raw)
    attrs = normalized["attributes"]

    assert normalized["requisition"] == raw["id"]
    assert normalized["title"] == "Backend Engineer"
    assert normalized["application_url"] == raw["source_url"]
    assert normalized["location"] == raw["location"]
    assert normalized["description"] == (
        "Employer: Stripe. Location: Remote, United States. Work arrangement: remote. "
        "Experience level: senior. Salary range: $180,000–$220,000 USD per year. "
        "Category: Technology. Industry: Financial Services"
    )
    assert attrs["description_scope"] == "provider_listing_metadata_summary"
    assert attrs["provider_listing_url"] == "https://api.yubhub.co/stats/job/job_325efb42-19c"
    assert attrs["source_attribution"] == {
        "name": "Data by YubHub",
        "url": "https://yubhub.co",
        "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
    }
    assert attrs["submission_capability"] == "MANUAL_ONLY"
    assert attrs["fictional"] is False
    assert attrs["salary_min"] == 180000
    assert attrs["salary_max"] == 220000


def test_optional_full_description_is_cleaned_and_marked_as_full():
    result = YubHub().normalize(row(description="<p>Build <b>safe</b> APIs.</p>"))
    assert result["description"] == "Build safe APIs."
    assert result["attributes"]["description_scope"] == "provider_full_description"


def test_identity_uses_publisher_name_and_never_claims_official_company_domain():
    original = company_identity(row())
    changed_domain = company_identity(row(company_logo_url="https://elsewhere.example/logo.png"))
    renamed = company_identity(row(company="Stripe, Inc."))
    assert original.identity_parts == changed_domain.identity_parts
    assert original.identity_parts == ("yubhub", "stripe")
    assert original.name == "Stripe"
    assert original.domain == "yubhub.co"
    assert original.identity_parts != renamed.identity_parts


def test_listing_url_requires_provider_native_id():
    assert listing_url(row()) == "https://api.yubhub.co/stats/job/job_325efb42-19c"
    with pytest.raises(SourceError, match="^SOURCE_INVALID_JOB$"):
        listing_url(row(id="../private"))


def test_only_discovery_is_advertised_and_fetch_is_unsupported():
    adapter = YubHub()
    assert adapter.capabilities().strategy == CollectionStrategy.PUBLIC_JSON
    assert adapter.capabilities().features == frozenset({SourceCapability.DISCOVERY})
    with pytest.raises(SourceError, match="^SOURCE_UNSUPPORTED$"):
        adapter.fetch("job_325efb42-19c")


def test_builtin_registry_exposes_yubhub_with_published_rate_limit():
    from services.discovery.sources.registry import source_adapter

    selected = source_adapter({"provider": "yubhub", "rate_limit": 30}, transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"data": {"jobs": []}}),
    ))
    assert isinstance(selected, YubHub)
    assert selected.rate_limit == 30


@pytest.mark.parametrize(("name", "value", "code"), [
    ("tenant", "customer-1", "TENANT"),
    ("request_timeout", True, "REQUEST_TIMEOUT"),
    ("request_timeout", 1, "REQUEST_TIMEOUT"),
    ("rate_limit", 31, "RATE_LIMIT"),
    ("rate_limit", 0, "RATE_LIMIT"),
    ("concurrency", 9, "CONCURRENCY"),
])
def test_invalid_configuration_fails_closed(name, value, code):
    with pytest.raises(ValueError, match=f"^SOURCE_INVALID_{code}$"):
        YubHub(**{name: value})


@pytest.mark.parametrize("url", [
    "http://job-boards.greenhouse.io/stripe/jobs/6042172",
    "https://user@job-boards.greenhouse.io/stripe/jobs/6042172",
    "https://127.0.0.1/admin",
    "https://localhost/apply",
    "https://job-boards.greenhouse.io:443/stripe/jobs/6042172",
    "https://job-boards.greenhouse.io/stripe/jobs/6042172#fragment",
    "https://job-boards.greenhouse.io\\@evil.example/stripe/jobs/6042172",
])
def test_unsafe_application_url_is_rejected(url):
    with pytest.raises(SourceError, match="^SOURCE_INVALID_JOB$"):
        YubHub().normalize(row(source_url=url))


def test_invalid_row_identity_fails_the_batch_instead_of_dropping_the_row():
    adapter = adapter_for({"data": {"jobs": [row(), row(company=" ")]}})
    with pytest.raises(SourceError, match="^SOURCE_INVALID_JOB$"):
        adapter.search()
    assert adapter.health() == "SOURCE_INVALID_JOB"


@pytest.mark.parametrize("payload", [
    {},
    {"data": {"jobs": "not-a-list"}},
    {"data": {"jobs": [row()] * (MAX_PAGE_ITEMS + 1)}},
])
def test_malformed_or_oversized_page_is_rejected(payload):
    adapter = adapter_for(payload)
    with pytest.raises(SourceError, match="^SOURCE_PAYLOAD_INVALID$"):
        adapter.search()
    assert adapter.health() == "SOURCE_PAYLOAD_INVALID"


@pytest.mark.parametrize(("status", "headers", "code"), [
    (302, {"location": "http://127.0.0.1/"}, "SOURCE_REDIRECT_BLOCKED"),
    (429, {"retry-after": "90"}, "SOURCE_RATE_LIMITED"),
    (503, {}, "SOURCE_SERVER_ERROR"),
    (403, {}, "SOURCE_UNAVAILABLE"),
])
def test_http_redirect_and_failures_are_bounded(status, headers, code):
    requests = []
    transport = httpx.MockTransport(lambda request: (
        requests.append(request) or httpx.Response(status, headers=headers)
    ))
    adapter = YubHub(transport=transport)
    with pytest.raises(SourceError, match=f"^{code}$"):
        adapter.search()
    assert len(requests) == 1
    assert adapter.health() == code


def test_response_size_and_content_type_are_checked():
    oversized = httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"content-type": "application/json"}, content=b" " * (MAX_RESPONSE_BYTES + 1)))
    with pytest.raises(SourceError, match="^SOURCE_PAYLOAD_LIMIT$"):
        YubHub(transport=oversized).search()
    html = httpx.MockTransport(lambda request: httpx.Response(200, text="{}"))
    with pytest.raises(SourceError, match="^SOURCE_PAYLOAD_INVALID$"):
        YubHub(transport=html).search()


def test_bad_json_is_rejected():
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, headers={"content-type": "application/json"}, content=b'{"data":{"jobs":[]},"x":NaN}'))
    with pytest.raises(SourceError, match="^SOURCE_PAYLOAD_INVALID$"):
        YubHub(transport=transport).search()


def test_timeout_and_cancellation_are_reported_without_retry():
    timeout = httpx.MockTransport(lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("private")))
    with pytest.raises(SourceError, match="^SOURCE_TIMEOUT$"):
        YubHub(transport=timeout).search()
    with pytest.raises(RuntimeError, match="cancelled"):
        YubHub(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={
            "data": {"jobs": [row()]},
        })), check=lambda: (_ for _ in ()).throw(RuntimeError("cancelled"))).search()


def test_raw_row_is_not_mutated_by_normalization():
    raw = row()
    original = deepcopy(raw)
    YubHub().normalize(raw)
    assert raw == original
