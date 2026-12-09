"""Bridge persisted native domain provenance into a read-only step-25 candidate.

The HTTP boundary and SQLite store are controlled by the existing integration
fixture. No live ATS interaction, acceptance rewrite, or production mutation.
"""
import unittest

from sqlalchemy import select

from cli.acceptance_verified_domain import observe_native_domain
from packages.persistence import models as m
from tests.integration import test_official_domain_canonical_apply_proof as native_suite


class PersistedNativeDomainObservationTests(unittest.TestCase):
    def setUp(self):
        self.native = native_suite.OfficialDomainCanonicalApplyProofTests()
        self.native.setUp()
        self.addCleanup(self.native.doCleanups)
        self.addCleanup(self.native.tearDown)

    def _persisted(self):
        with self.native.case.store.engine.connect() as db:
            domain = dict(db.execute(select(m.company_domains)).mappings().one())
            request = dict(db.execute(select(m.company_discovery_requests)).mappings().one())
            audit = dict(db.execute(select(m.audit).where(
                m.audit.c.action == "COMPANY_DOMAIN_ACQUIRED")).mappings().one())
        job = {
            "id": request["trigger_job_id"],
            "company_id": request["company_id"],
            "requisition": self.native.proof["native_job_id"],
        }
        run = {
            "run_id": "controlled-native-domain",
            "employer_discovery_lineage": {"job_ids": [job["id"]]},
            "native_verification": {
                "run_id": "controlled-native-domain",
                "request_id": request["id"],
                "native_job_id": self.native.proof["native_job_id"],
                "snapshot_sha256": self.native.proof["snapshot_sha256"],
            },
        }
        return job, domain, request, audit, run

    def test_persisted_acquisition_yields_reviewable_candidate(self):
        self.native._acquire()
        job, domain, request, audit, run = self._persisted()
        candidate = observe_native_domain(job=job, domain=domain,
            request=request, audit=audit, run=run)
        self.assertEqual(candidate["acceptance_status"], "NOT_REVIEWED")
        self.assertTrue(candidate["candidate_proof_complete"], candidate["checks"])

    def test_unrelated_trigger_job_cannot_be_reviewed(self):
        self.native._acquire()
        job, domain, request, audit, run = self._persisted()
        request["trigger_job_id"] = "unrelated-job"
        candidate = observe_native_domain(job=job, domain=domain,
            request=request, audit=audit, run=run)
        self.assertFalse(candidate["candidate_proof_complete"])
        self.assertFalse(candidate["checks"]["request_trigger_job"])

    def test_cross_run_evidence_cannot_be_reviewed(self):
        self.native._acquire()
        job, domain, request, audit, run = self._persisted()
        run["run_id"] = "different-run"
        candidate = observe_native_domain(job=job, domain=domain,
            request=request, audit=audit, run=run)
        self.assertFalse(candidate["candidate_proof_complete"])
        self.assertFalse(candidate["checks"]["same_run_bound"])


if __name__ == "__main__":
    unittest.main()
