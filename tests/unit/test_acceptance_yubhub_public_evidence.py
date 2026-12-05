from types import SimpleNamespace
from unittest.mock import patch

import pytest

from cli import acceptance_campaign, acceptance_journey, acceptance_public_source
from cli.acceptance_public_browser import _restriction
from cli.acceptance_public_source import ENDPOINTS, _source_copy_proof, primary_source_rate_limit
from cli.acceptance_source_setup import source_setup_extra_provider
from packages.persistence.store import identity


def test_yubhub_endpoint_and_campaign_selection_are_exact():
    assert ENDPOINTS["yubhub"] == (
        "https://api.yubhub.co/search?q=Backend+Engineer&perPage=10&country=US&arrangement=remote"
    )
    parsed = acceptance_campaign.build_parser().parse_args([
        "--evidence-dir", "outputs/run", "--startup-receipt", "outputs/startup.json",
        "--build-receipt", "outputs/build.json", "--public-source-provider", "yubhub",
    ])
    assert parsed.public_source_provider == "yubhub"
    assert source_setup_extra_provider("yubhub") == "wwr"


def test_yubhub_public_detail_budget_leaves_other_provider_policies_intact():
    assert {provider: primary_source_rate_limit(provider) for provider in ENDPOINTS} == {
        "yubhub": 15, "remotive": 5, "wwr": 5,
    }


@pytest.mark.parametrize(
    "provider,verified,seconds,accepted",
    [("yubhub", True, 210, True), ("yubhub", True, 211, False),
     ("yubhub", False, 121, False), ("wwr", True, 121, False)],
)
def test_longer_child_wait_applies_only_to_verified_yubhub(tmp_path, provider, verified, seconds, accepted):
    baseline = {key: "fixture" for key in ("profile_id", "application_id", "operation_id", "request_id")}
    baseline.update(external_submission_enabled=False, source={"commit": "a" * 40})
    with patch.object(acceptance_public_source, "_evidence_destination", side_effect=LookupError("valid input")):
        expected = LookupError if accepted else ValueError
        with pytest.raises(expected, match="valid input" if accepted else "PUBLIC_OBSERVATION_CONFIGURATION_INVALID"):
            acceptance_public_source.run(
                "http://127.0.0.1:18747", baseline, tmp_path / "public.json",
                acceptance_run_id="candidate", containment_preflight=lambda *_: None,
                provider=provider, employer_verification=verified, child_timeout_seconds=seconds,
            )


def test_yubhub_employer_opt_in_reaches_the_guarded_runner(tmp_path):
    with patch.object(acceptance_journey, "validate_target", side_effect=LookupError("guard entered")):
        with pytest.raises(LookupError, match="guard entered"):
            acceptance_journey.run(
                base_url="http://127.0.0.1:18747", evidence_dir=tmp_path,
                project_name="mjobs-fixture-abc", port=18747, run_id="mj292-yubhub",
                public_source_provider="yubhub", public_source_preflight=lambda *_: None,
                employer_verification=True,
            )

    source = {"commit": "a" * 40, "tree": "b" * 40,
              "working_tree_diff_sha256": acceptance_journey.EMPTY_HASH,
              "working_tree_status_sha256": acceptance_journey.EMPTY_HASH}
    checkpoint = acceptance_journey.JourneyCheckpoint.create(
        tmp_path / "journey.json", "mj292-yubhub", source, {},
        public_source_provider="yubhub", employer_verification=True,
    )
    assert checkpoint.binding["public_source_provider"] == "yubhub"
    assert checkpoint.binding["employer_verification"] is True


@pytest.mark.parametrize("location", [
    "Remote, Canada; Remote, United States",
    "Seattle, San Francisco, US-Remote, Chicago, New York",
    "United States (Remote)",
])
def test_yubhub_browser_only_credits_explicit_source_remote_geography(location):
    proof = _restriction([{"raw": {"location": location, "work_arrangement": "remote"}}], "yubhub")
    assert proof == {"source_field": "location", "source_value": location if location == "United States (Remote)"
                     else ("Remote, Canada" if location.startswith("Remote,") else "US-Remote")}


@pytest.mark.parametrize("raw", [
    {"location": "New York, NY", "work_arrangement": "remote"},
    {"location": "United States", "work_arrangement": "remote"},
    {"location": "Remote", "work_arrangement": "remote"},
])
def test_yubhub_browser_does_not_infer_geography_from_search_or_remote_only(raw):
    assert _restriction([{"raw": raw}], "yubhub") is None


def test_yubhub_receipt_proof_binds_adapter_normalized_durable_copy():
    from services.discovery import sources

    raw = {"id": "job-1", "company": "Publisher Co", "title": "Backend Engineer"}
    company = SimpleNamespace(identity_parts=("yubhub", "publisher-1"), name="Publisher Co")
    normalized = {
        "requisition": "job-1", "application_url": "https://publisher.example/jobs/job-1",
        "attributes": {"native_posting_id": "job-1", "fictional": False,
                       "submission_capability": "MANUAL_ONLY", "company_name": "Publisher Co"},
    }
    adapter_module = SimpleNamespace(YubHub=lambda: SimpleNamespace(normalize=lambda value: normalized),
                                     company_identity=lambda value: company)
    source_id = "a" * 64
    company_id = identity(*company.identity_parts)
    storage_id = identity(company_id, normalized["requisition"])
    endpoint = ENDPOINTS["yubhub"]
    posting = {"raw": raw, "job_id": "canonical-job", "source": endpoint,
               "source_job_id": storage_id, "id": identity(source_id, storage_id)}
    job = {"company_id": company_id, "company": "Publisher Co", "id": "canonical-job"}

    with patch.object(sources, "yubhub", adapter_module, create=True):
        native_id, normalized_sha = _source_copy_proof(job, posting, "yubhub", source_id, endpoint)

    from cli.acceptance_public_source import _digest
    assert native_id == "job-1"
    assert normalized_sha == _digest(normalized)
    assert job["company_id"] == company_id
