"""Point-in-time compliance decisions for MJ-REF-035 source candidates."""
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
AUDIT_PATH = ROOT / "docs/evidence/2026-12-06-aggregator-source-breadth.json"
EXPECTED_CLASSIFICATIONS = {
    "google_jobs": "NO_PUBLIC_RETRIEVAL_PATH",
    "indeed": "BETA_CLIENT_RESTRICTED",
    "linkedin": "POSTING_ONLY_PARTNER_RESTRICTED",
    "ziprecruiter": "DIRECT_MCP_ACCESS_BLOCKED",
    "glassdoor": "ACCEPTED_SITE_APPROVAL_REQUIRED",
}
CAPABILITIES = {
    "DISCOVERY",
    "JOB_DETAIL",
    "SALARY",
    "REMOTE_METADATA",
    "APPLICATION_REDIRECT",
    "DIRECT_APPLICATION",
    "APPLICATION_STATUS",
}


def load_audit():
    return json.loads(AUDIT_PATH.read_text(encoding="utf-8"))


def test_aggregator_audit_covers_each_provider_with_an_explicit_disabled_capability():
    audit = load_audit()

    assert audit["requirement_id"] == "MJ-REF-035"
    providers = {record["provider_id"]: record for record in audit["providers"]}
    assert set(providers) == set(EXPECTED_CLASSIFICATIONS)

    for provider_id, classification in EXPECTED_CLASSIFICATIONS.items():
        record = providers[provider_id]
        assert record["classification"] == classification
        assert record["stable_mjobs_collection_path"] is False
        assert record["adapter"]["enabled"] is False
        assert record["adapter"]["collection_strategy"] == "DISABLED"
        assert record["adapter"]["health_state"] == "DISABLED"
        assert record["adapter"]["normalization_state"] == "NOT_IMPLEMENTED"
        assert record["adapter"]["raw_provenance_state"] == "NOT_COLLECTED"
        assert set(record["capabilities"]) == CAPABILITIES
        assert not any(record["capabilities"].values())
        assert record["evidence"]
        assert all(item["url"].startswith("https://") for item in record["evidence"])

    assert audit["provider_child_issues_created"] == []
    assert audit["normalization_result"] == "NOT_APPLICABLE_NO_SUPPORTED_PROVIDER"


def test_ziprecruiter_live_probe_is_recorded_as_blocked_without_retries_or_search_calls():
    audit = load_audit()
    probes = audit["bounded_probe"]

    assert probes["provider"] == "ziprecruiter"
    assert probes["request_kind"] == "MCP_INITIALIZE_ONLY"
    assert probes["http_status"] == 403
    assert probes["timeout_seconds"] == 10
    assert probes["retry_count"] == 0
    assert probes["search_tool_invoked"] is False
    assert probes["circumvention_attempted"] is False


def test_reference_gap_matrix_records_partial_evaluation_and_links_its_evidence():
    matrix = json.loads((ROOT / "planning/REFERENCE_GAP_MATRIX.json").read_text(encoding="utf-8"))
    result = matrix["result_by_id"]["MJ-REF-035"]

    assert result["result"] == "PARTIAL"
    assert "docs/evidence/2026-12-06-aggregator-source-breadth.json" in result["evidence"]
