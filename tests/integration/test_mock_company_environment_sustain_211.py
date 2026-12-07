"""Connected, repeatable proof of the fictional Example Systems environment."""
from __future__ import annotations

from html.parser import HTMLParser
import socket
from unittest.mock import patch
from urllib.parse import urljoin, urlsplit

from fastapi.testclient import TestClient

from fixtures.mock_server import create_mock_app


ORIGIN = "http://127.0.0.1"


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.anchors: list[dict[str, str]] = []

    def handle_starttag(self, tag, attrs):
        if tag.casefold() == "a":
            self.anchors.append(dict(attrs))


def _anchors(markup: str) -> list[dict[str, str]]:
    parser = _AnchorParser()
    parser.feed(markup)
    parser.close()
    return parser.anchors


def _assert_loopback(url: str) -> None:
    parsed = urlsplit(url)
    assert parsed.scheme == "http"
    assert parsed.hostname == "127.0.0.1"
    assert parsed.username is None
    assert parsed.password is None


def _walk_company_environment(client: TestClient) -> dict:
    homepage = client.get("/company")
    assert homepage.status_code == 200
    assert "Example Systems Inc." in homepage.text
    careers = [
        anchor for anchor in _anchors(homepage.text)
        if anchor.get("rel") == "careers"
    ]
    assert careers == [{"rel": "careers", "href": "/company/careers"}]
    careers_url = urljoin(str(homepage.request.url), careers[0]["href"])
    assert careers_url == ORIGIN + "/company/careers"
    _assert_loopback(careers_url)

    redirect = client.get(careers_url, follow_redirects=False)
    assert redirect.status_code == 307
    assert redirect.headers["location"] == "/ats/example"
    tenant_url = urljoin(careers_url, redirect.headers["location"])
    assert tenant_url == ORIGIN + "/ats/example"
    _assert_loopback(tenant_url)

    tenant = client.get(tenant_url)
    assert tenant.status_code == 200
    assert "Example Systems jobs" in tenant.text
    job_links = [
        anchor for anchor in _anchors(tenant.text)
        if anchor.get("data-provider") == "mock-ats"
    ]
    assert job_links == [{
        "data-provider": "mock-ats",
        "data-tenant": "example",
        "href": "/ats/example/jobs",
    }]
    jobs_url = urljoin(str(tenant.request.url), job_links[0]["href"])
    assert jobs_url == ORIGIN + "/ats/example/jobs"
    _assert_loopback(jobs_url)

    response = client.get(jobs_url)
    assert response.status_code == 200
    payload = response.json()
    description = (
        "<p>Required: Python and SQL. Responsibilities: "
        "Build and support Python and SQL systems.</p>"
    )
    expected = {"jobs": [
        {
            "source_job_id": "employer-A",
            "requisition": "A",
            "tenant": "example",
            "company": "Example Systems Inc.",
            "company_website": ORIGIN + "/company",
            "title": "Python Developer",
            "description": description,
            "skills": ["Python", "SQL"],
            "location": "United States",
            "remote_type": "REMOTE",
            "salary_min": 80000,
            "salary_max": 110000,
            "salary_currency": "USD",
            "salary_period": "YEAR",
            "application_url": ORIGIN + "/ats/apply/A",
        },
        {
            "source_job_id": "employer-B",
            "requisition": "B",
            "tenant": "example",
            "company": "Example Systems Inc.",
            "company_website": ORIGIN + "/company",
            "title": "Data Engineer",
            "description": description,
            "skills": ["Python", "SQL"],
            "location": "United States",
            "remote_type": "REMOTE",
            "salary_min": 80000,
            "salary_max": 110000,
            "salary_currency": "USD",
            "salary_period": "YEAR",
            "application_url": ORIGIN + "/ats/apply/B",
        },
    ]}
    assert payload == expected
    for job in payload["jobs"]:
        _assert_loopback(job["company_website"])
        _assert_loopback(job["application_url"])
    return payload


def test_example_systems_homepage_careers_tenant_and_jobs_are_local_and_repeatable():
    with patch.object(
        socket,
        "create_connection",
        side_effect=AssertionError("real network forbidden in mock company fixture"),
    ):
        with TestClient(create_mock_app(), base_url=ORIGIN) as client:
            first = _walk_company_environment(client)
            second = _walk_company_environment(client)

    assert first == second
