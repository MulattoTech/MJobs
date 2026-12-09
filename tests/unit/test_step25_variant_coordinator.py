"""Supplemental coordination cannot promote a separate proof run."""
import json
import unittest

from cli.step25_variant_coordinator import coordinate


class Step25VariantCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.journey = {"run_id": "original", "scoreboard": {
            "observed_PASS": 59, "PARTIAL": 1},
            "employer_discovery_lineage": {"job_ids": ["fictional-job"]},
            "steps": [{"number": 25, "observation": {"status": "PARTIAL"}}]}
        self.probe = {"run_id": "native-probe", "evidence_kind":
            "SYNTHETIC_HTTP_AND_ISOLATED_STORE",
            "observation": {"job_id": "native-job", "candidate_proof_complete": True}}

    def test_separate_run_not_promoted(self):
        original = json.dumps(self.journey).encode()
        packet = coordinate(original, self.probe)
        self.assertEqual(packet["baseline_step25_status"], "PARTIAL")
        self.assertEqual(packet["baseline_scoreboard_unchanged"]["observed_PASS"], 59)
        self.assertEqual(packet["disposition"], "SEPARATE_RUN_SUPPLEMENTAL_ONLY")
        self.assertFalse(packet["same_run"])
        self.assertFalse(packet["same_job"])
        self.assertFalse(packet["original_journey_modified"])
        self.assertEqual(packet["acceptance_status"], "NOT_REVIEWED")
        self.assertEqual(original, json.dumps(self.journey).encode())

    def test_missing_run_identity_is_not_same_run(self):
        self.journey["run_id"] = None
        self.probe["run_id"] = None
        self.probe["observation"]["job_id"] = "fictional-job"
        packet = coordinate(json.dumps(self.journey).encode(), self.probe)
        self.assertFalse(packet["same_run"])
        self.assertEqual(packet["disposition"], "SEPARATE_RUN_SUPPLEMENTAL_ONLY")

    def test_matching_identity_still_requires_review(self):
        self.probe["run_id"] = "original"
        self.probe["observation"]["job_id"] = "fictional-job"
        packet = coordinate(json.dumps(self.journey).encode(), self.probe)
        self.assertEqual(packet["disposition"], "REQUIRES_INTEGRATION_OWNER_REVIEW")
        self.assertEqual(packet["acceptance_status"], "NOT_REVIEWED")
        self.assertEqual(packet["baseline_step25_status"], "PARTIAL")


if __name__ == "__main__":
    unittest.main()
