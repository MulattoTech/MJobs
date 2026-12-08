"""Pending Lever intent shape is tamper-evident but cannot grant egress."""
from copy import deepcopy
import unittest

from services.company_discovery.lever_pending_intent import (
    build_lever_pending_intent, validate_lever_pending_intent,
)
from packages.domain.lever_employer_verification import LEVER_RECIPROCAL


POSTING = "00000000-0000-0000-0000-000000000001"
POINTER = f"https://jobs.lever.co/example/{POSTING}"


def inputs():
    return {
        "profile": {"id": "fixture", "version": "a" * 64, "preferences": {
            "company_discovery": {"lever_employer_verification": {
                "version": 1, "mode": LEVER_RECIPROCAL, "activation_id": "b" * 32}}}},
        "source_id": "source-1", "source_sha256": "c" * 64,
        "company_id": "company-1", "request_id": "request-1",
        "request_revision": 2, "operation_id": "operation-1",
        "operation_attempt": 1, "posting_id": POSTING,
        "pointer_url": POINTER, "employer_url": "https://example.org/jobs/python",
    }


class LeverPendingIntentTests(unittest.TestCase):
    def test_exact_binding_never_grants_execution(self):
        current = inputs()
        intent = build_lever_pending_intent(**current)
        self.assertIsNotNone(intent)
        self.assertEqual(intent["authority"], "PENDING_ONLY")
        self.assertEqual(intent["operation_marker"], "LEVER_BOOTSTRAP_PENDING_V1")
        self.assertEqual(intent["native_url"],
                         f"https://api.lever.co/v0/postings/example/{POSTING}")
        self.assertTrue(validate_lever_pending_intent(intent, **current))
        self.assertEqual(len(intent["binding_sha256"]), 64)

    def test_changed_current_inputs_and_mutated_envelopes_rejected(self):
        current = inputs()
        original = build_lever_pending_intent(**current)
        for key, replacement in (
            ("source_sha256", "d" * 64),
            ("source_id", "source-2"),
            ("request_revision", 3),
            ("operation_attempt", 2),
            ("posting_id", "00000000-0000-0000-0000-000000000002"),
            ("employer_url", "https://example.net/jobs/python"),
        ):
            candidate = deepcopy(current)
            candidate[key] = replacement
            with self.subTest(key=key):
                self.assertFalse(validate_lever_pending_intent(original, **candidate))
        for field in ("source_sha256", "operation_marker", "authority",
                      "binding_sha256", "profile_version", "native_url"):
            tampered = deepcopy(original)
            tampered[field] = "forged"
            with self.subTest(field=field):
                self.assertFalse(validate_lever_pending_intent(tampered, **current))
        self.assertFalse(validate_lever_pending_intent({**original, "extra": True}, **current))

    def test_disabled_revoked_or_malformed_policy_denied(self):
        current = inputs()
        current["profile"]["preferences"]["company_discovery"]["lever_employer_verification"]["mode"] = "DISABLED"
        self.assertIsNone(build_lever_pending_intent(**current))
        current = inputs()
        current["profile"]["preferences"]["company_discovery"]["company_discovery_enabled"] = False
        self.assertIsNone(build_lever_pending_intent(**current))
        current = inputs()
        current["profile"]["preferences"]["company_discovery"]["lever_employer_verification"]["activation_id"] = None
        self.assertIsNone(build_lever_pending_intent(**current))
        current = inputs()
        current["request_revision"] = True
        self.assertIsNone(build_lever_pending_intent(**current))


if __name__ == "__main__":
    unittest.main()
