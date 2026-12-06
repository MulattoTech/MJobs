import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import e2e_quality_monitor as monitor
from tools.e2e_quality_monitor import MonitorError, main, run_monitor


def _write_json(path: Path, value: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def _manifest(path: Path, *, assessment: str = "negative") -> Path:
    text = """PROFILE SUMMARY
Experienced systems engineer with verified synthetic experience.
Contact: private@example.com

SELECTED EXPERIENCE
- Built a controlled local monitoring service.
- Documented safe recovery and review procedures.
- Measured service behavior with repeatable test fixtures.

SKILLS
- Python
- PostgreSQL
- Playwright
"""
    return _write_json(path, {
        "schema_version": 1,
        "materials": [{"text": text}, {"text": "Cover letter\n\nA short synthetic note."}],
        "judge": {"source": "ai", "assessment": assessment},
    })


def test_monitor_requires_explicit_opt_in_before_reading_or_writing(tmp_path, capsys):
    source = tmp_path / "does-not-exist.json"
    run_root = tmp_path / "runs"

    result = main([
        "--manifest", str(source),
        "--baseline", str(tmp_path / "baseline.json"),
        "--run-root", str(run_root),
    ])

    assert result == 2
    assert "explicit --enabled opt-in" in capsys.readouterr().err
    assert not run_root.exists()


def test_oversized_manifest_is_rejected_before_run_storage(tmp_path, monkeypatch):
    manifest = _manifest(tmp_path / "input.json")
    run_root = tmp_path / "runs"
    monkeypatch.setattr(monitor, "MAX_MANIFEST_BYTES", 16, raising=False)

    with pytest.raises(MonitorError, match="size limit"):
        run_monitor(
            manifest_path=manifest,
            baseline_path=tmp_path / "baseline.json",
            run_root=run_root,
            enabled=True,
        )

    assert not run_root.exists()


@pytest.mark.parametrize("judge", [
    {"source": [], "assessment": "positive"},
    {"source": "ai", "assessment": {}},
    {"source": 7, "assessment": "positive"},
    {"source": "ai", "assessment": False},
])
def test_unhashable_judge_fields_are_rejected_without_run_storage(tmp_path, judge):
    manifest = _write_json(tmp_path / "input.json", {
        "schema_version": 1,
        "materials": [{"text": "Synthetic content."}],
        "judge": judge,
    })
    run_root = tmp_path / "runs"

    with pytest.raises(MonitorError, match="judge"):
        run_monitor(
            manifest_path=manifest,
            baseline_path=tmp_path / "baseline.json",
            run_root=run_root,
            enabled=True,
        )

    assert not run_root.exists()


def test_windows_private_directory_removes_inheritance_and_grants_current_sid(
        tmp_path, monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if args[0] == "whoami":
            return SimpleNamespace(stdout='"MACHINE\\user","S-1-5-21-1-2-3-1001"\n')
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(monitor.subprocess, "run", fake_run)
    private_dir = tmp_path / "private"
    private_dir.mkdir()

    monitor._restrict_private_directory(private_dir, windows=True)

    assert calls[0][0] == ["whoami", "/user", "/fo", "csv", "/nh"]
    assert calls[1][0] == [
        "icacls", str(private_dir), "/inheritance:r", "/grant:r",
        "*S-1-5-21-1-2-3-1001:(OI)(CI)F",
    ]
    assert calls[0][1]["check"] is True
    assert calls[1][1]["check"] is True


def test_private_diagnostics_are_not_written_when_acl_restriction_fails(tmp_path, monkeypatch):
    manifest = _manifest(tmp_path / "input.json")

    def fail_acl(_path):
        raise MonitorError("private ACL could not be secured")

    monkeypatch.setattr(monitor, "_restrict_private_directory", fail_acl)
    run_root = tmp_path / "runs"

    with pytest.raises(MonitorError, match="ACL could not be secured"):
        run_monitor(
            manifest_path=manifest,
            baseline_path=tmp_path / "baseline.json",
            run_root=run_root,
            enabled=True,
        )

    assert not list(run_root.glob("*/private/diagnostics.json"))


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL integration")
def test_windows_monitor_private_diagnostics_do_not_inherit_run_root_acl(tmp_path):
    result = run_monitor(
        manifest_path=_manifest(tmp_path / "input.json"),
        baseline_path=tmp_path / "baseline.json",
        run_root=tmp_path / "runs",
        enabled=True,
    )

    acl = subprocess.run(
        ["icacls", str(result.diagnostics_path.parent)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "(I)" not in acl.stdout


def test_monitor_writes_sanitized_evidence_and_separate_private_diagnostics(tmp_path):
    manifest = _manifest(tmp_path / "input.json")

    result = run_monitor(
        manifest_path=manifest,
        baseline_path=tmp_path / "baseline.json",
        run_root=tmp_path / "runs",
        enabled=True,
    )

    evidence = json.loads(result.evidence_path.read_text(encoding="utf-8"))
    diagnostics = json.loads(result.diagnostics_path.read_text(encoding="utf-8"))
    rendered = result.evidence_path.read_text(encoding="utf-8")

    assert result.evidence_path.parent.name == "shareable"
    assert result.diagnostics_path.parent.name == "private"
    assert evidence["schema_version"] == 1
    assert evidence["run_id"] == result.run_id
    assert evidence["timing_ms"] >= 0
    assert evidence["baseline_diff"]["available"] is False
    assert evidence["baseline_diff"]["baseline_sha256"] is None
    assert len(evidence["materials"]) == 2
    assert evidence["materials"][0]["metrics"]["heading_count"] == 3
    assert evidence["materials"][0]["metrics"]["bullet_count"] == 6
    assert evidence["materials"][0]["metrics"]["structural_score"] == 74
    assert "verified synthetic experience" not in rendered
    assert "private@example.com" not in rendered
    assert diagnostics["manifest_path"] == str(manifest.resolve())
    assert diagnostics["manifest_sha256"]
    assert evidence["informational_judge"] == {
        "present": True,
        "source": "ai",
        "assessment": "negative",
        "gates_deterministic_result": False,
    }


def test_baseline_diff_is_deterministic_and_judge_is_informational(tmp_path):
    baseline = _write_json(tmp_path / "baseline.json", {
        "schema_version": 1,
        "materials": [{
            "id": "material-1",
            "metrics": {
                "word_count": 1,
                "line_count": 1,
                "heading_count": 0,
                "bullet_count": 0,
                "duplicate_line_count": 0,
                "structural_score": 20,
            },
        }, {
            "id": "material-2",
            "metrics": {
                "word_count": 1,
                "line_count": 1,
                "heading_count": 0,
                "bullet_count": 0,
                "duplicate_line_count": 0,
                "structural_score": 20,
            },
        }],
    })
    positive = run_monitor(
        manifest_path=_manifest(tmp_path / "positive.json", assessment="positive"),
        baseline_path=baseline,
        run_root=tmp_path / "positive-runs",
        enabled=True,
    )
    negative = run_monitor(
        manifest_path=_manifest(tmp_path / "negative.json", assessment="negative"),
        baseline_path=baseline,
        run_root=tmp_path / "negative-runs",
        enabled=True,
    )

    positive_evidence = json.loads(positive.evidence_path.read_text(encoding="utf-8"))
    negative_evidence = json.loads(negative.evidence_path.read_text(encoding="utf-8"))

    assert positive_evidence["materials"] == negative_evidence["materials"]
    assert positive_evidence["baseline_diff"] == negative_evidence["baseline_diff"]
    assert positive_evidence["baseline_diff"]["available"] is True
    assert len(positive_evidence["baseline_diff"]["baseline_sha256"]) == 64
    assert positive_evidence["baseline_diff"]["materials"][0]["changed_metrics"][
        "structural_score"]["delta"] == 54
    assert positive_evidence["deterministic_outcome"] == negative_evidence["deterministic_outcome"]
    assert positive_evidence["informational_judge"]["gates_deterministic_result"] is False
    assert negative_evidence["informational_judge"]["gates_deterministic_result"] is False


def test_baseline_is_unchanged_without_explicit_reviewed_update(tmp_path):
    manifest = _manifest(tmp_path / "input.json")
    baseline = _write_json(tmp_path / "baseline.json", {
        "schema_version": 1,
        "materials": [],
        "marker": "reviewed baseline",
    })
    original = baseline.read_bytes()

    run_monitor(
        manifest_path=manifest,
        baseline_path=baseline,
        run_root=tmp_path / "runs",
        enabled=True,
    )

    assert baseline.read_bytes() == original


def test_baseline_update_requires_review_metadata_and_records_it(tmp_path):
    manifest = _manifest(tmp_path / "input.json")
    baseline = tmp_path / "baseline.json"

    with pytest.raises(MonitorError, match="reviewed-by and review-reference"):
        run_monitor(
            manifest_path=manifest,
            baseline_path=baseline,
            run_root=tmp_path / "unreviewed-runs",
            enabled=True,
            update_baseline=True,
        )
    assert not baseline.exists()

    result = run_monitor(
        manifest_path=manifest,
        baseline_path=baseline,
        run_root=tmp_path / "reviewed-runs",
        enabled=True,
        update_baseline=True,
        reviewed_by="MJobs maintainer",
        review_reference="PR #999 review",
    )

    updated = json.loads(baseline.read_text(encoding="utf-8"))
    evidence = json.loads(result.evidence_path.read_text(encoding="utf-8"))
    assert updated["review"]["reviewed_by"] == "MJobs maintainer"
    assert updated["review"]["review_reference"] == "PR #999 review"
    assert len(updated["materials"]) == 2
    assert evidence["baseline_update"]["updated"] is True


def test_each_enabled_run_gets_an_independent_directory(tmp_path):
    baseline = tmp_path / "baseline.json"
    first = run_monitor(
        manifest_path=_manifest(tmp_path / "one.json"),
        baseline_path=baseline,
        run_root=tmp_path / "runs",
        enabled=True,
    )
    second = run_monitor(
        manifest_path=_manifest(tmp_path / "two.json"),
        baseline_path=baseline,
        run_root=tmp_path / "runs",
        enabled=True,
    )

    assert first.run_id != second.run_id
    assert first.evidence_path.parent.parent != second.evidence_path.parent.parent
