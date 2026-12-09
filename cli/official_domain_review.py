"""Compare external read-only domain evidence with a controlled acceptance journey.

This emits a non-authoritative review packet. It never rewrites journey evidence,
changes an acceptance status, or promotes an employer domain.

Employer domains remain in the hash-bound source receipt. This packet never
copies them and marks their omission explicitly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path


def review(journey: dict, preflight: dict, receipt_sha256: str) -> dict:
    step = next(item for item in journey["steps"] if item["number"] == 25)
    observation = step["observation"]
    chain = preflight.get("chain") or {}
    fixture_job_ids = set(journey["employer_discovery_lineage"]["job_ids"])
    external_job_id = str(chain.get("job_id", ""))
    same_job = bool(external_job_id) and external_job_id in fixture_job_ids
    same_run = bool(journey.get("run_id")) and preflight.get("run_id") == journey["run_id"]
    evidence_valid = (
        preflight.get("kind") == "READ_ONLY_CANDIDATE_CORROBORATION"
        and preflight.get("state") == "CANDIDATE_CORROBORATED"
        and preflight.get("acceptance_status") == "NOT_REVIEWED"
        and preflight.get("external_submission_enabled") is False
    )
    eligible = evidence_valid and same_job and same_run
    return {
        "schema_version": 1,
        "kind": "NON_AUTHORITATIVE_STEP25_REVIEW_PACKET",
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "journey_run_id": journey["run_id"],
        "journey_result_unchanged": journey["result"],
        "step_number": 25,
        "step_status_unchanged": observation["status"],
        "step_evidence_kind": observation["evidence_kind"],
        "external_receipt_sha256": receipt_sha256,
        # Keep employer identity in the source receipt bound by the digest above.
        "external_employer_domain": None,
        "external_employer_domain_omitted": True,
        "external_job_id": external_job_id,
        "checks": {
            "bounded_candidate_receipt": evidence_valid,
            "same_fixture_job_id": same_job,
            "same_run_id": same_run,
        },
        "eligible_for_step25_acceptance_review": eligible,
        "disposition": "REQUIRES_INTEGRATION_OWNER_REVIEW" if eligible
                       else "SEPARATE_EVIDENCE_CANNOT_PROMOTE_STEP25",
        "reason": "Acceptance requires same-job, same-run official-domain proof; external candidate corroboration alone is insufficient.",
        "side_effects": "NONE; NO_ATS_SUBMISSION_OR_CANONICAL_MUTATION",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--journey", required=True)
    parser.add_argument("--preflight", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    journey = json.loads(Path(args.journey).read_text(encoding="utf-8"))
    receipt_bytes = Path(args.preflight).read_bytes()
    receipt = json.loads(receipt_bytes)
    packet = review(journey, receipt, hashlib.sha256(receipt_bytes).hexdigest())
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Supporting evidence must never replace a journey or an earlier receipt.
    with target.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(packet, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"disposition": packet["disposition"], "output": str(target)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
