"""Build and validate pinned, evidence-linked repository architecture audits.

This tool inventories Git blobs without executing project code. Semantic review
and edge classification remain human-authored; a generated graph never changes
acceptance status.

Commands:
  python tools/verification/repository_architecture_audit.py inventory --revision <sha> --output <dir>
  python tools/verification/repository_architecture_audit.py check --revision <sha> --inventory <jsonl>
  python tools/verification/repository_architecture_audit.py graph --revision <sha> --inventory <jsonl> --edges <jsonl> --output <json>
  python tools/verification/repository_architecture_audit.py normalize --revision <sha> --inventory <jsonl> --reports-dir <dir> [--prerequisite-projection <json>] --output <normalized.json>
  python tools/verification/repository_architecture_audit.py reports --revision <sha> --inventory <jsonl> --normalized-input <normalized.json> --output <report.json>
  python tools/verification/repository_architecture_audit.py drift --revision <later-sha> --inventory <base-inventory.jsonl> --output <drift.json>
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import subprocess
import sys
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


GRAPH_ID = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,127}|#\d{1,6})\Z")
EDGE_TYPE = re.compile(r"[a-z][a-z0-9_.-]{0,63}\Z")
UNFINISHED_ID = re.compile(r"(?:MJ-(?:REQ|REF)-\d{3}(?:\.(?:F|S|A|L|D|N)\d{2})?|#\d{1,6})\Z")
REPORT_STATUSES = {"COMPLETE", "PARTIAL", "NOT_RUN"}
GRAPH_DOMAINS = {"architecture", "commercial_feature_prerequisites"}
FORWARD_PREREQUISITE_TYPES = {"hard_prerequisite", "prerequisite", "blocks"}
REVERSE_PREREQUISITE_TYPES = {"depends_on", "blocked_by"}


def _git(repo: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], input=input_bytes,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def classify(path: str) -> str:
    """Stable coarse subsystem labels; semantic ownership is recorded separately."""
    if path.startswith(("tests/",)):
        return "tests_and_fixtures"
    if path.startswith(("docs/evidence/", "docs/assets/", "docs/PROGRESS_CARD.svg")):
        return "evidence_generated_assets"
    if path.startswith("planning/"):
        return "planning_and_acceptance"
    if path.startswith(("apps/web/",)):
        return "web_frontend"
    if path.startswith(("tools/agent_dashboard/", "tools/mission_control/")) or path.startswith((
        "docs/AGENT_CONTROL_DASHBOARD", "docs/MISSION_CONTROL_"
    )):
        return "mission_control_dashboard"
    if path.startswith("tools/fleet_control/"):
        return "fleet_boundary"
    if path.startswith("services/discovery/") or path in {
        "docs/ADDING_COMPANY_SOURCE.md", "docs/ADDING_JOB_SOURCE.md"
    } or path.startswith("docs/sources/"):
        return "job_source_adapters"
    if path.startswith(("services/documents/", "services/tracking/")) or path == "docs/ADDING_APPLICATION_ADAPTER.md":
        return "application_documents_tracking"
    if path.startswith((".github/",)) or path in {
        ".dockerignore", ".env.example", ".gitattributes", ".gitignore", "alembic.ini",
        "compose.notifications.yml", "compose.yml", "infra/ci/verification.yml",
        "infra/compose.monitoring-recovery.yml", "infra/deploy/README.md",
        "infra/deploy/host_update.py", "infra/deploy/mjobs-cd.service", "infra/deploy/mjobs-cd.timer",
        "infra/deploy/windows/compose.micro.yml", "infra/deploy/windows/update_mjobs_micro.py",
        "infra/docker/Dockerfile", "pyproject.toml",
        ".devcontainer/codex-skills/afk-dev/agents/openai.yaml",
    }:
        return "deployment_configuration"
    if path == "requirements.lock":
        return "evidence_generated_assets"
    if path.startswith(("docs/",)):
        return "docs_specs_and_runbooks"
    if path.startswith(("tools/", "services/", "workers/", "cli/", "migrations/")):
        return "backend_cli_and_verification"
    return "root_and_other"


def _parse_tree(repo: Path, revision: str) -> list[dict[str, Any]]:
    raw = _git(repo, "ls-tree", "-rz", "--full-tree", revision)
    entries: list[dict[str, Any]] = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, path_bytes = record.split(b"\t", 1)
        mode, kind, oid = meta.decode("ascii").split(" ")
        if kind != "blob":
            raise ValueError(f"unsupported tree entry {kind} (mode {mode}) in blob inventory")
        path = path_bytes.decode("utf-8", "surrogateescape")
        entries.append({"path": path, "mode": mode, "oid": oid})
    entries.sort(key=lambda item: item["path"].encode("utf-8", "surrogateescape"))
    return entries


def build_inventory(repo: Path, revision: str) -> list[dict[str, Any]]:
    revision = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    entries = _parse_tree(repo, revision)
    if not entries:
        return []
    request = b"".join(f"{entry['oid']}\n".encode("ascii") for entry in entries)
    batch = _git(repo, "cat-file", "--batch", input_bytes=request)
    cursor = 0
    rows = []
    for entry in entries:
        newline = batch.index(b"\n", cursor)
        header = batch[cursor:newline].decode("ascii").split()
        if len(header) != 3 or header[1] != "blob":
            raise RuntimeError(f"unexpected cat-file response for {entry['path']}")
        size = int(header[2])
        start, end = newline + 1, newline + 1 + size
        data = batch[start:end]
        if len(data) != size or batch[end:end + 1] != b"\n":
            raise RuntimeError(f"truncated cat-file response for {entry['path']}")
        cursor = end + 1
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            line_count, read_status = None, "BINARY_BYTES_HASHED_ONLY"
        else:
            # Use the same byte boundaries as the evidence hashes in _line_bytes.
            line_count = len(data.splitlines())
            read_status = "BYTES_READ_UTF8_NOT_SEMANTICALLY_REVIEWED"
        if entry["mode"] == "120000":
            read_status = "SYMLINK_TARGET_BYTES_READ_NOT_SEMANTICALLY_REVIEWED"
        elif data.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
            read_status = "LFS_POINTER_BYTES_READ_PAYLOAD_NOT_INSPECTED"
        rows.append({
            "path": entry["path"], "mode": entry["mode"], "object_id": entry["oid"],
            "object_type": "blob", "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": size, "encoding": "UTF-8" if line_count is not None else None,
            "line_count": line_count, "binary": line_count is None,
            "category": classify(entry["path"]), "read_status": read_status,
        })
    return rows


def write_inventory(rows: list[dict[str, Any]], revision: str, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "inventory.jsonl").write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows),
        encoding="utf-8",
    )
    with (output_dir / "inventory.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=(
            "path", "mode", "object_id", "object_type", "sha256", "size_bytes",
            "encoding", "line_count", "binary", "category", "read_status",
        ))
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    counts: dict[str, int] = defaultdict(int)
    statuses: dict[str, int] = defaultdict(int)
    for row in rows:
        counts[row["category"]] += 1
        statuses[row["read_status"]] += 1
    summary = {
        "pinned_revision": revision, "tracked_file_count": len(rows),
        "blob_count": len({row["object_id"] for row in rows}), "submodule_count": 0,
        "counts_by_category": dict(sorted(counts.items())),
        "read_status_counts": dict(sorted(statuses.items())),
        "semantically_reviewed_by_inventory": 0,
        "note": "Inventory records bytes and line counts only; it is not semantic review or acceptance evidence.",
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes()
    if len(raw) > 32 * 1024 * 1024:
        raise ValueError(f"JSONL input exceeds 32 MiB: {path.name}")
    return [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]


def verify_inventory_pin(repo: Path, revision: str, inventory_path: Path) -> None:
    """Require the sidecar manifest to name the requested historical revision."""
    summary_path = inventory_path.parent / "summary.json"
    if not summary_path.is_file():
        raise ValueError(f"inventory revision manifest missing: {summary_path}")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    requested = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    pinned = summary.get("pinned_revision", summary.get("revision"))
    if pinned != requested:
        raise ValueError(f"inventory revision mismatch: expected {requested}, recorded {pinned}")


def load_pinned_inventory(repo: Path, revision: str, inventory_path: Path) -> list[dict[str, Any]]:
    """Fail closed unless both the revision manifest and every inventory row match Git."""
    verify_inventory_pin(repo, revision, inventory_path)
    expected = read_jsonl(inventory_path)
    actual = build_inventory(repo, revision)
    if expected != actual:
        raise ValueError("inventory rows do not exactly match pinned Git blobs")
    return expected


def check_inventory(repo: Path, revision: str, inventory_path: Path) -> dict[str, Any]:
    expected = read_jsonl(inventory_path)
    current = build_inventory(repo, revision)
    stale = []
    try:
        verify_inventory_pin(repo, revision, inventory_path)
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
        stale.append("revision_manifest_mismatch_or_missing")
    if expected != current:
        stale.append("tracked_file_bytes_or_metadata_mismatch")
    return {"current": not stale, "stale_reasons": stale, "tracked_files": len(current)}


def compare_inventory_revisions(
    repo: Path, base_revision: str, base_rows: list[dict[str, Any]], current_revision: str,
) -> dict[str, Any]:
    """Report exact path/blob deltas; retain evidence only for unchanged raw bytes."""
    base = _git(repo, "rev-parse", "--verify", f"{base_revision}^{{commit}}").decode().strip()
    current = _git(repo, "rev-parse", "--verify", f"{current_revision}^{{commit}}").decode().strip()
    current_rows = build_inventory(repo, current)
    old = {row["path"]: row for row in base_rows}
    new = {row["path"]: row for row in current_rows}
    added = [
        {"path": path, "new_object_id": new[path]["object_id"], "new_sha256": new[path]["sha256"],
         "new_mode": new[path]["mode"], "review_status": "NOT_READ"}
        for path in sorted(new.keys() - old.keys())
    ]
    deleted = [
        {"path": path, "old_object_id": old[path]["object_id"], "old_sha256": old[path]["sha256"],
         "old_mode": old[path]["mode"], "review_status": "HISTORICAL_ONLY"}
        for path in sorted(old.keys() - new.keys())
    ]
    changed = []
    unchanged = 0
    for path in sorted(old.keys() & new.keys()):
        before, after = old[path], new[path]
        if before["sha256"] == after["sha256"] and before["mode"] == after["mode"]:
            unchanged += 1
            continue
        changed.append({
            "path": path, "old_object_id": before["object_id"], "new_object_id": after["object_id"],
            "old_sha256": before["sha256"], "new_sha256": after["sha256"],
            "old_mode": before["mode"], "new_mode": after["mode"],
            "review_status": "STALE_NOT_RECONCILED",
        })
    return {
        "base_revision": base, "comparison_revision": current,
        "base_tracked_files": len(old), "comparison_tracked_files": len(new),
        "unchanged_blob_and_mode_paths": unchanged,
        "added_count": len(added), "deleted_count": len(deleted), "changed_count": len(changed),
        "review_effect": {
            "unchanged": "pinned exact-byte evidence retained for the base file only",
            "added": "NOT_READ until semantically inspected at the comparison revision",
            "changed": "STALE_NOT_RECONCILED until affected ranges are reread at comparison revision",
            "deleted": "HISTORICAL_ONLY; no current path exists to inspect",
        },
        "added": added, "deleted": deleted, "changed": changed,
        "note": "This is inventory drift, not semantic re-review or acceptance validation.",
    }


def _line_bytes(repo: Path, revision: str, row: dict[str, Any]) -> list[bytes]:
    data = _git(repo, "show", f"{revision}:{row['path']}")
    return data.splitlines(keepends=True)


def validate_edges(
    repo: Path, revision: str, inventory: list[dict[str, Any]], edges: Iterable[dict[str, Any]],
    line_cache: dict[str, list[bytes]] | None = None,
) -> dict[str, Any]:
    by_path = {row["path"]: row for row in inventory}
    if line_cache is None:
        line_cache = {}
    normalized = []
    for number, edge in enumerate(edges, start=1):
        if not isinstance(edge, dict):
            raise ValueError(f"edge {number} must be an object")
        required = {"source", "target", "type", "evidence"}
        missing = required - edge.keys()
        if missing:
            raise ValueError(f"edge {number} missing fields: {sorted(missing)}")
        ev = edge["evidence"]
        if not isinstance(ev, dict):
            raise ValueError(f"edge {number} evidence must be an object")
        evidence_path = ev.get("path")
        if not isinstance(evidence_path, str):
            raise ValueError(f"edge {number} evidence path must be a string")
        row = by_path.get(evidence_path)
        if row is None:
            raise ValueError(f"edge {number} evidence path not in inventory")
        if ev.get("file_sha256") != row["sha256"]:
            raise ValueError(f"edge {number} evidence file hash is stale")
        start, end = ev.get("start_line"), ev.get("end_line")
        if type(start) is not int or type(end) is not int or start < 1 or end < start:
            raise ValueError(f"edge {number} has invalid line range")
        if row["path"] not in line_cache:
            line_cache[row["path"]] = _line_bytes(repo, revision, row)
        lines = line_cache[row["path"]]
        if end > len(lines) or ev.get("range_sha256") != hashlib.sha256(b"".join(lines[start - 1:end])).hexdigest():
            raise ValueError(f"edge {number} evidence line range is stale or out of bounds")
        normalized.append(edge)
    return summarize_graph(normalized)


def _validate_evidence(
    repo: Path, revision: str, inventory_by_path: dict[str, dict[str, Any]],
    evidence: dict[str, Any], line_cache: dict[str, list[bytes]] | None = None,
) -> None:
    if not isinstance(evidence, dict):
        raise ValueError("evidence reference must be an object")
    evidence_path = evidence.get("path")
    if not isinstance(evidence_path, str):
        raise ValueError("evidence path must be a string")
    row = inventory_by_path.get(evidence_path)
    if row is None:
        raise ValueError("evidence path is not in the pinned inventory")
    if evidence.get("file_sha256") != row["sha256"]:
        raise ValueError(f"stale whole-file hash: {evidence.get('path')}")
    start, end = evidence.get("start_line"), evidence.get("end_line")
    if type(start) is not int or type(end) is not int or start < 1 or end < start:
        raise ValueError(f"invalid evidence line range: {evidence.get('path')}")
    if line_cache is None:
        line_cache = {}
    if row["path"] not in line_cache:
        line_cache[row["path"]] = _line_bytes(repo, revision, row)
    lines = line_cache[row["path"]]
    if end > len(lines) or evidence.get("range_sha256") != hashlib.sha256(b"".join(lines[start - 1:end])).hexdigest():
        raise ValueError(f"stale or out-of-bounds evidence range: {evidence.get('path')}:{start}-{end}")


def _reader_scope(repo: Path, report: dict[str, Any]) -> set[str] | None:
    """Resolve a declared assignment once, preserving the distinction between absent and empty."""
    scope = report.get("scope", {})
    report_id = report.get("audit_id")
    if not isinstance(scope, dict):
        raise ValueError(f"invalid report scope: {report_id}")
    fields = [key for key in ("paths", "path_list", "path_list_file", "path_list_filename") if key in scope]
    if not fields:
        return None
    if len(fields) != 1:
        raise ValueError(f"ambiguous reader scope: {report_id}")
    value = scope[fields[0]]
    if fields[0] == "paths":
        if not isinstance(value, list) or any(not isinstance(path, str) for path in value):
            raise ValueError(f"invalid inline path scope: {report_id}")
        paths = set(value)
    else:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"invalid reader path list: {report_id}")
        path_list = (repo / value).resolve()
        if not path_list.is_relative_to(repo.resolve()):
            raise ValueError(f"reader path list escapes repository: {report_id}")
        if not path_list.is_file():
            raise ValueError(f"reader path list missing: {report_id}")
        paths = {line.strip() for line in path_list.read_text(encoding="utf-8").splitlines() if line.strip()}
    included_count = scope.get("included_count", scope.get("included_path_count"))
    if type(included_count) is not int or included_count != len(paths):
        raise ValueError(f"reader scope count mismatch: {report_id}")
    return paths


def validate_reader_reports(
    repo: Path, revision: str, inventory: list[dict[str, Any]], reports: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Validate pinned reader coverage and produce a descriptive combined graph."""
    resolved = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    by_path = {row["path"]: row for row in inventory}
    edges_by_domain: dict[str, list[dict[str, Any]]] = defaultdict(list)
    nodes_by_domain: dict[str, set[str]] = defaultdict(set)
    unfinished_by_domain: dict[str, set[str]] = defaultdict(set)
    status_by_path: dict[str, str] = {}
    evidence_cache: dict[str, list[bytes]] = {}
    range_count = 0
    seen_reports = set()
    report_results = []
    status_aliases = {
        "COMPLETE": "COMPLETE", "FULL": "COMPLETE", "FULL_SEMANTIC_REVIEW": "COMPLETE",
        "FULL_SEMANTIC_REVIEWED": "COMPLETE", "COMPLETE_FILE_REVIEW": "COMPLETE",
        "FULL_FILE_READ": "COMPLETE", "FULL_READ": "COMPLETE",
        "PARTIAL": "PARTIAL", "PARTIAL_RANGES": "PARTIAL", "PARTIAL_FILE_RANGES": "PARTIAL",
        "PARTIAL_READ": "PARTIAL",
        "STRUCTURAL_AND_SEMANTIC_FIELDS_REVIEWED": "PARTIAL",
        "STRUCTURE_REVIEWED_HISTORICAL_ENTRIES_UNVERIFIED": "PARTIAL",
        "SEMANTICALLY_REVIEWED_BY_SECTION_SUMMARY": "PARTIAL",
        "NOT_READ": "NOT_READ", "NOT_REVIEWED": "NOT_READ", "INVENTORY_ONLY": "NOT_READ",
        "BINARY_HASHED_ONLY": "NOT_READ",
    }


    for report in reports:
        if not isinstance(report, dict):
            raise ValueError("reader report must be a JSON object")
        report_id = report.get("audit_id")
        if not isinstance(report_id, str) or not report_id or report_id in seen_reports:
            raise ValueError("missing or duplicate audit_id")
        if not GRAPH_ID.fullmatch(report_id):
            raise ValueError("invalid audit_id")
        seen_reports.add(report_id)
        if report.get("pinned_revision") != resolved:
            raise ValueError(f"report revision mismatch: {report_id}")
        graph_domain = report.get("graph_domain", "architecture")
        if not isinstance(graph_domain, str) or graph_domain not in GRAPH_DOMAINS:
            raise ValueError(f"invalid graph domain: {report_id}")
        report_status = report.get("status")
        if not isinstance(report_status, str) or report_status not in REPORT_STATUSES:
            raise ValueError(f"invalid report status: {report_id}")
        assigned = _reader_scope(repo, report)
        scope_declared = assigned is not None
        expected_scope = assigned if assigned is not None else set()
        file_reviews = report.get("file_reviews")
        if not isinstance(file_reviews, list):
            raise ValueError(f"file_reviews missing: {report_id}")
        local_seen = set()
        full_count = partial_count = not_read_count = 0
        for review in file_reviews:
            if not isinstance(review, dict):
                raise ValueError(f"invalid file review in {report_id}")
            path = review.get("path")
            if not isinstance(path, str):
                raise ValueError(f"invalid file review path in {report_id}")
            row = by_path.get(path)
            if row is None or path in local_seen:
                raise ValueError(f"unknown or duplicate reviewed path in {report_id}: {path}")
            if scope_declared and path not in expected_scope:
                raise ValueError(f"reviewed path is outside assigned scope in {report_id}: {path}")
            local_seen.add(path)
            if review.get("file_sha256") != row["sha256"]:
                raise ValueError(f"whole-file hash mismatch in {report_id}: {path}")
            raw_status = review.get("review_status")
            status = status_aliases.get(raw_status) if isinstance(raw_status, str) else None
            ranges = review.get("ranges")
            if status not in {"COMPLETE", "PARTIAL", "NOT_READ"} or not isinstance(ranges, list):
                raise ValueError(f"invalid review status/ranges in {report_id}: {path}")
            if status != "NOT_READ" and row.get("read_status") != "BYTES_READ_UTF8_NOT_SEMANTICALLY_REVIEWED":
                raise ValueError(f"non-text or pointer blob cannot claim semantic review: {path}")
            normalized_ranges = []
            for evidence_range in ranges:
                if not isinstance(evidence_range, dict):
                    raise ValueError(f"invalid evidence range in {report_id}: {path}")
                allowed_range_fields = {"start_line", "end_line", "range_sha256", "path", "file_sha256"}
                if (not {"start_line", "end_line", "range_sha256"}.issubset(evidence_range)
                        or set(evidence_range) - allowed_range_fields
                        or evidence_range.get("path", path) != path
                        or evidence_range.get("file_sha256", review["file_sha256"]) != review["file_sha256"]):
                    raise ValueError(f"unexpected evidence range fields in {report_id}: {path}")
                evidence = {"path": path, "file_sha256": review["file_sha256"],
                            "start_line": evidence_range["start_line"],
                            "end_line": evidence_range["end_line"],
                            "range_sha256": evidence_range["range_sha256"]}
                _validate_evidence(repo, resolved, by_path, evidence, evidence_cache)
                normalized_ranges.append((evidence_range["start_line"], evidence_range["end_line"]))
                range_count += 1
            normalized_ranges.sort()
            for previous, current in zip(normalized_ranges, normalized_ranges[1:]):
                if current[0] <= previous[1]:
                    raise ValueError(f"overlapping review ranges in {report_id}: {path}")
            if status == "COMPLETE":
                line_count = row.get("line_count")
                covered = [line for start, end in normalized_ranges for line in range(start, end + 1)]
                if line_count is None or covered != list(range(1, line_count + 1)):
                    raise ValueError(f"COMPLETE review lacks full line coverage: {report_id}:{path}")
                full_count += 1
            elif status == "PARTIAL":
                if not normalized_ranges:
                    raise ValueError(f"PARTIAL review lacks cited ranges: {report_id}:{path}")
                partial_count += 1
            else:
                if normalized_ranges:
                    raise ValueError(f"NOT_READ review claims inspected ranges: {report_id}:{path}")
                not_read_count += 1
            previous_status = status_by_path.get(path)
            if previous_status is not None and previous_status != status:
                raise ValueError(f"conflicting cross-report status for {path}: {previous_status}/{status}")
            status_by_path[path] = status
        for missing_path in expected_scope - local_seen:
            if missing_path not in by_path:
                raise ValueError(f"assigned path missing from inventory in {report_id}: {missing_path}")
            previous_status = status_by_path.get(missing_path)
            if previous_status is not None and previous_status != "NOT_READ":
                raise ValueError(f"conflicting omitted scope status for {missing_path}")
            status_by_path[missing_path] = "NOT_READ"
        supplemental_reviews = report.get("supplemental_file_reviews", [])
        if not isinstance(supplemental_reviews, list):
            raise ValueError(f"invalid supplemental file reviews: {report_id}")
        supplemental_seen = set()
        for review in supplemental_reviews:
            if not isinstance(review, dict):
                raise ValueError(f"invalid supplemental file review in {report_id}")
            path = review.get("path")
            if not isinstance(path, str):
                raise ValueError(f"invalid supplemental path in {report_id}")
            row = by_path.get(path)
            if row is None or path in local_seen or path in supplemental_seen:
                raise ValueError(f"unknown or duplicate supplemental path in {report_id}: {path}")
            if scope_declared and path in expected_scope:
                raise ValueError(f"supplemental path is already in assigned scope: {report_id}:{path}")
            supplemental_seen.add(path)
            if review.get("file_sha256") != row["sha256"]:
                raise ValueError(f"supplemental whole-file hash mismatch in {report_id}: {path}")
            raw_status = review.get("review_status")
            status = status_aliases.get(raw_status) if isinstance(raw_status, str) else None
            ranges = review.get("ranges")
            if status not in {"COMPLETE", "PARTIAL", "NOT_READ"} or not isinstance(ranges, list):
                raise ValueError(f"invalid supplemental status/ranges in {report_id}: {path}")
            if status != "NOT_READ" and row.get("read_status") != "BYTES_READ_UTF8_NOT_SEMANTICALLY_REVIEWED":
                raise ValueError(f"supplemental non-text blob cannot claim semantic review: {path}")
            intervals = []
            for evidence_range in ranges:
                allowed_range_fields = {"start_line", "end_line", "range_sha256", "path", "file_sha256"}
                if (not isinstance(evidence_range, dict)
                        or not {"start_line", "end_line", "range_sha256"}.issubset(evidence_range)
                        or set(evidence_range) - allowed_range_fields
                        or evidence_range.get("path", path) != path
                        or evidence_range.get("file_sha256", review["file_sha256"]) != review["file_sha256"]):
                    raise ValueError(f"invalid supplemental evidence range in {report_id}: {path}")
                _validate_evidence(repo, resolved, by_path, {
                    "path": path, "file_sha256": review["file_sha256"],
                    "start_line": evidence_range["start_line"],
                    "end_line": evidence_range["end_line"],
                    "range_sha256": evidence_range["range_sha256"],
                }, evidence_cache)
                intervals.append((evidence_range["start_line"], evidence_range["end_line"]))
            intervals.sort()
            if any(current[0] <= previous[1] for previous, current in zip(intervals, intervals[1:])):
                raise ValueError(f"overlapping supplemental ranges in {report_id}: {path}")
            line_count = row.get("line_count")
            covered = [line for start, end in intervals for line in range(start, end + 1)]
            if status == "COMPLETE" and (line_count is None or covered != list(range(1, line_count + 1))):
                raise ValueError(f"supplemental COMPLETE review lacks full line coverage: {report_id}:{path}")
            if status == "PARTIAL" and not intervals:
                raise ValueError(f"supplemental PARTIAL review lacks ranges: {report_id}:{path}")
            if status == "NOT_READ" and intervals:
                raise ValueError(f"supplemental NOT_READ review claims ranges: {report_id}:{path}")
        unresolved = report.get("unfinished_ids", [])
        if not isinstance(unresolved, list) or len(unresolved) > 1000:
            raise ValueError(f"invalid unfinished ID list: {report_id}")
        for item in unresolved:
            if not isinstance(item, str) or not UNFINISHED_ID.fullmatch(item):
                raise ValueError(f"unsafe unfinished ID in {report_id}")
            unfinished_by_domain[graph_domain].add(item)
        nodes = report.get("nodes", [])
        if not isinstance(nodes, list):
            raise ValueError(f"invalid graph nodes in {report_id}")
        for node in nodes:
            if not isinstance(node, dict) or not isinstance(node.get("id"), str) or not GRAPH_ID.fullmatch(node["id"]):
                raise ValueError(f"unsafe graph node in {report_id}")
            nodes_by_domain[graph_domain].add(node["id"])
            if not isinstance(node.get("evidence", []), list):
                raise ValueError(f"invalid graph node evidence in {report_id}")
            for evidence in node.get("evidence", []):
                _validate_evidence(repo, resolved, by_path, evidence, evidence_cache)
        edges = report.get("edges", [])
        if not isinstance(edges, list):
            raise ValueError(f"invalid graph edges in {report_id}")
        for edge in edges:
            if not isinstance(edge, dict):
                raise ValueError(f"invalid edge in {report_id}")
            for field in ("source", "target"):
                if not isinstance(edge.get(field), str) or not GRAPH_ID.fullmatch(edge[field]):
                    raise ValueError(f"unsafe edge {field} in {report_id}")
            if not isinstance(edge.get("type"), str) or not EDGE_TYPE.fullmatch(edge["type"]):
                raise ValueError(f"unsafe edge type in {report_id}")
            _validate_evidence(repo, resolved, by_path, edge.get("evidence", {}), evidence_cache)
        edges_by_domain[graph_domain].extend(edges)
        report_results.append({
            "audit_id": report_id, "status": report.get("status"),
            "graph_domain": graph_domain,
            "assigned_paths": len(expected_scope) if scope_declared else len(file_reviews),
            "explicit_file_reviews": len(file_reviews),
            "complete": full_count, "partial": partial_count,
            "not_read": not_read_count + len(expected_scope - local_seen),
            "supplemental_file_reviews": len(supplemental_reviews),
            "nodes": len(report.get("nodes", [])), "edges": len(edges),
        })
    # Keep source architecture flow separate from declared acceptance prerequisites.
    graph_domains = {}
    for domain in sorted(set(edges_by_domain) | set(nodes_by_domain) | set(unfinished_by_domain)):
        edges = edges_by_domain[domain]
        graph_domains[domain] = {
            "graph": summarize_graph(edges, nodes_by_domain[domain]),
            "unfinished_requirement_impact": summarize_unfinished_impact(edges, unfinished_by_domain[domain]),
        }
    graph = graph_domains.get("architecture", {
        "graph": summarize_graph([]),
        "unfinished_requirement_impact": summarize_unfinished_impact([], set()),
    })
    counts = {status: 0 for status in ("COMPLETE", "PARTIAL", "NOT_READ")}
    for status in status_by_path.values():
        counts[status] += 1
    all_paths = set(by_path)
    unassigned = all_paths - set(status_by_path)
    return {
        "revision": resolved,
        "reports": sorted(report_results, key=lambda item: item["audit_id"]),
        "semantic_file_coverage": {
            "inventory_files": len(by_path),
            "unique_listed_files": len(status_by_path),
            "unique_unassigned_files": len(unassigned),
            "complete_files": counts["COMPLETE"],
            "partial_files": counts["PARTIAL"],
            "not_read_files": counts["NOT_READ"],
            "unique_files_not_complete": len(by_path) - counts["COMPLETE"],
            "range_count": range_count,
            "all_tracked_text_files_semantically_complete": (
                all(path in status_by_path for path in by_path)
                and all(status_by_path.get(row["path"]) == "COMPLETE" for row in inventory
                        if row.get("read_status") == "BYTES_READ_UTF8_NOT_SEMANTICALLY_REVIEWED")
            ),
            "note": "Hash inventory is not semantic review. Partial/unread/unassigned files remain unverified; no acceptance is changed.",
        },
        "graph": graph["graph"],
        "unfinished_requirement_impact": graph["unfinished_requirement_impact"],
        "graph_domains": graph_domains,
    }


def _portable_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    return {key: evidence[key] for key in ("path", "file_sha256", "start_line", "end_line", "range_sha256")}


def normalize_reader_reports(
    repo: Path, revision: str, inventory: list[dict[str, Any]], reports: list[dict[str, Any]],
    prerequisite_projection: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate reader records, then retain only portable, non-narrative evidence fields."""
    resolved = _git(repo, "rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    # Freeze external assignments before validation so the exported paths are exactly those checked.
    frozen = []
    for report in reports:
        if not isinstance(report, dict):
            raise ValueError("reader report must be a JSON object")
        assigned = _reader_scope(repo, report)
        if assigned is not None:
            report = {**report, "scope": {"paths": sorted(assigned), "included_count": len(assigned)}}
        frozen.append(report)
    validate_reader_reports(repo, resolved, inventory, frozen)
    normalized = []
    for report in frozen:
        scope_paths = report.get("scope", {}).get("paths")
        if scope_paths is None:
            scope_paths = sorted(review["path"] for review in report["file_reviews"])
        out = {
            "audit_id": report["audit_id"], "pinned_revision": resolved, "status": report["status"],
            "scope": {"paths": scope_paths, "included_count": len(scope_paths)},
            "file_reviews": [], "nodes": [], "edges": [],
            "unfinished_ids": sorted(set(report.get("unfinished_ids", []))),
        }
        graph_domain = report.get("graph_domain", "architecture")
        if graph_domain != "architecture":
            if not isinstance(graph_domain, str) or graph_domain not in GRAPH_DOMAINS:
                raise ValueError("invalid graph domain")
            out["graph_domain"] = graph_domain
        for target, key in (("file_reviews", "file_reviews"), ("supplemental_file_reviews", "supplemental_file_reviews")):
            if target == "supplemental_file_reviews" and key not in report:
                continue
            out[target] = [{
                "path": review["path"], "file_sha256": review["file_sha256"],
                "review_status": review["review_status"],
                "ranges": [{field: item[field] for field in ("start_line", "end_line", "range_sha256")} for item in review["ranges"]],
            } for review in report.get(key, [])]
        out["nodes"] = [{
            "id": node["id"], "evidence": [_portable_evidence(item) for item in node.get("evidence", [])],
        } for node in report.get("nodes", [])]
        out["edges"] = [{
            "source": edge["source"], "target": edge["target"], "type": edge["type"],
            "evidence": _portable_evidence(edge["evidence"]),
        } for edge in report.get("edges", [])]
        normalized.append(out)
    if prerequisite_projection is not None:
        normalized.append(prerequisite_projection_as_report(repo, resolved, inventory, prerequisite_projection))
    validate_reader_reports(repo, resolved, inventory, normalized)
    return {
        "schema_version": 1, "pinned_revision": resolved,
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "semantic_read_timestamps": "NOT_RECORDED unless explicitly evidenced in a reader report; generation time is not read time.",
        "reports": sorted(normalized, key=lambda item: item["audit_id"]),
        "note": "Sanitized normalized evidence for deterministic coverage and graph regeneration. Hash/range validation does not prove semantic reading or historical runtime claims; no acceptance is changed.",
    }


def prerequisite_projection_as_report(
    repo: Path, revision: str, inventory: list[dict[str, Any]], projection: dict[str, Any],
) -> dict[str, Any]:
    """Convert the explicitly bounded additive-feature matrix projection to graph input."""
    if not isinstance(projection, dict) or projection.get("pinned_revision") != revision:
        raise ValueError("prerequisite projection revision mismatch")
    scope = projection.get("scope")
    features = projection.get("features")
    prerequisites = projection.get("prerequisite_nodes")
    source_edges = projection.get("edges")
    if (not isinstance(scope, dict) or not isinstance(features, list) or not isinstance(prerequisites, list)
            or not isinstance(source_edges, list) or scope.get("distinct_feature_count") != len(features)
            or scope.get("direct_prerequisite_edge_count") != len(source_edges)):
        raise ValueError("invalid prerequisite projection scope")
    feature_ids = {item.get("id") for item in features if isinstance(item, dict)}
    declared_feature_ids = scope.get("feature_ids")
    if (not isinstance(declared_feature_ids, list) or any(not isinstance(item, str) for item in declared_feature_ids)
            or len(feature_ids) != len(features) or feature_ids != set(declared_feature_ids)):
        raise ValueError("prerequisite projection feature IDs mismatch")
    node_records = features + prerequisites
    nodes = []
    unfinished = set()
    for item in node_records:
        if not isinstance(item, dict):
            raise ValueError("invalid prerequisite projection node")
        node_id, status, evidence = item.get("id"), item.get("status"), item.get("evidence")
        if not isinstance(node_id, str) or not UNFINISHED_ID.fullmatch(node_id):
            raise ValueError("unsafe prerequisite projection node ID")
        if not isinstance(status, str) or status not in {"PASS", "PARTIAL", "NOT_RUN"}:
            raise ValueError("invalid prerequisite projection status")
        _validate_evidence(repo, revision, {row["path"]: row for row in inventory}, evidence)
        nodes.append({"id": node_id, "evidence": [_portable_evidence(evidence)]})
        if status != "PASS":
            unfinished.add(node_id)
    node_ids = {node["id"] for node in nodes}
    edges = []
    for edge in source_edges:
        if (not isinstance(edge, dict) or edge.get("relationship_type") != "prerequisite"
                or edge.get("confidence") != "DECLARED_IN_ACCEPTANCE_MATRIX"):
            raise ValueError("invalid prerequisite projection relationship")
        source, target, evidence = edge.get("prerequisite_id"), edge.get("dependent_feature_id"), edge.get("evidence")
        if (not isinstance(source, str) or not isinstance(target, str)
                or source not in node_ids or target not in feature_ids):
            raise ValueError("prerequisite projection edge endpoint missing")
        _validate_evidence(repo, revision, {row["path"]: row for row in inventory}, evidence)
        edges.append({"source": source, "target": target, "type": "prerequisite", "evidence": _portable_evidence(evidence)})
    report = {
        "audit_id": "commercial-feature-prerequisite-projection",
        "pinned_revision": revision, "status": "COMPLETE", "graph_domain": "commercial_feature_prerequisites",
        "scope": {"paths": [], "included_count": 0}, "file_reviews": [],
        "nodes": nodes, "edges": edges, "unfinished_ids": sorted(unfinished),
    }
    validate_reader_reports(repo, revision, inventory, [report])
    return report


def summarize_graph(edges: list[dict[str, Any]], extra_nodes: Iterable[str] = ()) -> dict[str, Any]:
    nodes = set()
    for node in extra_nodes:
        if not isinstance(node, str) or not GRAPH_ID.fullmatch(node):
            raise ValueError("unsafe graph node identifier")
        nodes.add(node)
    adjacency: dict[str, set[str]] = defaultdict(set)
    typed = defaultdict(int)
    for edge in edges:
        source, target = edge["source"], edge["target"]
        if (not isinstance(source, str) or not GRAPH_ID.fullmatch(source)
                or not isinstance(target, str) or not GRAPH_ID.fullmatch(target)
                or not isinstance(edge.get("type"), str) or not EDGE_TYPE.fullmatch(edge["type"])):
            raise ValueError("unsafe graph identifier or edge type")
        nodes.update((source, target))
        adjacency[source].add(target)
        typed[edge["type"]] += 1
    # Tarjan strongly-connected components; edges are directed as authored.
    index = 0
    indices: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    components: list[list[str]] = []
    def visit(node: str) -> None:
        nonlocal index
        indices[node] = low[node] = index
        index += 1
        stack.append(node); on_stack.add(node)
        for child in sorted(adjacency[node]):
            if child not in indices:
                visit(child); low[node] = min(low[node], low[child])
            elif child in on_stack:
                low[node] = min(low[node], indices[child])
        if low[node] == indices[node]:
            component = []
            while True:
                child = stack.pop(); on_stack.remove(child); component.append(child)
                if child == node:
                    break
            if len(component) > 1 or node in adjacency[node]:
                components.append(sorted(component))
    for node in sorted(nodes):
        if node not in indices:
            visit(node)
    impacts = {}
    for node in sorted(nodes):
        seen, queue = set(), deque(adjacency[node])
        while queue:
            nxt = queue.popleft()
            if nxt not in seen:
                seen.add(nxt); queue.extend(adjacency[nxt])
        impacts[node] = len(seen - {node})
    return {
        "nodes": sorted(nodes), "edges": len(edges),
        "edge_counts_by_type": dict(sorted(typed.items())),
        "strongly_connected_components": sorted(components),
        "unique_reachable_nodes": impacts,
        "note": "Graph is descriptive; edges require source evidence and do not infer acceptance or priority.",
    }


def summarize_unfinished_impact(edges: list[dict[str, Any]], unfinished_ids: set[str]) -> dict[str, Any]:
    """Count distinct unfinished requirement nodes reached only via explicit hard-prerequisite edge types."""
    if not unfinished_ids:
        return {"status": "NOT_ESTABLISHED", "unfinished_ids": 0, "impact_by_prerequisite": {}}
    adjacency: dict[str, set[str]] = defaultdict(set)
    for edge in edges:
        if edge.get("type") in FORWARD_PREREQUISITE_TYPES:
            source, target = edge["source"], edge["target"]
            if source in unfinished_ids and target in unfinished_ids:
                adjacency[source].add(target)
        elif edge.get("type") in REVERSE_PREREQUISITE_TYPES:
            dependent, prerequisite = edge["source"], edge["target"]
            if prerequisite in unfinished_ids and dependent in unfinished_ids:
                adjacency[prerequisite].add(dependent)
    impacts = {}
    for source in sorted(unfinished_ids):
        seen, queue = set(), deque(adjacency[source])
        while queue:
            target = queue.popleft()
            if target not in seen:
                seen.add(target)
                queue.extend(adjacency[target])
        impacts[source] = len((seen & unfinished_ids) - {source})
    return {"status": "EVIDENCED_EDGE_IMPACT_ONLY", "unfinished_ids": len(unfinished_ids), "impact_by_prerequisite": impacts}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inventory", "check", "graph", "reports", "normalize", "drift"))
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--inventory", type=Path)
    parser.add_argument("--edges", type=Path)
    parser.add_argument("--reports-dir", type=Path)
    parser.add_argument("--normalized-input", type=Path)
    parser.add_argument("--prerequisite-projection", type=Path)
    args = parser.parse_args(argv)
    try:
        resolved = _git(args.repo, "rev-parse", "--verify", f"{args.revision}^{{commit}}").decode().strip()
        if args.command == "inventory":
            if args.output is None:
                parser.error("inventory requires --output")
            write_inventory(build_inventory(args.repo, resolved), resolved, args.output)
            print(f"wrote pinned inventory for {resolved}")
        elif args.command == "check":
            if args.inventory is None:
                parser.error("check requires --inventory")
            result = check_inventory(args.repo, resolved, args.inventory)
            print(json.dumps(result, sort_keys=True))
            return 0 if result["current"] else 1
        elif args.command == "drift":
            if args.inventory is None or args.output is None:
                parser.error("drift requires --inventory and --output")
            summary_path = args.inventory.parent / "summary.json"
            summary = json.loads(summary_path.read_text(encoding="utf-8"))
            base_revision = summary.get("pinned_revision", summary.get("revision"))
            if not isinstance(base_revision, str):
                raise ValueError("base inventory manifest has no pinned revision")
            base_inventory = load_pinned_inventory(args.repo, base_revision, args.inventory)
            result = compare_inventory_revisions(args.repo, base_revision, base_inventory, resolved)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            print(f"compared {result['base_tracked_files']} base paths to {result['comparison_tracked_files']} paths; changed={result['changed_count']} added={result['added_count']} deleted={result['deleted_count']}")
        elif args.command == "graph":
            if args.inventory is None or args.edges is None or args.output is None:
                parser.error("graph requires --inventory, --edges, and --output")
            inventory = load_pinned_inventory(args.repo, resolved, args.inventory)
            graph = validate_edges(args.repo, resolved, inventory, read_jsonl(args.edges))
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps({"revision": resolved, **graph}, indent=2) + "\n", encoding="utf-8")
            print(f"wrote evidence-validated graph: {graph['edges']} edges, {len(graph['nodes'])} nodes")
        elif args.command in {"reports", "normalize"}:
            if args.inventory is None or args.output is None:
                parser.error(f"{args.command} requires --inventory and --output")
            if args.command == "normalize" and args.reports_dir is None:
                parser.error("normalize requires --reports-dir")
            if args.command == "reports" and (args.reports_dir is None) == (args.normalized_input is None):
                parser.error("reports requires exactly one of --reports-dir or --normalized-input")
            inventory = load_pinned_inventory(args.repo, resolved, args.inventory)
            if args.normalized_input is not None:
                normalized = json.loads(args.normalized_input.read_text(encoding="utf-8"))
                if (not isinstance(normalized, dict) or normalized.get("schema_version") != 1
                        or normalized.get("pinned_revision") != resolved):
                    raise ValueError("normalized input schema or revision mismatch")
                reports = normalized.get("reports")
                if not isinstance(reports, list):
                    raise ValueError("normalized input reports must be a list")
            else:
                reports = []
                for path in sorted(args.reports_dir.glob("*.json")):
                    value = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(value, dict) and "audit_id" in value and "file_reviews" in value:
                        reports.append(value)
            if args.command == "normalize":
                projection = None
                if args.prerequisite_projection is not None:
                    projection = json.loads(args.prerequisite_projection.read_text(encoding="utf-8"))
                result = normalize_reader_reports(args.repo, resolved, inventory, reports, projection)
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                print(f"wrote {len(result['reports'])} sanitized normalized reader reports")
                return 0
            result = validate_reader_reports(args.repo, resolved, inventory, reports)
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
            coverage = result["semantic_file_coverage"]
            print(f"validated {len(reports)} reader reports; complete={coverage['complete_files']} partial={coverage['partial_files']} not_read={coverage['not_read_files']}")
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"audit error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
