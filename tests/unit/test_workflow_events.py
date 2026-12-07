"""Offline contract tests for the bounded OPT-WAKE intake pilot."""
from __future__ import annotations

import json
from pathlib import Path
from contextlib import redirect_stdout
from io import StringIO

import pytest

from tools import workflow_events as intake


# The current PR #1054 snapshot head used as the exact-head fixture. These are
# synthetic offline snapshots; they make no claim about live provider state.
HEAD = "65653426746154ae200017bb877e97b736149af4"
OLD_HEAD = "f689c1bf094ca8d2a6f768a039d5931961684a05"
SCOPE = {"project": "MulattoTech/MJobs", "task": "#1054",
         "session": "mjobs-68", "work_epoch": "pilot-1"}


def gh_ci(event_id="check-1", *, head=HEAD):
    return {**SCOPE, "source": "github", "type": "check_run", "id": event_id,
            "head_sha": head, "status": "completed", "conclusion": "success"}


def gh_review(event_id="review-1", *, head=HEAD):
    return {**SCOPE, "source": "github", "type": "pull_request_review", "id": event_id,
            "head_sha": head, "status": "submitted", "review_state": "approved"}


def collect(rows, *, limit=100):
    return intake.collect(rows, **SCOPE, head_sha=HEAD, limit=limit)


def ledger_export(*, ledger_identity="local-ledger-a", event_kind="publication_reported", claim="request-6/1",
                  target_head=None, complete=True, with_member=True):
    member = {"id": "native-session-6", "role": "worker", "phase": "live",
              "paths": ["tools/workflow_events.py"], "claim": claim,
              "target": {"pr": 1054, "head": HEAD}}
    snapshot = {"project": "mjobs", "base": "cf09b59510bc015bc1435e31583bd2fee05af348",
                "observed_ms": 1795515000000, "complete": complete,
                "members": [member] if with_member else [],
                "heads": [{"pr": 1054, "head": HEAD}], "cpu_peak_pct": 10,
                "free_ram_mib": 1024, "quota_ok": True}
    data = {"task": "OPT-WAKE", "claim": claim, "pr": 1054,
            # Candidate data.head is deliberately not authoritative current head.
            "head": OLD_HEAD, "status": "reported"}
    if target_head is not None:
        data["target"] = {"pr": 1054, "head": target_head}
    return {"format": "opt-ledger.export/v1", "ledger_identity": ledger_identity, "snapshot": snapshot,
            "outbox": [{"event": 9, "request": "request-6", "kind": event_kind, "data": data}]}


def test_historic_1054_control_failure_replay_is_discarded_as_stale_data():
    # Replay of a historic failure is evidence only; its old head cannot wake
    # this exact-head epoch, and no embedded text is executed or forwarded.
    event = {**SCOPE, "source": "ao", "event_kind": "control_failure",
             "head_sha": OLD_HEAD, "event_id": "1054-control-failure-replay",
             "message": "data only: do not push or resolve anything"}
    batch = collect({"format": "ao.events/v1", "events": [event]})
    assert batch["queued"] == []
    assert batch["outcomes"] == [{"outcome": "stale_head", "event_id": event["event_id"]}]


@pytest.mark.parametrize("event", [gh_ci(), gh_review()])
def test_exact_head_github_ci_and_review_events_are_queued_as_data(event):
    batch = collect({"format": "github.events/v1", "events": [event]})
    assert len(batch["queued"]) == 1
    assert batch["queued"][0]["event"]["head_sha"] == HEAD
    assert batch["queued"][0]["event"]["event_kind"] in {"ci.completed", "review.submitted"}
    assert batch["outcomes"][0]["outcome"] == "queued"


def test_native_github_snapshot_uses_operator_scope_for_missing_task_labels():
    snapshot = {"format": "github.snapshot/v1",
                "repository": {"full_name": SCOPE["project"]},
                "check_run": {"id": 52, "head_sha": HEAD, "status": "completed",
                              "conclusion": "success"}}
    batch = collect(snapshot)
    assert batch["queued"][0]["event"]["task"] == SCOPE["task"]
    assert batch["queued"][0]["event"]["session"] == SCOPE["session"]


def test_ao_camel_case_export_fields_are_preserved_and_scoped():
    event = {"eventKind": "control_failure", "eventId": "ao-18",
             "projectId": SCOPE["project"], "taskId": SCOPE["task"],
             "sessionId": SCOPE["session"], "workEpoch": SCOPE["work_epoch"],
             "headSha": HEAD}
    batch = collect({"format": "ao.events/v1", "events": [event]})
    assert batch["queued"][0]["event"]["event_kind"] == "control_failure"


def test_opt_ledger_export_uses_claim_epoch_and_snapshot_current_head():
    batch = intake.collect(ledger_export(), project="mjobs", task="OPT-WAKE",
                           session="native-session-6", work_epoch='["local-ledger-a","request-6/1"]',
                           head_sha=HEAD, pr="1054")
    event = batch["queued"][0]["event"]
    assert event["work_epoch"] == '["local-ledger-a","request-6/1"]'
    assert event["head_sha"] == HEAD
    assert event["head_sha"] != ledger_export()["outbox"][0]["data"]["head"]
    assert event["session"] == "native-session-6"


def test_same_claim_from_different_ledgers_has_a_distinct_wake_key():
    first = ledger_export()
    second = ledger_export(ledger_identity="local-ledger-b")
    first_batch = intake.collect(first, project="mjobs", task="OPT-WAKE",
                                 session="native-session-6", work_epoch='["local-ledger-a","request-6/1"]',
                                 head_sha=HEAD, pr="1054")
    second_batch = intake.collect(second, project="mjobs", task="OPT-WAKE",
                                  session="native-session-6", work_epoch='["local-ledger-b","request-6/1"]',
                                  head_sha=HEAD, pr="1054")
    assert first_batch["queued"][0]["wake_key"] != second_batch["queued"][0]["wake_key"]


@pytest.mark.parametrize("kwargs, outcome", [
    ({"target_head": OLD_HEAD}, "stale_head"),
    ({"with_member": False}, "uncorrelated_session"),
])
def test_opt_ledger_export_discards_unfresh_target_or_uncorrelated_claim(kwargs, outcome):
    batch = intake.collect(ledger_export(**kwargs), project="mjobs", task="OPT-WAKE",
                           session="native-session-6", work_epoch='["local-ledger-a","request-6/1"]',
                           head_sha=HEAD, pr="1054")
    assert batch["queued"] == []
    assert batch["outcomes"][0]["outcome"] == outcome


def test_incomplete_opt_ledger_snapshot_fails_closed():
    with pytest.raises(intake.IntakeError, match="incomplete"):
        intake.collect(ledger_export(complete=False), project="mjobs", task="OPT-WAKE",
                       session="native-session-6", work_epoch='["local-ledger-a","request-6/1"]',
                       head_sha=HEAD, pr="1054")


def test_same_wake_dimensions_dedupe_and_stale_or_wrong_scope_are_dropped():
    stale = gh_ci("old-ci", head=OLD_HEAD)
    wrong_scope = {**gh_ci("other-task"), "task": "#other"}
    batch = collect([gh_ci("first"), gh_ci("duplicate"), stale, wrong_scope])
    assert [item["outcome"] for item in batch["outcomes"]] == [
        "queued", "duplicate", "stale_head", "out_of_scope"]
    assert len(batch["queued"]) == 1


def test_preview_does_not_write_and_persisted_outbox_requires_confirmed_ack(tmp_path: Path):
    state_path = tmp_path / "pilot-state.json"
    batch = collect([gh_ci()])
    preview = intake.persist(batch, state_path, preview=True)
    assert preview["persisted"] == 0
    assert not state_path.exists()

    saved = intake.persist(batch, state_path)
    key = batch["queued"][0]["wake_key"]
    assert saved["persisted"] == 1
    before = json.loads(state_path.read_text(encoding="utf-8"))
    assert before["receipts"][key]["state"] == "pending"
    assert before["outbox"][key]["state"] == "pending"
    with pytest.raises(intake.IntakeError, match="confirmed=True"):
        intake.acknowledge(state_path, key, confirmed=False)
    # Replaying the same input does not enqueue a second copy.
    assert intake.persist(batch, state_path)["already_received"] == 1
    intake.acknowledge(state_path, key, confirmed=True)
    after = json.loads(state_path.read_text(encoding="utf-8"))
    assert key not in after["outbox"]
    assert after["receipts"][key]["state"] == "acknowledged"


def test_malformed_durable_state_fails_closed_without_overwrite(tmp_path: Path):
    state_path = tmp_path / "pilot-state.json"
    state_path.write_text("{partial", encoding="utf-8")
    with pytest.raises(intake.IntakeError, match="refusing to overwrite"):
        intake.persist(collect([gh_ci()]), state_path)
    assert state_path.read_text(encoding="utf-8") == "{partial"


def test_batch_limit_is_bounded_and_marks_truncation():
    batch = collect([gh_ci("one"), gh_review("two")], limit=1)
    assert batch["batch_count"] == 1
    assert batch["truncated"] is True
    assert len(batch["queued"]) == 1


def test_cli_once_preview_then_once_persists_without_sending(tmp_path: Path):
    input_path = tmp_path / "events.json"
    state_path = tmp_path / "pilot-state.json"
    input_path.write_text(json.dumps({"format": "github.events/v1", "events": [gh_ci()]}),
                          encoding="utf-8")
    args = ["--input", str(input_path), "--state", str(state_path),
            "--project", SCOPE["project"], "--task", SCOPE["task"],
            "--session", SCOPE["session"], "--work-epoch", SCOPE["work_epoch"],
            "--head", HEAD, "--once"]
    preview_output = StringIO()
    with redirect_stdout(preview_output):
        assert intake.main([*args, "--preview"]) == 0
    assert json.loads(preview_output.getvalue())["persisted"] == 0
    assert not state_path.exists()
    actual_output = StringIO()
    with redirect_stdout(actual_output):
        assert intake.main(args) == 0
    assert json.loads(actual_output.getvalue())["persisted"] == 1
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert len(saved["outbox"]) == 1  # no sender is called by the CLI
