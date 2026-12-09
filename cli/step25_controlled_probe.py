"""Execute a fresh bounded native-domain probe with an isolated test store.

Uses synthetic Greenhouse responses through the existing integration fixture.
The receipt is supporting evidence only, never MJ-REQ-292 acceptance.
"""
from __future__ import annotations

import argparse
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from cli.acceptance_verified_domain import observe_native_domain
from packages.persistence import models as m
from tests.integration.test_official_domain_canonical_apply_proof import (
    OfficialDomainCanonicalApplyProofTests,
)


def run_probe() -> dict:
    run_id = "native-probe-" + uuid.uuid4().hex[:12]
    started = datetime.now(timezone.utc).isoformat()
    fixture = OfficialDomainCanonicalApplyProofTests()
    fixture.setUp()
    try:
        response = fixture._acquire()
        with fixture.case.store.engine.connect() as db:
            domain = dict(db.execute(select(m.company_domains)).mappings().one())
            request = dict(db.execute(select(m.company_discovery_requests)).mappings().one())
            audit = dict(db.execute(select(m.audit).where(
                m.audit.c.action == "COMPANY_DOMAIN_ACQUIRED")).mappings().one())
        job = {
            "id": request["trigger_job_id"],
            "company_id": request["company_id"],
            "requisition": fixture.proof["native_job_id"],
        }
        run = {
            "run_id": run_id,
            "employer_discovery_lineage": {"job_ids": [job["id"]]},
            "native_verification": {
                "run_id": run_id,
                "request_id": request["id"],
                "native_job_id": fixture.proof["native_job_id"],
                "snapshot_sha256": fixture.proof["snapshot_sha256"],
            },
        }
        observation = observe_native_domain(job=job, domain=domain,
            request=request, audit=audit, run=run)
        return {
            "schema_version": 1,
            "kind": "ISOLATED_NATIVE_DOMAIN_PROBE",
            "run_id": run_id,
            "started_at_utc": started,
            "finished_at_utc": datetime.now(timezone.utc).isoformat(),
            "http_status": response.status_code,
            "evidence_kind": "SYNTHETIC_HTTP_AND_ISOLATED_STORE",
            "external_submission_enabled": False,
            "acceptance_status": "NOT_REVIEWED",
            "observation": observation,
        }
    finally:
        fixture.doCleanups()
        fixture.tearDown()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    result = run_probe()
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Supporting evidence must never replace a journey or an earlier receipt.
    with target.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps({"run_id": result["run_id"],
        "candidate_proof_complete": result["observation"]["candidate_proof_complete"],
        "acceptance_status": result["acceptance_status"], "output": str(target)}))
    return 0 if result["observation"]["candidate_proof_complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
