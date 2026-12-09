"""The controlled probe emits a fresh same-run candidate, not acceptance."""
import unittest
from cli.step25_controlled_probe import run_probe


class ControlledProbeTests(unittest.TestCase):
    def test_fresh_probe_preserves_acceptance_boundary(self):
        first = run_probe()
        second = run_probe()
        self.assertNotEqual(first["run_id"], second["run_id"])
        for receipt in (first, second):
            self.assertEqual(receipt["kind"], "ISOLATED_NATIVE_DOMAIN_PROBE")
            self.assertEqual(receipt["evidence_kind"], "SYNTHETIC_HTTP_AND_ISOLATED_STORE")
            self.assertFalse(receipt["external_submission_enabled"])
            self.assertEqual(receipt["acceptance_status"], "NOT_REVIEWED")
            self.assertTrue(receipt["observation"]["candidate_proof_complete"])


if __name__ == "__main__":
    unittest.main()
