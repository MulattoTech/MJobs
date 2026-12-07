"""Safety and classification checks for offline MJ-REQ-292 public evidence."""
import pytest

from tools.verification.mj293_public_proof_triage import summarize_public_observations


def test_terminal_children_are_counted_without_identifiers():
    data = {"collection_state": "COMPLETED", "child_discovery": {
        "enrolled_sources": [], "children": [
            {"state": "BLOCKED", "reason": "COMPANY_DOMAIN_CORROBORATION_REQUIRED",
             "company_id": "private-123", "url": "https://private.example"},
            {"state": "BLOCKED", "reason": "COMPANY_DOMAIN_CORROBORATION_REQUIRED"},
        ]}}
    result = summarize_public_observations(data)
    assert result["child_count"] == 2
    assert result["reasons"] == {"COMPANY_DOMAIN_CORROBORATION_REQUIRED": 2}
    assert result["enrolled_sources_present"] is False
    assert "private" not in str(result)
    assert "example" not in str(result)


def test_untrusted_codes_and_states_are_not_reflected():
    result = summarize_public_observations({"collection_state": "secret", "child_discovery": {
        "children": [{"state": "user-private-state", "reason": "user-private-reason"}]}})
    assert result["states"] == {"OTHER": 1}
    assert result["reasons"] == {"OTHER": 1}
    assert result["public_collection_state"] == "UNKNOWN"


@pytest.mark.parametrize("state", [[], {}, 3, None])
def test_unhashable_or_nonstring_collection_state_is_redacted(state):
    result = summarize_public_observations({"collection_state": state, "child_discovery": {
        "children": []}})
    assert result["public_collection_state"] == "UNKNOWN"


@pytest.mark.parametrize("data", [None, [], {}, {"child_discovery": {"children": "wrong"}},
                                  {"child_discovery": {"children": [{}]}},
                                  {"child_discovery": {"children": [1]}}])
def test_invalid_input_fails_closed(data):
    with pytest.raises(ValueError):
        summarize_public_observations(data)


def test_child_limit_is_bounded_and_summary_cannot_promote_acceptance():
    child = {'state': 'COMPLETED', 'reason': 'private-untrusted-reason'}
    result = summarize_public_observations({'collection_state': 'COMPLETED',
        'result': 'PASS', 'acceptance_observations': [{'status': 'PASS'}],
        'child_discovery': {'children': [child] * 1000, 'enrolled_sources': [{}]}})
    assert result['child_count'] == 1000
    assert result['states'] == {'COMPLETED': 1000}
    assert result['reasons'] == {'OTHER': 1000}
    assert result['employer_sources_enrolled'] == 1
    assert result['enrolled_sources_present'] is True
    assert 'result' not in result and 'acceptance_observations' not in result
    assert result['caveat'] == 'Classification only; no official-domain or full acceptance credit'
    with pytest.raises(ValueError, match='invalid bounded child evidence'):
        summarize_public_observations({'child_discovery': {'children': [child] * 1001}})


def test_cli_emits_only_indexed_sanitized_summaries(tmp_path, monkeypatch, capsys):
    import json
    from tools.verification.mj293_public_proof_triage import main
    paths = []
    for index in range(2):
        path = tmp_path / ('private-input-' + str(index) + '.json')
        path.write_text(json.dumps({'private': 'synthetic-secret-never-serialize',
            'collection_state': 'FAILED', 'child_discovery': {'children': [],
                'enrolled_sources': []}}), encoding='utf-8')
        paths.append(str(path))
    monkeypatch.setattr('sys.argv', ['mj293_public_proof_triage', *paths])
    assert main() == 0
    output = capsys.readouterr().out
    value = json.loads(output)
    assert value['schema'] == 'MJ293_PUBLIC_PROOF_TRIAGE_V1'
    assert [row['input_index'] for row in value['runs']] == [1, 2]
    assert all(row['public_collection_state'] == 'FAILED' for row in value['runs'])
    assert 'private-input' not in output and 'synthetic-secret' not in output
