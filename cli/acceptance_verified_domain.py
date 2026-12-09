"""Fail-closed read-only observation contract for a future verified-employer journey.

This is not a fixture promotion switch. The caller supplies persisted domain,
request and audit rows plus a proposed run binding. Completeness describes only
these candidate row bindings; operation lineage is not verified. No writes or network.
"""
from __future__ import annotations

import json
import re


_SHA = re.compile(r"[0-9a-f]{64}\Z")



def _snapshot_receipt(evidence, snapshot, request_id, native_job_id):
    """Match the structured receipt emitted by native domain acquisition."""
    for item in evidence:
        if not isinstance(item, str):
            continue
        try:
            receipt = json.loads(item)
        except (ValueError, TypeError):
            continue
        if (type(receipt) is dict and receipt.get("snapshot_sha256") == snapshot
                and receipt.get("request_id") == request_id
                and str(receipt.get("native_job_id", "")) == str(native_job_id)):
            return True
    return False


def observe_native_domain(*, job, domain, request, audit, run):
    """Return a candidate observation, never a numbered acceptance result."""
    payload = audit.get("payload") or {}
    evidence = domain.get("evidence")
    evidence = evidence if type(evidence) is list else []
    snapshot = payload.get("snapshot_sha256")
    response = payload.get("response_sha256")
    apply_response = payload.get("apply_response_sha256")
    lineage = run.get("employer_discovery_lineage") or {}
    expected = run.get("native_verification") or {}
    checks = {
        "same_company": bool(job.get("company_id") and job.get("company_id") == domain.get("company_id") == request.get("company_id")),
        "same_job": bool(job.get("id") and job.get("id") in lineage.get("job_ids", [])),
        "request_trigger_job": bool(job.get("id") and job.get("id") == request.get("trigger_job_id")),
        "same_request": bool(request.get("id") and request.get("id") == payload.get("request_id") == expected.get("request_id")),
        "native_job_bound": bool(job.get("requisition") and expected.get("native_job_id"))
            and str(job["requisition"]) == str(expected["native_job_id"]),
        "verified_domain": domain.get("verified") is True and domain.get("verification_method") == "FIRST_PARTY_JOB_LINK",
        "verified_request": request.get("authorization") == "ATS_JOB_LINK_VERIFIED",
        "audit_action": audit.get("action") == "COMPANY_DOMAIN_ACQUIRED" and payload.get("method") == "FIRST_PARTY_JOB_LINK",
        "snapshot_provenance": isinstance(snapshot, str) and bool(_SHA.fullmatch(snapshot))
            and snapshot == expected.get("snapshot_sha256")
            and _snapshot_receipt(evidence, snapshot, request.get("id"), job.get("requisition")),
        "employer_response_provenance": isinstance(response, str) and bool(_SHA.fullmatch(response))
            and ("Employer response SHA256: " + response) in evidence,
        "apply_response_provenance": isinstance(apply_response, str) and bool(_SHA.fullmatch(apply_response))
            and ("Employer apply response SHA256: " + apply_response) in evidence,
        "same_run_bound": bool(run.get("run_id") and expected.get("run_id") == run.get("run_id")),
    }
    return {
        "kind": "NATIVE_DOMAIN_EVIDENCE_CANDIDATE",
        "proof_scope": "CANDIDATE_DOMAIN_ROW_BINDINGS",
        "operation_lineage_verified": False,
        "run_id": run.get("run_id"),
        "job_id": job.get("id"),
        "checks": checks,
        "candidate_proof_complete": all(checks.values()),
        "acceptance_status": "NOT_REVIEWED",
    }
