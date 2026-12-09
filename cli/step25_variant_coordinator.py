"""Supplemental step-25 coordinator: preserves original acceptance evidence.

The controlled proof run is a DIFFERENT journey and cannot alter numbered
acceptance. This writes a separately identified review addendum only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from cli.step25_controlled_probe import run_probe


def coordinate(journey_bytes: bytes, probe: dict) -> dict:
    journey = json.loads(journey_bytes)
    step = next(item for item in journey["steps"] if item["number"] == 25)
    observation = step["observation"]
    proof = probe["observation"]
    fixture_ids = set(journey["employer_discovery_lineage"]["job_ids"])
    same_job = bool(proof.get("job_id")) and proof["job_id"] in fixture_ids
    same_run = bool(journey.get("run_id")) and probe.get("run_id") == journey["run_id"]
    return {
        "schema_version": 1,
        "kind": "NON_AUTHORITATIVE_STEP25_COORDINATOR_ADDENDUM",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "baseline_journey_sha256": hashlib.sha256(journey_bytes).hexdigest(),
        "baseline_run_id": journey["run_id"],
        "baseline_step25_status": observation["status"],
        "baseline_scoreboard_unchanged": journey["scoreboard"],
        "supplemental_probe_run_id": probe["run_id"],
        "supplemental_evidence_kind": probe["evidence_kind"],
        "supplemental_proof_complete": proof["candidate_proof_complete"],
        "same_job": same_job,
        "same_run": same_run,
        "acceptance_status": "NOT_REVIEWED",
        "disposition": "SEPARATE_RUN_SUPPLEMENTAL_ONLY" if not (same_job and same_run)
                       else "REQUIRES_INTEGRATION_OWNER_REVIEW",
        "original_journey_modified": False,
        "external_submission_enabled": False,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journey", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    journey_bytes = Path(args.journey).read_bytes()
    probe = run_probe()
    result = coordinate(journey_bytes, probe)
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Supporting evidence must never replace a journey or an earlier receipt.
    with target.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps({"disposition": result["disposition"],
        "supplemental_proof_complete": result["supplemental_proof_complete"],
        "output": str(target)}))
    return 0 if result["supplemental_proof_complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
