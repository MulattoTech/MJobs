"""Bounded, offline event intake for explicit workflow wake batches.

Input is data only. This module never sends events or executes instructions.
The single state file contains both receipts and the durable outbox so each
batch update is one atomic replacement. Delivery is at-least-once; see CLI help.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

SHA = re.compile(r"^[0-9a-f]{40}$")
MAX_BYTES = 2_000_000
MAX_EVENTS = 500
SUPPORTED = {"ci.completed", "review.submitted", "control_failure", "claim_reserved",
             "claim_reported", "publication_reserved", "publication_reported"}


class IntakeError(ValueError):
    """An input or durable state record is invalid."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise IntakeError(f"{field} must be a nonempty string of at most 300 characters")
    return value.strip()


def wake_key(event: dict[str, Any]) -> str:
    """Stable key over the exact project/task/session/epoch/head/kind tuple."""
    fields = ("project", "task", "session", "work_epoch", "head_sha", "event_kind")
    return hashlib.sha256(_canonical([_text(event.get(k), k) for k in fields])).hexdigest()


def ledger_work_epoch(ledger_identity: str, claim: str) -> str:
    """Unambiguously bind a local claim attempt to its originating ledger."""
    return _canonical([_text(ledger_identity, "ledger_identity"), _text(claim, "claim")]).decode("utf-8")


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def _event_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        fmt = payload.get("format")
        if fmt not in (None, "ao.events/v1", "github.events/v1", "ao.snapshot/v1", "github.snapshot/v1"):
            raise IntakeError("unsupported snapshot format")
        rows = payload.get("events")
        if rows is None:
            rows = payload.get("activity")
        if rows is None:
            # A single structured GitHub check/review snapshot is also valid.
            rows = [payload] if any(k in payload for k in ("check_run", "workflow_run", "pull_request_review")) else []
    else:
        raise IntakeError("input must be an event list or structured snapshot")
    if not isinstance(rows, list) or len(rows) > MAX_EVENTS or any(not isinstance(row, dict) for row in rows):
        raise IntakeError(f"events must be an array of at most {MAX_EVENTS} objects")
    return rows


def normalize(row: dict[str, Any], scope: dict[str, str] | None = None) -> dict[str, Any] | None:
    """Map AO exported rows and GitHub check/review snapshots to data events."""
    body = row
    source = row.get("source")
    if isinstance(row.get("check_run"), dict):
        body, source = row["check_run"], "github"
    elif isinstance(row.get("workflow_run"), dict):
        body, source = row["workflow_run"], "github"
    elif isinstance(row.get("pull_request_review"), dict):
        body, source = row["pull_request_review"], "github"

    raw_kind = _first(row, "event_kind", "eventKind", "kind", "type", "name")
    if isinstance(body, dict) and body is not row:
        raw_kind = "pull_request_review" if "pull_request_review" in row else (
            "check_run" if "check_run" in row else "workflow_run")
    kind_map = {
        "check_run": "ci.completed", "check_run.completed": "ci.completed", "ci.completed": "ci.completed",
        "workflow_run": "ci.completed", "workflow_run.completed": "ci.completed",
        "pull_request_review": "review.submitted", "review.submitted": "review.submitted",
        "control_failure": "control_failure", "control.failure": "control_failure",
        "claim_reserved": "claim_reserved", "claim_reported": "claim_reported",
        "publication_reserved": "publication_reserved", "publication_reported": "publication_reported",
    }
    kind = kind_map.get(str(raw_kind).lower())
    if kind not in SUPPORTED:
        return None

    # GitHub event exports often place the PR metadata under its top-level pull_request.
    pr = row.get("pull_request") if isinstance(row.get("pull_request"), dict) else {}
    repo = row.get("repository") if isinstance(row.get("repository"), dict) else {}
    head = _first(body, "head_sha", "headSha", "sha")
    if head is None and isinstance(body.get("head"), dict):
        head = body["head"].get("sha")
    if head is None and isinstance(pr.get("head"), dict):
        head = pr["head"].get("sha")
    session_data = row.get("session") if isinstance(row.get("session"), dict) else {}
    active_scope = scope or {}
    event = {
        "project": _first(row, "project", "project_id", "projectId") or session_data.get("projectId") or repo.get("full_name") or active_scope.get("project"),
        "task": _first(row, "task", "task_id", "taskId", "work_id") or active_scope.get("task"),
        "session": _first(row, "session_id", "sessionId") or (row.get("session") if isinstance(row.get("session"), str) else None) or session_data.get("id") or active_scope.get("session"),
        "work_epoch": _first(row, "work_epoch", "workEpoch", "epoch") or active_scope.get("work_epoch"),
        "head_sha": head,
        "event_kind": kind,
        "source": source or ("github" if body is not row else "ao"),
        "event_id": _first(row, "event_id", "eventId", "id") or _first(body, "id", "node_id"),
        "status": _first(body, "conclusion", "state", "status", "review_state"),
    }
    for key in ("project", "task", "session", "work_epoch", "event_kind", "source"):
        event[key] = _text(event[key], key)
    if not isinstance(event["head_sha"], str) or not SHA.fullmatch(event["head_sha"]):
        raise IntakeError("head_sha must be a full lowercase 40-character SHA")
    if event["status"] is not None:
        event["status"] = _text(event["status"], "status")
    return event


def _collect_ledger(payload: dict[str, Any], *, project: str, task: str, session: str,
                    work_epoch: str, head_sha: str | None, pr: str | None,
                    limit: int) -> dict[str, Any]:
    """Translate the read-only OPT-LEDGER export without treating candidates as heads."""
    snapshot, rows = payload.get("snapshot"), payload.get("outbox")
    if not isinstance(snapshot, dict) or not isinstance(rows, list):
        raise IntakeError("OPT-LEDGER export requires snapshot and outbox fields")
    if snapshot.get("complete") is not True:
        raise IntakeError("incomplete OPT-LEDGER snapshot cannot produce wake events")
    if snapshot.get("project") != project or project != "mjobs":
        raise IntakeError("OPT-LEDGER project must match the MJobs pilot scope")
    ledger_identity = _text(payload.get("ledger_identity"), "ledger_identity")
    if not isinstance(snapshot.get("base"), str) or not SHA.fullmatch(snapshot["base"]):
        raise IntakeError("OPT-LEDGER snapshot base must be a full lowercase SHA")
    if not isinstance(snapshot.get("observed_ms"), int) or isinstance(snapshot["observed_ms"], bool):
        raise IntakeError("OPT-LEDGER snapshot requires observed_ms")
    members, heads = snapshot.get("members"), snapshot.get("heads")
    if not isinstance(members, list) or not isinstance(heads, list):
        raise IntakeError("OPT-LEDGER snapshot requires members and heads arrays")
    by_claim: dict[str, list[dict[str, Any]]] = {}
    for member in members:
        if isinstance(member, dict) and isinstance(member.get("claim"), str) and member.get("id"):
            by_claim.setdefault(member["claim"], []).append(member)
    head_by_pr: dict[str, str] = {}
    for item in heads:
        if not isinstance(item, dict) or item.get("pr") is None or not isinstance(item.get("head"), str) or not SHA.fullmatch(item["head"]):
            raise IntakeError("OPT-LEDGER heads must map PR identities to full lowercase SHAs")
        key = str(item["pr"])
        if key in head_by_pr:
            raise IntakeError("duplicate PR head in OPT-LEDGER snapshot")
        head_by_pr[key] = item["head"]
    if len(rows) > MAX_EVENTS or not 1 <= limit <= MAX_EVENTS:
        raise IntakeError(f"outbox and limit must be bounded to {MAX_EVENTS} events")
    accepted, outcomes, seen = [], [], set()
    for row in rows[:limit]:
        if not isinstance(row, dict):
            outcomes.append({"outcome": "unsupported"})
            continue
        data = row.get("data") if isinstance(row.get("data"), dict) else {}
        event_id = row.get("event")
        kind = row.get("kind")
        claim = data.get("claim")
        if kind not in {"claim_reserved", "claim_reported", "publication_reserved", "publication_reported"}:
            outcomes.append({"outcome": "unsupported", "event_id": event_id})
            continue
        if not isinstance(claim, str) or not claim:
            outcomes.append({"outcome": "unknown_work_epoch", "event_id": event_id})
            continue
        matches = by_claim.get(claim, [])
        if len(matches) != 1:
            outcomes.append({"outcome": "uncorrelated_session", "event_id": event_id})
            continue
        member = matches[0]
        if member.get("phase") not in {"live", "starting", "idle"}:
            outcomes.append({"outcome": "inactive_session", "event_id": event_id})
            continue
        target = data.get("target") if isinstance(data.get("target"), dict) else {}
        event_pr = target.get("pr", data.get("pr"))
        if event_pr is None or str(event_pr) not in head_by_pr:
            outcomes.append({"outcome": "missing_current_head", "event_id": event_id})
            continue
        current_head = head_by_pr[str(event_pr)]
        # A review target's head must still be current. data.head on a publication
        # event is only a proposed candidate and is deliberately never used here.
        target_head = target.get("head")
        if target_head is not None and target_head != current_head:
            outcomes.append({"outcome": "stale_head", "event_id": event_id})
            continue
        attempt_epoch = ledger_work_epoch(ledger_identity, claim)
        event = {"project": project, "task": _text(data.get("task"), "task"),
                 "session": _text(member.get("id"), "session"), "work_epoch": attempt_epoch,
                 "head_sha": current_head, "event_kind": kind, "source": "opt-ledger",
                 "event_id": str(event_id) if event_id is not None else None,
                 "status": _text(data.get("status"), "status") if data.get("status") is not None else None}
        if event["task"] != task or event["session"] != session or work_epoch not in {claim, event["work_epoch"]}:
            outcomes.append({"outcome": "out_of_scope", "event_id": event["event_id"]})
            continue
        if pr is not None and str(event_pr) != str(pr):
            outcomes.append({"outcome": "out_of_scope", "event_id": event["event_id"]})
            continue
        if head_sha is not None and current_head != head_sha:
            outcomes.append({"outcome": "stale_head", "event_id": event["event_id"]})
            continue
        key = wake_key(event)
        if key in seen:
            outcomes.append({"outcome": "duplicate", "wake_key": key, "event_id": event["event_id"]})
            continue
        seen.add(key)
        accepted.append({"wake_key": key, "event": event})
        outcomes.append({"outcome": "queued", "wake_key": key, "event_id": event["event_id"]})
    return {"batch_count": len(rows[:limit]), "queued": accepted, "outcomes": outcomes,
            "truncated": len(rows) > limit}


def collect(payload: Any, *, project: str, task: str, session: str,
            work_epoch: str, head_sha: str | None, limit: int = 100,
            pr: str | None = None) -> dict[str, Any]:
    """Create a bounded batch, discarding stale revisions and duplicate keys."""
    if isinstance(payload, dict) and payload.get("format") == "opt-ledger.export/v1":
        return _collect_ledger(payload, project=project, task=task, session=session,
                               work_epoch=work_epoch, head_sha=head_sha, pr=pr, limit=limit)
    if not isinstance(head_sha, str) or not SHA.fullmatch(head_sha):
        raise IntakeError("current head must be a full lowercase 40-character SHA")
    for key, value in (("project", project), ("task", task), ("session", session), ("work_epoch", work_epoch)):
        _text(value, key)
    if not 1 <= limit <= MAX_EVENTS:
        raise IntakeError(f"limit must be between 1 and {MAX_EVENTS}")
    rows = _event_rows(payload)
    outcomes: list[dict[str, Any]] = []
    seen: set[str] = set()
    accepted: list[dict[str, Any]] = []
    for row in rows[:limit]:
        event = normalize(row, {"project": project, "task": task, "session": session,
                                "work_epoch": work_epoch})
        if event is None:
            outcomes.append({"outcome": "unsupported", "event_id": row.get("id")})
            continue
        if any(event[field] != value for field, value in (("project", project), ("task", task),
                 ("session", session), ("work_epoch", work_epoch))):
            outcomes.append({"outcome": "out_of_scope", "event_id": event["event_id"]})
            continue
        if event["head_sha"] != head_sha:
            outcomes.append({"outcome": "stale_head", "event_id": event["event_id"]})
            continue
        key = wake_key(event)
        if key in seen:
            outcomes.append({"outcome": "duplicate", "wake_key": key, "event_id": event["event_id"]})
            continue
        seen.add(key)
        accepted.append({"wake_key": key, "event": event})
        outcomes.append({"outcome": "queued", "wake_key": key, "event_id": event["event_id"]})
    return {"batch_count": len(rows[:limit]), "queued": accepted, "outcomes": outcomes,
            "truncated": len(rows) > limit}


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"version": 1, "receipts": {}, "outbox": {}}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntakeError("durable state is unreadable; refusing to overwrite") from exc
    if not isinstance(state, dict) or state.get("version") != 1 or not isinstance(state.get("receipts"), dict) or not isinstance(state.get("outbox"), dict):
        raise IntakeError("durable state has an unsupported or invalid shape")
    return state


def _atomic_write(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(_canonical(state) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
        # Best effort directory durability on platforms that permit opening dirs.
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)


def persist(batch: dict[str, Any], state_path: Path, *, preview: bool = False) -> dict[str, Any]:
    """Atomically add unseen queued events and durable receipt records."""
    state = _load_state(state_path)
    result = {**batch, "persisted": 0, "already_received": 0, "preview": preview}
    if preview:
        return result
    for item in batch["queued"]:
        key = item["wake_key"]
        if key in state["receipts"]:
            result["already_received"] += 1
            continue
        state["receipts"][key] = {"event": item["event"], "state": "pending"}
        state["outbox"][key] = {"event": item["event"], "state": "pending"}
        result["persisted"] += 1
    _atomic_write(state_path, state)
    return result


def acknowledge(state_path: Path, key: str, *, confirmed: bool) -> None:
    """Mark delivered only after an external sender has confirmed acceptance."""
    if confirmed is not True:
        raise IntakeError("acknowledgment requires explicit confirmed=True")
    state = _load_state(state_path)
    if key not in state["outbox"]:
        raise IntakeError("wake key is not present in the durable outbox")
    state["outbox"].pop(key)
    state["receipts"][key]["state"] = "acknowledged"
    _atomic_write(state_path, state)


def _read(path: Path) -> Any:
    if path.stat().st_size > MAX_BYTES:
        raise IntakeError(f"input exceeds {MAX_BYTES} bytes")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntakeError("input must be valid UTF-8 JSON") from exc


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="offline AO/GitHub JSON snapshot or event export")
    parser.add_argument("--state", type=Path, required=True, help="local durable receipt/outbox JSON file")
    parser.add_argument("--project", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--session", required=True)
    parser.add_argument("--work-epoch", required=True,
                        help="attempt epoch; for OPT-LEDGER exports, pass its claim ID (combined with ledger identity)")
    parser.add_argument("--head", required=True, help="expected exact full head SHA")
    parser.add_argument("--pr", help="PR identity when adapting an OPT-LEDGER export")
    parser.add_argument("--limit", type=int, default=100, help=f"maximum events for this --once batch (1..{MAX_EVENTS})")
    parser.add_argument("--once", action="store_true", help="process exactly one bounded offline batch")
    parser.add_argument("--preview", action="store_true", help="show outcomes without changing durable state")
    parser.epilog = ("Manual reversible pilot: use a dedicated local --state path, run --preview first, and stop by "
                     "making no further --once calls; discard that pilot by removing its state file after review. "
                     "Use a single local writer for a state file. No network send or daemon is implemented. Persisted events remain pending until a separate sender "
                     "confirms receipt and calls acknowledge(). Exactly-once delivery cannot be guaranteed across a "
                     "sender crash after remote acceptance but before local acknowledgment; use receiver-side idempotency.")
    args = parser.parse_args(argv)
    if not args.once:
        parser.error("--once is required; background operation is unsupported")
    try:
        payload = _read(args.input)
        batch = collect(payload, project=args.project, task=args.task, session=args.session,
                        work_epoch=args.work_epoch, head_sha=args.head, limit=args.limit, pr=args.pr)
        result = persist(batch, args.state, preview=args.preview)
    except (IntakeError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
