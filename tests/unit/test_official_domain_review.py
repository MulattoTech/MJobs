"""No-network checks for step-25 review lineage isolation."""
import unittest

from cli.official_domain_review import review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.journey = {
            "run_id": "fixture-run",
            "result": "PARTIAL",
            "employer_discovery_lineage": {"job_ids": ["fixture-job"]},
            "steps": [{"number": 25, "observation": {
                "status": "PARTIAL", "evidence_kind": "CONTROLLED_FIXTURE"}}],
        }
        self.receipt = {
            "kind": "READ_ONLY_CANDIDATE_CORROBORATION",
            "state": "CANDIDATE_CORROBORATED",
            "acceptance_status": "NOT_REVIEWED",
            "external_submission_enabled": False,
            "chain": {"employer_domain": "example.org", "job_id": "other-job"},
        }

    def test_external_job_is_not_eligible(self):
        packet = review(self.journey, self.receipt, "abc")
        self.assertFalse(packet["eligible_for_step25_acceptance_review"])
        self.assertEqual(packet["disposition"], "SEPARATE_EVIDENCE_CANNOT_PROMOTE_STEP25")
        self.assertEqual(packet["step_status_unchanged"], "PARTIAL")

    def test_same_job_different_run_is_not_eligible(self):
        self.receipt["chain"]["job_id"] = "fixture-job"
        self.assertFalse(review(self.journey, self.receipt, "abc")["eligible_for_step25_acceptance_review"])

    def test_invalid_receipt_not_eligible_even_if_lineage_matches(self):
        self.receipt["chain"]["job_id"] = "fixture-job"
        self.receipt["run_id"] = "fixture-run"
        self.receipt["state"] = "NOT_VERIFIED"
        self.assertFalse(review(self.journey, self.receipt, "abc")["eligible_for_step25_acceptance_review"])

    def test_matching_lineage_only_eligible_for_review(self):
        self.receipt["chain"]["job_id"] = "fixture-job"
        self.receipt["run_id"] = "fixture-run"
        packet = review(self.journey, self.receipt, "abc")
        self.assertTrue(packet["eligible_for_step25_acceptance_review"])
        self.assertEqual(packet["disposition"], "REQUIRES_INTEGRATION_OWNER_REVIEW")
        self.assertEqual(packet["step_status_unchanged"], "PARTIAL")

    def test_missing_run_identity_cannot_match(self):
        self.journey["run_id"] = None
        self.receipt["run_id"] = None
        self.receipt["chain"]["job_id"] = "fixture-job"
        packet = review(self.journey, self.receipt, "abc")
        self.assertFalse(packet["checks"]["same_run_id"])
        self.assertFalse(packet["eligible_for_step25_acceptance_review"])

    def test_command_cannot_overwrite_journey_or_previous_receipt(self):
        import json
        import tempfile
        from pathlib import Path

        from cli.official_domain_review import main
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            journey = root / "journey.json"
            preflight = root / "preflight.json"
            output = root / "packet.json"
            journey.write_text(json.dumps(self.journey), encoding="utf-8")
            preflight.write_text(json.dumps(self.receipt), encoding="utf-8")
            for destination in (journey, preflight):
                before = destination.read_bytes()
                with self.assertRaises(FileExistsError):
                    main(["--journey", str(journey), "--preflight", str(preflight),
                          "--output", str(destination)])
                self.assertEqual(destination.read_bytes(), before)
            self.assertEqual(main(["--journey", str(journey), "--preflight", str(preflight),
                                   "--output", str(output)]), 0)
            self.assertEqual(json.loads(output.read_text())["step_status_unchanged"], "PARTIAL")
            before = output.read_bytes()
            with self.assertRaises(FileExistsError):
                main(["--journey", str(journey), "--preflight", str(preflight),
                      "--output", str(output)])
            self.assertEqual(output.read_bytes(), before)


    def test_packet_omits_employer_domain_and_preserves_lineage(self):
        import copy
        import json

        marker = "employer-only.example"
        scenarios = (
            ("text", marker),
            ("nested", {"domain": marker}),
            ("list", [marker]),
            ("null", None),
            ("empty", ""),
            ("boolean", True),
            ("absent", None),
        )
        for name, value in scenarios:
            with self.subTest(scenario=name):
                receipt = copy.deepcopy(self.receipt)
                receipt["run_id"] = "fixture-run"
                receipt["chain"]["job_id"] = "fixture-job"
                if name == "absent":
                    receipt["chain"].pop("employer_domain")
                else:
                    receipt["chain"]["employer_domain"] = value
                before_receipt = copy.deepcopy(receipt)
                before_journey = copy.deepcopy(self.journey)

                packet = review(self.journey, receipt, "a" * 64)

                self.assertIsNone(packet["external_employer_domain"])
                self.assertIs(packet["external_employer_domain_omitted"], True)
                self.assertNotIn(marker, json.dumps(packet, sort_keys=True))
                self.assertEqual(packet["external_receipt_sha256"], "a" * 64)
                self.assertEqual(packet["checks"], {
                    "bounded_candidate_receipt": True,
                    "same_fixture_job_id": True,
                    "same_run_id": True,
                })
                self.assertTrue(packet["eligible_for_step25_acceptance_review"])
                self.assertEqual(packet["disposition"], "REQUIRES_INTEGRATION_OWNER_REVIEW")
                self.assertEqual(packet["step_status_unchanged"], "PARTIAL")
                self.assertEqual(packet["journey_result_unchanged"], "PARTIAL")
                self.assertEqual(receipt, before_receipt)
                self.assertEqual(self.journey, before_journey)

    def test_command_does_not_duplicate_employer_domain_in_packet_or_stdout(self):
        import copy
        import hashlib
        import io
        import json
        import tempfile
        from contextlib import redirect_stdout
        from pathlib import Path

        from cli.official_domain_review import main

        marker = "employer-only.example"
        receipt = copy.deepcopy(self.receipt)
        receipt["run_id"] = "fixture-run"
        receipt["chain"] = {"job_id": "fixture-job", "employer_domain": marker}
        with tempfile.TemporaryDirectory(prefix="official-domain-review-") as directory:
            root = Path(directory)
            journey = root / "journey.json"
            preflight = root / "preflight.json"
            output = root / "packet.json"
            journey.write_text(json.dumps(self.journey), encoding="utf-8")
            preflight.write_text(json.dumps(receipt), encoding="utf-8")
            source_bytes = {path: path.read_bytes() for path in (journey, preflight)}
            stdout = io.StringIO()

            with redirect_stdout(stdout):
                self.assertEqual(main([
                    "--journey", str(journey), "--preflight", str(preflight),
                    "--output", str(output),
                ]), 0)

            packet_bytes = output.read_bytes()
            packet = json.loads(packet_bytes)
            self.assertNotIn(marker.encode(), packet_bytes)
            self.assertNotIn(marker, stdout.getvalue())
            self.assertIsNone(packet["external_employer_domain"])
            self.assertIs(packet["external_employer_domain_omitted"], True)
            self.assertEqual(
                packet["external_receipt_sha256"],
                hashlib.sha256(source_bytes[preflight]).hexdigest(),
            )
            self.assertTrue(packet["eligible_for_step25_acceptance_review"])
            self.assertEqual(packet["disposition"], "REQUIRES_INTEGRATION_OWNER_REVIEW")
            self.assertEqual(packet["step_status_unchanged"], "PARTIAL")
            self.assertEqual(
                {path: path.read_bytes() for path in source_bytes},
                source_bytes,
            )


if __name__ == "__main__":
    unittest.main()
