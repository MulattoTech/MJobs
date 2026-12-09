"""End-to-end controlled job identity bridge to non-authoritative step-25 review.

Uses the existing production official-domain acquisition path with synthetic
Greenhouse HTTP responses and an isolated test store. No real ATS traffic.
"""
import unittest
from sqlalchemy import select

from cli.official_domain_review import review
from packages.persistence import models as m
from tests.integration.test_official_domain_canonical_apply_proof import (
    OfficialDomainCanonicalApplyProofTests, NATIVE_ID,
)


class Step25NativeDomainBridgeTests(unittest.TestCase):
    def setUp(self):
        self.native = OfficialDomainCanonicalApplyProofTests()
        self.native.setUp()
        self.addCleanup(self.native.doCleanups)
        self.addCleanup(self.native.tearDown)

    def _journey(self):
        return {
            "run_id": "isolated-matching-run",
            "result": "PARTIAL",
            "employer_discovery_lineage": {"job_ids": [str(self.native.proof["native_job_id"])]},
            "steps": [{"number": 25, "observation": {
                "status": "PARTIAL", "evidence_kind": "CONTROLLED_FIXTURE"}}],
        }

    def _candidate_receipt(self):
        return {
            "kind": "READ_ONLY_CANDIDATE_CORROBORATION",
            "state": "CANDIDATE_CORROBORATED",
            "acceptance_status": "NOT_REVIEWED",
            "external_submission_enabled": False,
            "run_id": "isolated-matching-run",
            "chain": {
                "employer_domain": "employer.example",
                "job_id": str(self.native.proof["native_job_id"]),
            },
        }

    def test_production_verified_domain_and_review_share_native_job_identity(self):
        response = self.native._acquire()
        self.assertEqual(response.status_code, 200)
        with self.native.case.store.engine.connect() as connection:
            domain = connection.execute(select(m.company_domains)).mappings().one()
            self.assertTrue(domain["verified"])
            self.assertEqual(domain["company_id"], self.native.request["company_id"])
            self.assertEqual(domain["verification_method"], "FIRST_PARTY_JOB_LINK")
            self.assertIn(self.native.proof["snapshot_sha256"], " ".join(domain["evidence"]))
        packet = review(self._journey(), self._candidate_receipt(), "controlled-test-receipt")
        self.assertTrue(packet["checks"]["same_fixture_job_id"])
        self.assertTrue(packet["checks"]["same_run_id"])
        self.assertTrue(packet["eligible_for_step25_acceptance_review"])
        self.assertEqual(packet["disposition"], "REQUIRES_INTEGRATION_OWNER_REVIEW")
        self.assertEqual(packet["step_status_unchanged"], "PARTIAL")

    def test_mismatched_job_rejected_even_after_valid_native_domain_acquisition(self):
        self.native._acquire()
        receipt = self._candidate_receipt()
        receipt["chain"]["job_id"] = "9999999"
        packet = review(self._journey(), receipt, "controlled-test-receipt")
        self.assertFalse(packet["eligible_for_step25_acceptance_review"])
        self.assertEqual(packet["disposition"], "SEPARATE_EVIDENCE_CANNOT_PROMOTE_STEP25")


if __name__ == "__main__":
    unittest.main()
