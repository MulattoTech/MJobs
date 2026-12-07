"""Capture an opt-in, isolated structural quality report for generated materials.

The monitor reads a JSON manifest containing synthetic or otherwise approved
generated text. It never starts the application, accesses its database, or calls
an AI provider. Its structural scores and baseline deltas are evidence only.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import platform
import re
import subprocess
import sys
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
SCORER_VERSION = "structural-v1"
MAX_MANIFEST_BYTES = 21_000_000
MAX_BASELINE_BYTES = 100_000
METRIC_NAMES = (
    "word_count",
    "line_count",
    "heading_count",
    "bullet_count",
    "duplicate_line_count",
    "structural_score",
)
WORD_RE = re.compile(r"[\w]+(?:['’-][\w]+)*", re.UNICODE)
HEADING_RE = re.compile(r"^(?:#{1,6}\s+\S|[A-Z][A-Z0-9 &/()'-]{2,}:?\s*)$")
BULLET_RE = re.compile(r"^(?:[-*+]\s+|\d+[.)]\s+)")
JUDGE_SOURCES = {"ai", "human"}
JUDGE_ASSESSMENTS = {"positive", "mixed", "negative", "unavailable"}
WINDOWS_SID_RE = re.compile(r"^S-1-\d+(?:-\d+)+$")


class MonitorError(ValueError):
    """Raised when a monitor input or requested operation is unsafe or invalid."""


@dataclass(frozen=True)
class RunResult:
    run_id: str
    evidence_path: Path
    diagnostics_path: Path


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _load_json(path: Path, label: str, *, max_bytes: int) -> tuple[dict[str, Any], bytes]:
    try:
        if path.stat().st_size > max_bytes:
            raise MonitorError(f"{label} exceeds the {max_bytes}-byte size limit")
        raw = path.read_bytes()
        if len(raw) > max_bytes:
            raise MonitorError(f"{label} exceeds the {max_bytes}-byte size limit")
    except MonitorError:
        raise
    except OSError as exc:
        raise MonitorError(f"cannot read {label}: {exc}") from exc
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MonitorError(f"{label} must contain valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise MonitorError(f"{label} must be a JSON object")
    return value, raw


def _metrics_from_baseline(value: Any, *, index: int) -> dict[str, int]:
    if not isinstance(value, dict):
        raise MonitorError(f"baseline material {index} must be an object")
    metrics = value.get("metrics")
    if not isinstance(metrics, dict):
        raise MonitorError(f"baseline material {index} must include metrics")
    result: dict[str, int] = {}
    for name in METRIC_NAMES:
        metric = metrics.get(name)
        if not isinstance(metric, int) or isinstance(metric, bool):
            raise MonitorError(f"baseline material {index} has invalid {name}")
        result[name] = metric
    return result


def score_material(text: str) -> dict[str, int]:
    """Return stable, content-free structural metrics for one material."""
    lines = [line.strip() for line in text.splitlines()]
    nonempty = [line for line in lines if line]
    word_count = len(WORD_RE.findall(text))
    heading_count = sum(bool(HEADING_RE.fullmatch(line)) for line in nonempty)
    bullet_count = sum(bool(BULLET_RE.match(line)) for line in nonempty)
    duplicate_count = len(nonempty) - len(set(nonempty))

    # This bounded score describes layout signals only. It is not a quality,
    # truthfulness, ATS, or acceptance verdict.
    structural_score = (
        (20 if nonempty else 0)
        + min(word_count, 80) // 4
        + min(heading_count, 4) * 10
        + min(bullet_count, 8) * 5 // 2
        - min(duplicate_count * 3, 15)
    )
    return {
        "word_count": word_count,
        "line_count": len(lines),
        "heading_count": heading_count,
        "bullet_count": bullet_count,
        "duplicate_line_count": duplicate_count,
        "structural_score": max(0, min(100, structural_score)),
    }


def _validate_manifest(manifest: dict[str, Any]) -> tuple[list[dict[str, int]], dict[str, Any]]:
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise MonitorError(f"manifest schema_version must be {SCHEMA_VERSION}")
    materials = manifest.get("materials")
    if not isinstance(materials, list) or not materials or len(materials) > 20:
        raise MonitorError("manifest materials must contain between 1 and 20 entries")

    scored: list[dict[str, int]] = []
    for index, material in enumerate(materials, start=1):
        if not isinstance(material, dict) or not isinstance(material.get("text"), str):
            raise MonitorError(f"material {index} must contain text")
        if len(material["text"]) > 250_000:
            raise MonitorError(f"material {index} exceeds the 250000-character limit")
        scored.append(score_material(material["text"]))

    judge = manifest.get("judge")
    if judge is None:
        annotation = {"present": False, "source": None, "assessment": None,
                      "gates_deterministic_result": False}
    else:
        source = judge.get("source") if isinstance(judge, dict) else None
        assessment = judge.get("assessment") if isinstance(judge, dict) else None
        if (not isinstance(source, str) or source not in JUDGE_SOURCES
                or not isinstance(assessment, str)
                or assessment not in JUDGE_ASSESSMENTS):
            raise MonitorError("judge must use an allowed source and categorical assessment")
        annotation = {
            "present": True,
            "source": source,
            "assessment": assessment,
            "gates_deterministic_result": False,
        }
    return scored, annotation


def _read_baseline(path: Path) -> tuple[dict[str, Any] | None, bytes | None]:
    if not path.exists():
        return None, None
    baseline, raw = _load_json(path, "baseline", max_bytes=MAX_BASELINE_BYTES)
    if baseline.get("schema_version") != SCHEMA_VERSION:
        raise MonitorError(f"baseline schema_version must be {SCHEMA_VERSION}")
    materials = baseline.get("materials")
    if not isinstance(materials, list) or len(materials) > 20:
        raise MonitorError("baseline materials must be a list of at most 20 entries")
    for index, row in enumerate(materials, start=1):
        _metrics_from_baseline(row, index=index)
    return baseline, raw


def _baseline_diff(
    current: list[dict[str, int]],
    baseline: dict[str, Any] | None,
    baseline_sha256: str | None,
) -> dict[str, Any]:
    if baseline is None:
        return {"available": False, "materials": [], "added_materials": [],
                "removed_materials": [], "baseline_sha256": None}
    prior_rows = baseline["materials"]
    rows: list[dict[str, Any]] = []
    for index, metrics in enumerate(current):
        prior = prior_rows[index]["metrics"] if index < len(prior_rows) else None
        changed: dict[str, dict[str, int]] = {}
        if isinstance(prior, dict):
            for name in METRIC_NAMES:
                before = prior[name]
                after = metrics[name]
                if before != after:
                    changed[name] = {"baseline": before, "current": after,
                                     "delta": after - before}
        if changed or prior is None:
            rows.append({"id": f"material-{index + 1}", "changed_metrics": changed})
    added = [f"material-{i + 1}" for i in range(len(prior_rows), len(current))]
    removed = [f"material-{i + 1}" for i in range(len(current), len(prior_rows))]
    return {
        "available": True,
        "baseline_sha256": baseline_sha256,
        "materials": rows,
        "added_materials": added,
        "removed_materials": removed,
    }


def _paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _write_json_atomic(path: Path, value: dict[str, Any], *, private: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    mode = 0o600 if private else 0o644
    descriptor = os.open(temporary, flags, mode)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        if private and os.name != "nt":
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _restrict_private_directory(path: Path, *, windows: bool | None = None) -> None:
    """Remove inherited access to private diagnostics before writing any files."""
    windows = os.name == "nt" if windows is None else windows
    if not windows:
        os.chmod(path, 0o700)
        return

    try:
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        rows = csv.reader(io.StringIO(identity.stdout))
        sid = next((cell.strip() for row in rows for cell in row
                    if WINDOWS_SID_RE.fullmatch(cell.strip())), None)
        if sid is None:
            raise MonitorError("could not identify the current Windows user SID")
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except MonitorError:
        raise
    except (OSError, subprocess.SubprocessError, csv.Error) as exc:
        raise MonitorError("could not restrict the Windows private diagnostics ACL") from exc


def run_monitor(
    *,
    manifest_path: Path | str,
    baseline_path: Path | str,
    run_root: Path | str,
    enabled: bool,
    update_baseline: bool = False,
    reviewed_by: str | None = None,
    review_reference: str | None = None,
) -> RunResult:
    """Capture one isolated run; baseline writes require explicit review fields."""
    if not enabled:
        raise MonitorError("explicit --enabled opt-in is required; no monitor work was run")
    started = time.monotonic()

    manifest_file = Path(manifest_path).resolve(strict=True)
    baseline_file = Path(baseline_path).resolve(strict=False)
    root = Path(run_root).resolve(strict=False)
    if manifest_file.is_dir():
        raise MonitorError("manifest must be a file")
    if baseline_file.exists() and baseline_file.is_dir():
        raise MonitorError("baseline must be a file")
    if _paths_overlap(manifest_file, baseline_file):
        raise MonitorError("manifest and baseline paths must be separate")
    if _paths_overlap(root, manifest_file) or _paths_overlap(root, baseline_file):
        raise MonitorError("run root, manifest, and baseline must use separate paths")

    if update_baseline:
        if (not isinstance(reviewed_by, str) or not reviewed_by.strip()
                or not isinstance(review_reference, str) or not review_reference.strip()):
            raise MonitorError("baseline update requires reviewed-by and review-reference")
        if len(reviewed_by.strip()) > 240 or len(review_reference.strip()) > 240:
            raise MonitorError("baseline review metadata must be at most 240 characters")
    elif reviewed_by is not None or review_reference is not None:
        raise MonitorError("review metadata is only valid with --update-baseline")

    manifest, manifest_raw = _load_json(
        manifest_file, "manifest", max_bytes=MAX_MANIFEST_BYTES
    )
    current_metrics, judge_annotation = _validate_manifest(manifest)
    baseline, baseline_raw = _read_baseline(baseline_file)
    baseline_sha256 = hashlib.sha256(baseline_raw).hexdigest() if baseline_raw is not None else None
    baseline_diff = _baseline_diff(current_metrics, baseline, baseline_sha256)

    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:12]}"
    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    shareable_dir = run_dir / "shareable"
    private_dir = run_dir / "private"
    shareable_dir.mkdir()
    private_dir.mkdir()
    _restrict_private_directory(private_dir)

    updated_at = _utc_now()
    updated_baseline = None
    if update_baseline:
        updated_baseline = {
            "schema_version": SCHEMA_VERSION,
            "scorer_version": SCORER_VERSION,
            "updated_at_utc": updated_at,
            "source_run_id": run_id,
            "review": {
                "reviewed_by": reviewed_by.strip(),
                "review_reference": review_reference.strip(),
            },
            "materials": [
                {"id": f"material-{index}", "metrics": metrics}
                for index, metrics in enumerate(current_metrics, start=1)
            ],
        }

    diagnostics_path = private_dir / "diagnostics.json"
    _write_json_atomic(diagnostics_path, {
        "run_id": run_id,
        "manifest_path": str(manifest_file),
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "baseline_path": str(baseline_file),
        "baseline_sha256": hashlib.sha256(baseline_raw).hexdigest()
        if baseline_raw is not None else None,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
    }, private=True)

    if updated_baseline is not None:
        _write_json_atomic(baseline_file, updated_baseline)

    timing_ms = max(0, round((time.monotonic() - started) * 1000))
    evidence = {
        "schema_version": SCHEMA_VERSION,
        "monitor_version": "1",
        "scorer_version": SCORER_VERSION,
        "run_id": run_id,
        "captured_at_utc": updated_at,
        "timing_ms": timing_ms,
        "deterministic_outcome": "evidence-captured",
        "interpretation": "Structural metrics are informational and do not establish product acceptance or CI PASS.",
        "materials": [
            {"id": f"material-{index}", "metrics": metrics}
            for index, metrics in enumerate(current_metrics, start=1)
        ],
        "baseline_diff": baseline_diff,
        "baseline_update": {
            "updated": updated_baseline is not None,
            "review_metadata_present": updated_baseline is not None,
        },
        "informational_judge": judge_annotation,
    }
    evidence_path = shareable_dir / "evidence.json"
    _write_json_atomic(evidence_path, evidence)
    return RunResult(run_id, evidence_path, diagnostics_path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True,
                        help="JSON input containing approved generated material text")
    parser.add_argument("--baseline", type=Path, required=True,
                        help="read-only baseline JSON, or destination for a reviewed update")
    parser.add_argument("--run-root", type=Path, required=True,
                        help="directory for unique isolated run bundles")
    parser.add_argument("--enabled", action="store_true",
                        help="explicitly opt in to running the quality monitor")
    parser.add_argument("--update-baseline", action="store_true",
                        help="replace the baseline after an explicit reviewed action")
    parser.add_argument("--reviewed-by", help="reviewer identity required for baseline update")
    parser.add_argument("--review-reference", help="review record/PR reference required for update")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = run_monitor(
            manifest_path=args.manifest,
            baseline_path=args.baseline,
            run_root=args.run_root,
            enabled=args.enabled,
            update_baseline=args.update_baseline,
            reviewed_by=args.reviewed_by,
            review_reference=args.review_reference,
        )
    except (MonitorError, OSError) as exc:
        print(f"e2e quality monitor: {exc}", file=sys.stderr)
        return 2
    print(f"evidence: {result.evidence_path}")
    print(f"private diagnostics: {result.diagnostics_path}")
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by command invocation
    raise SystemExit(main())
