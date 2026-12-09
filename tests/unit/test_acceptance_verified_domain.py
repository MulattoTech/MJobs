"""Read-only candidate proof rejects missing cross-boundary provenance."""
import json
import unittest
from cli.acceptance_verified_domain import observe_native_domain

S = "a" * 64
R = "b" * 64
A = "c" * 64


class NativeDomainObservationTests(unittest.TestCase):
    def setUp(self):
        self.job = {"id": "fixture-job", "company_id": "company", "requisition": "8274920"}
        self.domain = {"company_id": "company", "verified": True,
            "verification_method": "FIRST_PARTY_JOB_LINK", "evidence": [
                json.dumps({"request_id": "request", "native_job_id": "8274920", "snapshot_sha256": S}),
                "Employer response SHA256: " + R,
                "Employer apply response SHA256: " + A]}
        self.request = {"id": "request", "company_id": "company", "trigger_job_id": "fixture-job",
                        "authorization": "ATS_JOB_LINK_VERIFIED"}
        self.audit = {"action": "COMPANY_DOMAIN_ACQUIRED", "payload": {
            "request_id": "request", "method": "FIRST_PARTY_JOB_LINK",
            "snapshot_sha256": S, "response_sha256": R, "apply_response_sha256": A}}
        self.run = {"run_id": "one", "employer_discovery_lineage": {"job_ids": ["fixture-job"]},
            "native_verification": {"run_id": "one", "request_id": "request",
                "native_job_id": "8274920", "snapshot_sha256": S}}

    def check(self):
        return observe_native_domain(job=self.job, domain=self.domain,
            request=self.request, audit=self.audit, run=self.run)

    def test_complete_candidate_never_self_accepts(self):
        candidate = self.check()
        self.assertTrue(candidate["candidate_proof_complete"])
        self.assertEqual(candidate["acceptance_status"], "NOT_REVIEWED")

    def test_mismatched_run_rejected(self):
        self.run["native_verification"]["run_id"] = "other"
        self.assertFalse(self.check()["candidate_proof_complete"])

    def test_missing_apply_digest_rejected(self):
        self.audit["payload"]["apply_response_sha256"] = None
        self.assertFalse(self.check()["candidate_proof_complete"])

    def test_wrong_company_rejected(self):
        self.domain["company_id"] = "other"
        self.assertFalse(self.check()["candidate_proof_complete"])

    def test_unverified_request_rejected(self):
        self.request["authorization"] = "ATS_JOB_LINK_CANDIDATE"
        self.assertFalse(self.check()["candidate_proof_complete"])

    def test_absent_native_identity_cannot_match(self):
        self.job.pop("requisition")
        self.run["native_verification"].pop("native_job_id")
        candidate = self.check()
        self.assertFalse(candidate["candidate_proof_complete"])
        self.assertFalse(candidate["checks"]["native_job_bound"])

    def test_missing_or_rebound_trigger_job_rejected(self):
        for value in (None, "", "other-job"):
            with self.subTest(trigger=value):
                self.request["trigger_job_id"] = value
                self.assertFalse(self.check()["candidate_proof_complete"])

    def test_digest_substrings_and_containers_are_not_provenance(self):
        originals = list(self.domain["evidence"])
        for index, digest in enumerate((S, R, A)):
            for impostor in (digest, "prefix" + originals[index], originals[index] + "0",
                             {"value": digest}, [digest]):
                with self.subTest(index=index, impostor=type(impostor).__name__):
                    self.domain["evidence"] = list(originals)
                    self.domain["evidence"][index] = impostor
                    self.assertFalse(self.check()["candidate_proof_complete"])
        self.domain["evidence"] = originals

    def test_snapshot_receipt_must_bind_request_and_native_job(self):
        for field in ("request_id", "native_job_id"):
            with self.subTest(field=field):
                receipt = {"request_id": "request", "native_job_id": "8274920", "snapshot_sha256": S}
                receipt[field] = "other"
                self.domain["evidence"][0] = json.dumps(receipt)
                self.assertFalse(self.check()["candidate_proof_complete"])

    def test_candidate_does_not_claim_operation_lineage(self):
        candidate = self.check()
        self.assertEqual(candidate["proof_scope"], "CANDIDATE_DOMAIN_ROW_BINDINGS")
        self.assertFalse(candidate["operation_lineage_verified"])
        self.assertEqual(candidate["acceptance_status"], "NOT_REVIEWED")


if __name__ == "__main__":
    unittest.main()
