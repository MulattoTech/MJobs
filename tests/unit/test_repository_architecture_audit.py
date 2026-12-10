from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from tools.verification import repository_architecture_audit as audit


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args], check=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    return result.stdout.strip()


def committed_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Architecture Audit Test")
    git(repo, "config", "user.email", "audit-test@example.invalid")
    (repo / "src").mkdir()
    (repo / "src" / "one.py").write_bytes(b"alpha\nbeta\n")
    (repo / "src" / "two.py").write_bytes(b"gamma\n")
    (repo / "src" / "image.bin").write_bytes(b"\x00\xff\x10")
    git(repo, "add", "src/one.py", "src/two.py", "src/image.bin")
    git(repo, "commit", "-qm", "fixture one")
    return repo, git(repo, "rev-parse", "HEAD")


def test_inventory_is_reproducible_and_detects_newer_tree(tmp_path: Path) -> None:
    repo, first = committed_repo(tmp_path)
    initial = audit.build_inventory(repo, first)
    again = audit.build_inventory(repo, first)
    assert initial == again
    one_row = next(row for row in initial if row["path"] == "src/one.py")
    assert one_row["sha256"] == hashlib.sha256(b"alpha\nbeta\n").hexdigest()
    assert one_row["line_count"] == 2
    output = tmp_path / "inventory"
    audit.write_inventory(initial, first, output)
    assert audit.check_inventory(repo, first, output / "inventory.jsonl")["current"]
    assert len(audit.load_pinned_inventory(repo, first, output / "inventory.jsonl")) == 3

    rows_path = output / "inventory.jsonl"
    original_rows = rows_path.read_text(encoding="utf-8")
    rows_path.write_text("\n".join(original_rows.splitlines()[:-1]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="inventory rows do not exactly match"):
        audit.load_pinned_inventory(repo, first, rows_path)
    rows_path.write_text(original_rows, encoding="utf-8")

    (repo / "src" / "one.py").write_bytes(b"alpha\nbeta\ngamma\n")
    git(repo, "add", "src/one.py")
    git(repo, "commit", "-qm", "fixture two")
    second = git(repo, "rev-parse", "HEAD")
    stale = audit.check_inventory(repo, second, output / "inventory.jsonl")
    assert stale["current"] is False
    assert stale["stale_reasons"] == [
        "revision_manifest_mismatch_or_missing", "tracked_file_bytes_or_metadata_mismatch",
    ]


def test_inventory_drift_names_changed_added_and_deleted_paths(tmp_path: Path) -> None:
    repo, base = committed_repo(tmp_path)
    rows = audit.build_inventory(repo, base)
    inventory_dir = tmp_path / "audit-inventory"
    audit.write_inventory(rows, base, inventory_dir)
    (repo / "src" / "one.py").write_bytes(b"changed\n")
    (repo / "src" / "two.py").unlink()
    (repo / "src" / "three.py").write_bytes(b"new\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "fixture drift")
    current = git(repo, "rev-parse", "HEAD")
    result = audit.compare_inventory_revisions(repo, base, rows, current)
    assert result["changed_count"] == 1
    assert result["added_count"] == 1
    assert result["deleted_count"] == 1
    assert result["unchanged_blob_and_mode_paths"] == 1
    assert result["changed"][0]["path"] == "src/one.py"
    assert result["changed"][0]["review_status"] == "STALE_NOT_RECONCILED"
    assert result["added"][0]["review_status"] == "NOT_READ"
    assert result["deleted"][0]["review_status"] == "HISTORICAL_ONLY"


def test_evidence_edges_validate_hashes_and_report_unique_impact(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    file_hash = next(row["sha256"] for row in inventory if row["path"] == "src/one.py")
    range_hash = hashlib.sha256(b"alpha\n").hexdigest()
    evidence = {
        "path": "src/one.py", "file_sha256": file_hash,
        "start_line": 1, "end_line": 1, "range_sha256": range_hash,
    }
    edges = [
        {"source": "A", "target": "B", "type": "calls", "evidence": evidence},
        {"source": "B", "target": "A", "type": "reads", "evidence": evidence},
        {"source": "B", "target": "C", "type": "persists_to", "evidence": evidence},
    ]
    graph = audit.validate_edges(repo, revision, inventory, edges)
    assert graph["edge_counts_by_type"] == {"calls": 1, "persists_to": 1, "reads": 1}
    assert graph["strongly_connected_components"] == [["A", "B"]]
    assert graph["unique_reachable_nodes"] == {"A": 2, "B": 2, "C": 0}

    stale = [dict(edges[0], evidence={**evidence, "file_sha256": "0" * 64})]
    with pytest.raises(ValueError, match="file hash is stale"):
        audit.validate_edges(repo, revision, inventory, stale)
    stale_range = [dict(edges[0], evidence={**evidence, "range_sha256": "0" * 64})]
    with pytest.raises(ValueError, match="evidence line range is stale"):
        audit.validate_edges(repo, revision, inventory, stale_range)

    many_component_edges = [
        {"source": "call_a", "target": "call_b", "type": "calls"},
        {"source": "call_b", "target": "call_c", "type": "calls"},
        {"source": "call_c", "target": "call_a", "type": "calls"},
        {"source": "call_c", "target": "MJ-REQ-001", "type": "calls"},
        {"source": "MJ-REQ-001", "target": "MJ-REQ-002", "type": "prerequisite"},
    ]
    impact = audit.summarize_unfinished_impact(many_component_edges, {"MJ-REQ-001", "MJ-REQ-002"})
    assert impact["impact_by_prerequisite"] == {"MJ-REQ-001": 1, "MJ-REQ-002": 0}
    assert audit.summarize_unfinished_impact(edges, set())["status"] == "NOT_ESTABLISHED"
    direction_ids = {"MJ-REQ-001", "MJ-REQ-002.F07", "MJ-REQ-003.N02", "#123"}
    directed = audit.summarize_unfinished_impact([
        {"source": "MJ-REQ-001", "target": "MJ-REQ-002.F07", "type": "blocks"},
        {"source": "MJ-REQ-003.N02", "target": "MJ-REQ-001", "type": "depends_on"},
        {"source": "#123", "target": "MJ-REQ-003.N02", "type": "blocked_by"},
    ], direction_ids)
    assert directed["impact_by_prerequisite"] == {
        "#123": 0, "MJ-REQ-001": 3, "MJ-REQ-002.F07": 0, "MJ-REQ-003.N02": 1,
    }
    with pytest.raises(ValueError, match="unsafe graph identifier"):
        audit.summarize_graph([{"source": "C:/private", "target": "node", "type": "calls"}])


def test_reader_report_requires_full_range_for_complete_file(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    scope_file = repo / "scope.txt"
    scope_file.write_text("src/one.py\nsrc/two.py\nsrc/image.bin\n", encoding="utf-8")
    digest = next(row["sha256"] for row in inventory if row["path"] == "src/one.py")
    full = hashlib.sha256(b"alpha\nbeta\n").hexdigest()
    report = {
        "audit_id": "reader-fixture", "pinned_revision": revision,
        "scope": {"path_list": str(scope_file), "included_count": 3},
        "status": "COMPLETE",
        "file_reviews": [{
            "path": "src/one.py", "review_status": "COMPLETE", "file_sha256": digest,
            "ranges": [{"start_line": 1, "end_line": 2, "range_sha256": full}],
        }],
        "nodes": [{"id": "unit", "kind": "module", "summary": "test", "evidence": [{
            "path": "src/one.py", "file_sha256": digest, "start_line": 1,
            "end_line": 2, "range_sha256": full,
        }]}],
        "edges": [], "hypotheses": [], "unknowns": [],
        "related_issues": [], "validation_needed": [], "unresolved": [],
    }
    aggregate = audit.validate_reader_reports(repo, revision, inventory, [report])
    assert aggregate["semantic_file_coverage"]["complete_files"] == 1
    assert aggregate["semantic_file_coverage"]["all_tracked_text_files_semantically_complete"] is False
    assert aggregate["semantic_file_coverage"]["unique_listed_files"] == 3
    assert aggregate["semantic_file_coverage"]["unique_unassigned_files"] == 0
    assert aggregate["semantic_file_coverage"]["not_read_files"] == 2
    assert "acceptance" not in aggregate

    report["file_reviews"][0]["ranges"] = [{
        "start_line": 1, "end_line": 1, "range_sha256": hashlib.sha256(b"alpha\n").hexdigest(),
    }]
    with pytest.raises(ValueError, match="COMPLETE review lacks full line coverage"):
        audit.validate_reader_reports(repo, revision, inventory, [report])

    report["file_reviews"][0]["review_status"] = "PARTIAL"
    report["file_reviews"][0]["ranges"] = [
        {"start_line": 1, "end_line": 1, "range_sha256": hashlib.sha256(b"alpha\n").hexdigest()},
        {"start_line": 1, "end_line": 1, "range_sha256": hashlib.sha256(b"alpha\n").hexdigest()},
    ]
    with pytest.raises(ValueError, match="overlapping review ranges"):
        audit.validate_reader_reports(repo, revision, inventory, [report])

    report["file_reviews"][0]["ranges"] = [{
        "start_line": 1, "end_line": 1, "range_sha256": hashlib.sha256(b"alpha\n").hexdigest(),
    }]
    report["audit_id"] = "reader-two"
    conflicting = {
        "audit_id": "reader-one", "pinned_revision": revision, "status": "COMPLETE",
        "file_reviews": [{"path": "src/one.py", "review_status": "COMPLETE", "file_sha256": digest,
                           "ranges": [{"start_line": 1, "end_line": 2, "range_sha256": full}]}],
        "nodes": [], "edges": [],
    }
    with pytest.raises(ValueError, match="conflicting cross-report status"):
        audit.validate_reader_reports(repo, revision, inventory, [conflicting, report])

    binary = next(row for row in inventory if row["path"] == "src/image.bin")
    binary_report = {
        "audit_id": "binary-reader", "pinned_revision": revision, "status": "PARTIAL",
        "file_reviews": [{"path": binary["path"], "review_status": "PARTIAL",
                           "file_sha256": binary["sha256"], "ranges": [{
                               "start_line": 1, "end_line": 1,
                               "range_sha256": hashlib.sha256(b"\x00\xff\x10").hexdigest(),
                           }]}],
    }
    with pytest.raises(ValueError, match="cannot claim semantic review"):
        audit.validate_reader_reports(repo, revision, inventory, [binary_report])

    with pytest.raises(ValueError, match="unsafe graph identifier"):
        audit.summarize_graph([{"source": "node", "target": "node", "type": "reads private"}])
    unsafe_report = dict(conflicting, audit_id="C:/private/path")
    with pytest.raises(ValueError, match="invalid audit_id"):
        audit.validate_reader_reports(repo, revision, inventory, [unsafe_report])


def test_supplemental_context_does_not_expand_assigned_scope(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    rows = {row["path"]: row for row in inventory}
    scope_file = repo / "scope.txt"
    scope_file.write_text("src/one.py\n", encoding="utf-8")
    one_hash = hashlib.sha256(b"alpha\nbeta\n").hexdigest()
    two_hash = hashlib.sha256(b"gamma\n").hexdigest()
    report = {
        "audit_id": "scoped-reader", "pinned_revision": revision,
        "scope": {"path_list": str(scope_file), "included_count": 1}, "status": "COMPLETE",
        "file_reviews": [{"path": "src/one.py", "review_status": "COMPLETE",
                           "file_sha256": rows["src/one.py"]["sha256"],
                           "ranges": [{"start_line": 1, "end_line": 2, "range_sha256": one_hash}]}],
        "supplemental_file_reviews": [{"path": "src/two.py", "review_status": "COMPLETE",
                                       "file_sha256": rows["src/two.py"]["sha256"],
                                       "ranges": [{"start_line": 1, "end_line": 1, "range_sha256": two_hash}]}],
        "nodes": [], "edges": [],
    }
    result = audit.validate_reader_reports(repo, revision, inventory, [report])
    coverage = result["semantic_file_coverage"]
    assert coverage["unique_listed_files"] == 1
    assert coverage["unique_unassigned_files"] == 2
    assert result["reports"][0]["supplemental_file_reviews"] == 1


def test_empty_declared_scope_cannot_claim_out_of_scope_files(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    empty_scope = repo / "empty-scope.txt"
    empty_scope.write_text("", encoding="utf-8")
    one = next(row for row in inventory if row["path"] == "src/one.py")
    report = {
        "audit_id": "empty-scope", "pinned_revision": revision, "status": "PARTIAL",
        "scope": {"path_list": str(empty_scope), "included_count": 0},
        "file_reviews": [{"path": "src/one.py", "review_status": "NOT_READ",
                           "file_sha256": one["sha256"], "ranges": []}],
        "nodes": [], "edges": [],
    }
    with pytest.raises(ValueError, match="outside assigned scope"):
        audit.validate_reader_reports(repo, revision, inventory, [report])

    report["file_reviews"] = []
    result = audit.validate_reader_reports(repo, revision, inventory, [report])
    assert result["reports"][0]["assigned_paths"] == 0
    assert result["semantic_file_coverage"]["unique_listed_files"] == 0
    assert result["semantic_file_coverage"]["unique_unassigned_files"] == 3


def test_normalized_reports_are_portable_sanitized_and_replayable(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    row = next(item for item in inventory if item["path"] == "src/one.py")
    range_sha = hashlib.sha256(b"alpha\nbeta\n").hexdigest()
    scope_file = repo / "assigned.txt"
    scope_file.write_text("src/one.py\n", encoding="utf-8")
    report = {
        "audit_id": "portable-reader", "pinned_revision": revision, "status": "COMPLETE",
        "scope": {"path_list": str(scope_file), "included_count": 1},
        "file_reviews": [{"path": row["path"], "file_sha256": row["sha256"], "review_status": "COMPLETE",
                           "ranges": [{"start_line": 1, "end_line": 2, "range_sha256": range_sha}]}],
        "nodes": [{"id": "source-node", "summary": "private machine C:/secret and raw notes",
                   "evidence": [{"path": row["path"], "file_sha256": row["sha256"], "start_line": 1,
                                 "end_line": 2, "range_sha256": range_sha}]}],
        "edges": [], "hypotheses": ["private narrative must not be exported"],
    }
    normalized = audit.normalize_reader_reports(repo, revision, inventory, [report])
    encoded = json.dumps(normalized)
    assert "C:/secret" not in encoded
    assert "private narrative" not in encoded
    assert str(scope_file) not in encoded
    assert normalized["reports"][0]["scope"] == {"paths": ["src/one.py"], "included_count": 1}
    assert "summary" not in normalized["reports"][0]["nodes"][0]
    datetime.fromisoformat(normalized["generated_at_utc"].replace("Z", "+00:00"))
    assert "NOT_RECORDED" in normalized["semantic_read_timestamps"]
    replay = audit.validate_reader_reports(repo, revision, inventory, normalized["reports"])
    assert replay["semantic_file_coverage"]["complete_files"] == 1


def test_declared_prerequisite_projection_stays_in_separate_graph_domain(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    row = next(item for item in inventory if item["path"] == "src/one.py")
    evidence = {"path": row["path"], "file_sha256": row["sha256"], "start_line": 1,
                "end_line": 1, "range_sha256": hashlib.sha256(b"alpha\n").hexdigest()}
    projection = {
        "audit_id": "bounded-projection", "pinned_revision": revision,
        "scope": {"feature_ids": ["MJ-REF-001"], "distinct_feature_count": 1,
                  "direct_prerequisite_edge_count": 1},
        "features": [{"id": "MJ-REF-001", "status": "NOT_RUN", "evidence": evidence}],
        "prerequisite_nodes": [{"id": "MJ-REQ-001", "status": "PARTIAL", "evidence": evidence}],
        "edges": [{"prerequisite_id": "MJ-REQ-001", "dependent_feature_id": "MJ-REF-001",
                   "relationship_type": "prerequisite", "confidence": "DECLARED_IN_ACCEPTANCE_MATRIX",
                   "evidence": evidence}],
    }
    report = audit.prerequisite_projection_as_report(repo, revision, inventory, projection)
    result = audit.validate_reader_reports(repo, revision, inventory, [report])
    assert result["graph"]["edges"] == 0
    assert result["unfinished_requirement_impact"]["status"] == "NOT_ESTABLISHED"
    projection_graph = result["graph_domains"]["commercial_feature_prerequisites"]
    assert projection_graph["graph"]["edges"] == 1
    assert projection_graph["unfinished_requirement_impact"]["impact_by_prerequisite"] == {
        "MJ-REF-001": 0, "MJ-REQ-001": 1,
    }


def test_empty_inventory_has_csv_header_and_rejects_gitlinks(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "Architecture Audit Test")
    git(repo, "config", "user.email", "audit-test@example.invalid")
    git(repo, "commit", "--allow-empty", "-qm", "empty tree")
    base = git(repo, "rev-parse", "HEAD")
    rows = audit.build_inventory(repo, base)
    output = tmp_path / "empty"
    audit.write_inventory(rows, base, output)
    assert audit.load_pinned_inventory(repo, base, output / "inventory.jsonl") == []
    assert (output / "inventory.csv").read_text(encoding="utf-8").startswith("path,mode,object_id,")
    assert json.loads((output / "summary.json").read_text(encoding="utf-8"))["tracked_file_count"] == 0

    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{base},vendor/example")
    git(repo, "commit", "-qm", "synthetic gitlink")
    with pytest.raises(ValueError, match="unsupported tree entry commit"):
        audit.build_inventory(repo, "HEAD")


def test_unscoped_reviews_replay_with_git_byte_line_boundaries(tmp_path: Path) -> None:
    repo, _ = committed_repo(tmp_path)
    raw = "before\u2028after\n".encode("utf-8")
    (repo / "src" / "one.py").write_bytes(raw)
    git(repo, "add", "src/one.py")
    git(repo, "commit", "-qm", "Unicode separator in one Git line")
    revision = git(repo, "rev-parse", "HEAD")
    inventory = audit.build_inventory(repo, revision)
    row = next(item for item in inventory if item["path"] == "src/one.py")
    assert row["line_count"] == 1
    digest = hashlib.sha256(raw).hexdigest()
    report = {
        "audit_id": "implicit-reader", "pinned_revision": revision, "status": "COMPLETE",
        "file_reviews": [{"path": row["path"], "file_sha256": digest, "review_status": "COMPLETE",
                          "ranges": [{"start_line": 1, "end_line": 1, "range_sha256": digest}]}],
    }
    normalized = audit.normalize_reader_reports(repo, revision, inventory, [report])
    assert "scope" not in report
    assert normalized["reports"][0]["scope"] == {"paths": [row["path"]], "included_count": 1}
    replay = audit.validate_reader_reports(repo, revision, inventory, normalized["reports"])
    assert replay["semantic_file_coverage"]["complete_files"] == 1
    assert replay["semantic_file_coverage"]["unique_unassigned_files"] == 2


def test_relative_assignments_resolve_under_repo_and_reject_ambiguity(tmp_path: Path) -> None:
    repo, revision = committed_repo(tmp_path)
    inventory = audit.build_inventory(repo, revision)
    (repo / "nested").mkdir()
    (repo / "nested" / "paths.txt").write_text("src/one.py\n", encoding="utf-8")
    (repo / "paths.txt").write_text("src/two.py\n", encoding="utf-8")
    scope = {"path_list_file": "nested/paths.txt", "included_path_count": 1}
    report = {
        "audit_id": "nested-reader", "pinned_revision": revision, "status": "PARTIAL",
        "scope": scope, "file_reviews": [],
    }
    result = audit.normalize_reader_reports(repo, revision, inventory, [report])
    assert result["reports"][0]["scope"] == {"paths": ["src/one.py"], "included_count": 1}
    for conflicting in ({"paths": ["src/two.py"]}, {"path_list": "paths.txt"}):
        with pytest.raises(ValueError, match="ambiguous reader scope"):
            audit.normalize_reader_reports(repo, revision, inventory, [dict(report, scope={**scope, **conflicting})])
    with pytest.raises(ValueError, match="invalid graph node evidence"):
        audit.validate_reader_reports(repo, revision, inventory, [dict(report, nodes=[{"id": "n", "evidence": None}])])
