"""Synthetic persistence controls for the scoped historical description policy."""
from copy import deepcopy
from xml.etree import ElementTree

import httpx
import pytest
from sqlalchemy import select, update

from packages.persistence import models as m
from packages.persistence.store import Store
from services.discovery.sources.collect import collect_source, configure_source
from services.discovery.sources.errors import SourceError
from services.discovery.sources.registry import source_adapter
from tests.integration.test_spine import PROFILE
from tests.unit.test_source_adapter_contract_sustain_223 import FIXTURES


# remote_ok is the historical selector alias; the four canonical providers are
# lever, remotive, remoteok and wwr. Greenhouse's metadata contract stays separate.
SELECTORS = ("lever", "remotive", "remoteok", "remote_ok", "wwr")
VALID_TEXT = "<p>Build Python services with SQL.</p>"
NO_POSTING_TABLES = ("canonical_jobs", "job_postings", "posting_snapshots",
                     "posting_value_candidates", "companies", "company_job_sources")


@pytest.fixture
def store(tmp_path):
    database = Store("sqlite:///" + (tmp_path / "description-policy.db").as_posix())
    database.migrate()
    database.bind_workspace_mode("FIXTURE")
    database.save_profile(PROFILE)
    try:
        yield database
    finally:
        database.engine.dispose()


def row(provider, slot, description):
    if provider == "wwr":
        item = ElementTree.fromstring(FIXTURES[provider]["rss"]).find("./channel/item")
        item.find("description").text = description
        for key in ("guid", "link"):
            item.find(key).text = f"https://weworkremotely.com/remote-jobs/example-python-engineer-{slot}"
        return item
    result = deepcopy(FIXTURES[provider]["raw"])
    result[FIXTURES[provider]["description_key"]] = description
    if provider == "lever":
        identifier = f"12345678-1234-1234-1234-{slot:012d}"
        result.update(id=identifier,
                      hostedUrl=f"https://jobs.lever.co/example/{identifier}",
                      applyUrl=f"https://jobs.lever.co/example/{identifier}")
    elif provider == "remotive":
        result.update(id=1000 + slot,
                      url=f"https://remotive.com/remote-jobs/software-dev/python-engineer-{1000 + slot}")
    else:
        result.update(id=str(2000 + slot),
                      url=f"https://remoteok.com/remote-jobs/python-engineer-example-{2000 + slot}",
                      apply_url=f"https://remoteok.com/remote-jobs/python-engineer-example-{2000 + slot}")
    return result


def transport(provider, rows):
    def respond(request):
        assert request.method == "GET"
        assert request.url.scheme == "https"
        if provider == "wwr":
            root = ElementTree.Element("rss", version="2.0")
            channel = ElementTree.SubElement(root, "channel")
            for item in rows:
                channel.append(deepcopy(item))
            return httpx.Response(200, content=ElementTree.tostring(root),
                                  headers={"content-type": "application/rss+xml"})
        payload = {"jobs": rows} if provider == "remotive" else rows
        return httpx.Response(200, json=payload)
    return httpx.MockTransport(respond)


def source(store, provider):
    return configure_source(store, FIXTURES[provider]["source"]["tenant"], provider=provider)


def collect(store, source_id, provider, rows):
    return collect_source(store, source_id, "fixture", refresh_matches=False,
                          transport=transport(provider, rows))


def permit_fixture_refresh(store, source_id):
    # This mutates only this test's generated SQLite source policy.
    with store.engine.begin() as connection:
        connection.execute(update(m.job_sources).where(m.job_sources.c.id == source_id)
                           .values(last_attempt=None, backoff_until=None))


@pytest.mark.parametrize("provider", SELECTORS)
@pytest.mark.parametrize("description", [
    pytest.param("", id="empty"),
    pytest.param(" \t\r\n ", id="whitespace"),
    pytest.param("<p> </p><script>synthetic_private()</script>", id="sanitized-empty"),
])
def test_normalized_empty_description_rejects_before_posting_writes(store, provider, description):
    source_id = source(store, provider)
    raw = row(provider, 1, description)
    adapter = source_adapter(FIXTURES[provider]["source"], transport=transport(provider, [raw]))
    batch = adapter.search()
    assert len(batch.items) == 1
    # The provider parser still preserves explicit missing data; rejection is
    # the collection policy, not a fabricated adapter parse error.
    assert adapter.normalize(batch.items[0].raw)["description"] == ""
    with pytest.raises(SourceError, match="^SOURCE_NO_VALID_JOBS$"):
        collect(store, source_id, provider, [raw])
    for table in NO_POSTING_TABLES:
        assert store.count(table) == 0, table
    with store.engine.connect() as connection:
        policy = connection.execute(select(m.job_sources)).mappings().one()
        observation = connection.execute(select(m.source_quality_observations)).mappings().one()
    assert policy["health_status"] == "FAILED"
    assert policy["last_error"] == "SOURCE_NO_VALID_JOBS"
    assert observation["available"] is True
    assert observation["enumerated"] == 1
    assert observation["accepted"] == 0
    assert observation["error_code"] == "SOURCE_NO_VALID_JOBS"


@pytest.mark.parametrize("provider", SELECTORS)
def test_nonblank_description_is_persisted_after_real_normalization(store, provider):
    source_id = source(store, provider)
    result = collect(store, source_id, provider, [row(provider, 1, VALID_TEXT)])
    assert (result["jobs_seen"], result["rejected"]) == (1, 0)
    with store.engine.connect() as connection:
        candidate = connection.execute(select(m.posting_value_candidates.c.normalized)).scalar_one()
    assert candidate["description"] == "Build Python services with SQL."
    assert store.count("job_postings") == 1


@pytest.mark.parametrize("provider", SELECTORS)
def test_mixed_batch_persists_valid_row_and_reports_partial_health(store, provider):
    source_id = source(store, provider)
    result = collect(store, source_id, provider,
                     [row(provider, 1, VALID_TEXT), row(provider, 2, "")])
    assert (result["jobs_seen"], result["rejected"]) == (1, 1)
    for table in ("canonical_jobs", "job_postings", "posting_snapshots", "posting_value_candidates"):
        assert store.count(table) == 1, table
    with store.engine.connect() as connection:
        policy = connection.execute(select(m.job_sources)).mappings().one()
        candidate = connection.execute(select(m.posting_value_candidates.c.normalized)).scalar_one()
    assert policy["health_status"] == "PARTIAL"
    assert candidate["description"] == "Build Python services with SQL."


@pytest.mark.parametrize("provider", SELECTORS)
def test_rejected_refresh_preserves_prior_posting_values_and_lifecycle(store, provider):
    source_id = source(store, provider)
    collect(store, source_id, provider, [row(provider, 1, VALID_TEXT)])
    job_id = store.jobs()[0]["id"]
    before = store.job(job_id)
    with store.engine.connect() as connection:
        before_raw = connection.execute(select(m.postings.c.raw)).scalar_one()
    permit_fixture_refresh(store, source_id)
    with pytest.raises(SourceError, match="^SOURCE_NO_VALID_JOBS$"):
        collect(store, source_id, provider, [row(provider, 1, "")])
    after = store.job(job_id)
    assert after["description"] == before["description"]
    assert after["status"] == before["status"]
    assert after["lifecycle_history"] == before["lifecycle_history"]
    assert after["description_revisions"] == before["description_revisions"]
    with store.engine.connect() as connection:
        assert connection.execute(select(m.postings.c.raw)).scalar_one() == before_raw
    assert store.count("posting_snapshots") == 1
    assert store.count("posting_value_candidates") == 1


def test_partial_lever_inventory_cannot_withdraw_omitted_prior_posting(store):
    provider = "lever"
    source_id = source(store, provider)
    collect(store, source_id, provider, [row(provider, 1, VALID_TEXT)])
    prior_job_id = store.jobs()[0]["id"]
    before = store.job(prior_job_id)
    assert before["status"] == "ACTIVE"
    permit_fixture_refresh(store, source_id)
    collect(store, source_id, provider,
            [row(provider, 2, VALID_TEXT), row(provider, 3, "")])
    partial = store.job(prior_job_id)
    assert partial["status"] == "ACTIVE"
    assert partial["lifecycle_history"] == before["lifecycle_history"]
    # The same source really can reconcile a later valid complete inventory;
    # the preceding assertion is not merely an inactive lifecycle fixture.
    permit_fixture_refresh(store, source_id)
    collect(store, source_id, provider, [row(provider, 2, VALID_TEXT)])
    assert store.job(prior_job_id)["status"] == "REMOVED"
