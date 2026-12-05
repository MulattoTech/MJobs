import pytest

from cli.acceptance_public_employer import (
    _detail_read_shortlist, _job_source_scope, _verify_job_list_scope,
)


def _row(trigger, candidate_ids, source_id="native-source"):
    child = {"trigger_job_id": trigger}
    proof = {"inventory_complete": True, "collector_source_id": source_id,
             "manifest": [{"canonical_job_id": value} for value in candidate_ids]}
    return {"child": child, "proof": proof}


def test_small_manifest_keeps_legacy_order_without_ranked_list_read():
    initial = {"baseline_job_ids": []}
    evidence = {"profile_id": "profile-1"}
    inventory = {"observations": [_row("trigger-1", ["native-1", "native-2"])]}

    def forbidden(*_args, **_kwargs):
        raise AssertionError("small manifest must preserve the old read path")

    assert _detail_read_shortlist(initial, evidence, inventory, forbidden) == [
        "trigger-1", "native-1", "native-2",
    ]


def test_baseline_heavy_manifest_filters_old_jobs_before_the_detail_cap():
    baseline = [f"baseline-{index:02}" for index in range(20)]
    initial = {"baseline_job_ids": baseline}
    evidence = {"profile_id": "profile-1"}
    inventory = {"observations": [_row("trigger-1", baseline + ["new-native-1"])]}

    def forbidden(*_args, **_kwargs):
        raise AssertionError("baseline-heavy small path must not need match ranking")

    assert _detail_read_shortlist(initial, evidence, inventory, forbidden) == [
        "trigger-1", "new-native-1",
    ]


def test_large_manifest_uses_profile_and_source_scoped_score_order_only_for_exact_candidates():
    initial = {"baseline_job_ids": ["baseline-job"]}
    evidence = {"profile_id": "profile-1"}
    candidates = [f"native-{index:02}" for index in range(20)]
    inventory = {"observations": [_row("trigger-1", candidates + ["baseline-job"])]}
    calls = []
    ranked_rows = [
        {"id": "unrelated-best", "match_score": 100},
        {"id": "native-07", "match_score": 96},
        {"id": "trigger-1", "match_score": 95},
        {"id": "native-03", "match_score": 82},
        {"id": "native-11", "match_score": 0},
        {"id": "native-12", "match_score": None},
    ]

    def read(method, path, *, params):
        calls.append((method, path, params))
        return {"jobs": ranked_rows}

    shortlist = _detail_read_shortlist(initial, evidence, inventory, read)

    assert shortlist == ["trigger-1", "native-07", "native-03"]
    assert calls == [("GET", "/jobs", {
        "profile_id": "profile-1", "job_source_id": "native-source",
        "sort": "score", "limit": 500,
    })]


def test_large_manifest_keeps_all_triggers_ahead_of_ranked_native_details():
    initial = {"baseline_job_ids": []}
    evidence = {"profile_id": "profile-1"}
    inventory = {"observations": [
        _row("trigger-1", [f"native-a-{i}" for i in range(10)]),
        _row("trigger-2", [f"native-b-{i}" for i in range(10)]),
    ]}

    def read(_method, _path, *, params):
        assert params["job_source_id"] == "native-source"
        return {"jobs": [{"id": f"native-a-{i}", "match_score": 90 - i} for i in range(10)]}

    shortlist = _detail_read_shortlist(initial, evidence, inventory, read)

    assert shortlist[:2] == ["trigger-1", "trigger-2"]
    assert len(shortlist) == 12
    assert shortlist[2:] == [f"native-a-{i}" for i in range(10)]


def test_browser_scope_uses_each_exact_captured_job_source():
    selected = {
        "trigger_job": {"id": "trigger-1"},
        "native_only_job": {"id": "native-1"},
        "inventory": {"collector_source_id": "native-source"},
    }
    evidence = {"source_id": "public-source"}

    assert _job_source_scope(selected, evidence, {"id": "trigger-1"}) == "public-source"
    assert _job_source_scope(selected, evidence, {"id": "native-1"}) == "native-source"
    with pytest.raises(ValueError, match="EMPLOYER_SELECTED_JOB_NOT_IN_CAPTURE"):
        _job_source_scope(selected, evidence, {"id": "substitute-job"})


def test_browser_scope_requires_the_exact_profile_source_title_company_and_scored_job():
    expected = {"id": "native-1", "title": "Backend Engineer", "company": "Stripe",
                "match": {"score": 86}}
    calls = []

    def read(method, path, *, params):
        calls.append((method, path, params))
        return {"jobs": [
            {"id": "substitute", "title": expected["title"], "company": expected["company"], "match_score": 86},
            {"id": "native-1", "title": expected["title"], "company": expected["company"], "match_score": 86},
        ]}

    _verify_job_list_scope(read, "profile-1", "native-source", expected)

    assert calls == [("GET", "/jobs", {
        "profile_id": "profile-1", "job_source_id": "native-source",
        "q": "", "title": "Backend Engineer", "company": "Stripe",
        "sort": "score", "limit": 500,
    })]


@pytest.mark.parametrize("rows", [
    [{"id": "substitute", "title": "Backend Engineer", "company": "Stripe", "match_score": 86}],
    [{"id": "native-1", "title": "Backend Engineer", "company": "Stripe", "match_score": 0}],
    [
        {"id": "native-1", "title": "Backend Engineer", "company": "Stripe", "match_score": 86},
        {"id": "native-1", "title": "Backend Engineer", "company": "Stripe", "match_score": 86},
    ],
])
def test_browser_scope_rejects_missing_or_ambiguous_exact_job(rows):
    expected = {"id": "native-1", "title": "Backend Engineer", "company": "Stripe",
                "match": {"score": 86}}

    with pytest.raises(ValueError):
        _verify_job_list_scope(lambda *_args, **_kwargs: {"jobs": rows},
                               "profile-1", "native-source", expected)
