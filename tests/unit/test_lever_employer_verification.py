"""Independent Lever consent lifecycle; no network calls or live enrollment."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from pydantic import ValidationError

from packages.domain.employer_verification import GREENHOUSE_RECIPROCAL
from packages.domain.lever_employer_verification import (
    DISABLED, LEVER_RECIPROCAL, LeverEmployerVerificationPreference,
    disabled_lever_preference, lever_verification_policy_snapshot,
    normalize_lever_activation,
)
from packages.domain.profile import JobPreferences
from packages.persistence.store import Store
from tests.integration.test_spine import PROFILE


def enabled(identifier=None):
    return {"version": 1, "mode": LEVER_RECIPROCAL, "activation_id": identifier}


class LeverConsentTests(unittest.TestCase):
    def test_defaults_independent_and_strict(self):
        first, second = JobPreferences(), JobPreferences()
        self.assertEqual(first.company_discovery.lever_employer_verification.model_dump(), disabled_lever_preference())
        first.company_discovery.lever_employer_verification.mode = LEVER_RECIPROCAL
        self.assertEqual(second.company_discovery.lever_employer_verification.mode, DISABLED)
        self.assertEqual(first.company_discovery.employer_verification.mode, DISABLED)
        for invalid in ({"mode": GREENHOUSE_RECIPROCAL}, {"mode": "lever"},
                        {"version": True}, {"activation_id": "A" * 32}, {"provider": "lever"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                LeverEmployerVerificationPreference.model_validate(invalid)

    def test_independent_activation_revocation_and_replay_rejection(self):
        with patch("packages.domain.lever_employer_verification.uuid4",
                   side_effect=[SimpleNamespace(hex="a" * 32), SimpleNamespace(hex="b" * 32)]):
            first = normalize_lever_activation(enabled(), company_discovery_enabled=True)
            self.assertEqual(first, enabled("a" * 32))
            self.assertEqual(normalize_lever_activation(enabled(), first,
                company_discovery_enabled=True), first)
            with self.assertRaisesRegex(ValueError, "ACTIVATION_ID_CHANGED"):
                normalize_lever_activation(enabled("c" * 32), first, company_discovery_enabled=True)
            revoked = normalize_lever_activation(disabled_lever_preference(), first,
                company_discovery_enabled=True)
            self.assertEqual(revoked, disabled_lever_preference())
            with self.assertRaisesRegex(ValueError, "ACTIVATION_ID_CHANGED"):
                normalize_lever_activation(first, revoked, company_discovery_enabled=True)
            second = normalize_lever_activation(enabled(), revoked, company_discovery_enabled=True)
            self.assertEqual(second, enabled("b" * 32))
        self.assertEqual(normalize_lever_activation(second, second,
            company_discovery_enabled=False), disabled_lever_preference())

    def test_snapshot_is_separate_and_default_denied(self):
        profile = {"id": "fixture", "version": "f" * 64, "preferences": {
            "company_discovery": {"lever_employer_verification": enabled("a" * 32)}}}
        expected = lever_verification_policy_snapshot(profile)
        self.assertEqual(expected["native_provider"], "lever")
        self.assertEqual(expected["activation_id"], "a" * 32)
        self.assertEqual(expected["mode"], LEVER_RECIPROCAL)
        self.assertIsNone(lever_verification_policy_snapshot({"preferences": {}}))
        profile["preferences"]["company_discovery"]["company_discovery_enabled"] = False
        self.assertIsNone(lever_verification_policy_snapshot(profile))
        profile["preferences"]["company_discovery"]["company_discovery_enabled"] = True
        profile["version"] = "invalid"
        with self.assertRaisesRegex(ValueError, "AUTHORIZATION_INVALID"):
            lever_verification_policy_snapshot(profile)

    def test_durable_store_survives_legacy_save_without_lever_field(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(f"sqlite:///{(Path(directory) / 'lever.db').as_posix()}")
            try:
                store.migrate()
                store.bind_workspace_mode("FIXTURE")
                store.save_profile(deepcopy(PROFILE))
                initial = store.profile("fixture")
                self.assertEqual(initial["preferences"]["company_discovery"]["lever_employer_verification"],
                                 disabled_lever_preference())
                self.assertEqual(initial["preferences"]["company_discovery"]["employer_verification"]["mode"], DISABLED)
                active = deepcopy(initial)
                active["preferences"]["company_discovery"]["lever_employer_verification"] = enabled()
                store.save_profile(active)
                saved = store.profile("fixture")
                lever_id = saved["preferences"]["company_discovery"]["lever_employer_verification"]["activation_id"]
                self.assertRegex(lever_id, "^[0-9a-f]{32}$")
                self.assertEqual(saved["preferences"]["company_discovery"]["employer_verification"]["mode"], DISABLED)
                legacy = deepcopy(saved)
                del legacy["preferences"]["company_discovery"]["lever_employer_verification"]
                store.save_profile(legacy)
                preserved = store.profile("fixture")
                self.assertEqual(preserved["preferences"]["company_discovery"]["lever_employer_verification"],
                                 saved["preferences"]["company_discovery"]["lever_employer_verification"])
                revoked = deepcopy(preserved)
                revoked["preferences"]["company_discovery"]["lever_employer_verification"] = disabled_lever_preference()
                store.save_profile(revoked)
                self.assertEqual(store.profile("fixture")["preferences"]["company_discovery"]["lever_employer_verification"],
                                 disabled_lever_preference())
                with self.assertRaisesRegex(ValueError, "ACTIVATION_ID_CHANGED"):
                    store.save_profile(saved)
                self.assertEqual(store.profile("fixture")["preferences"]["company_discovery"]["lever_employer_verification"],
                                 disabled_lever_preference())
            finally:
                store.engine.dispose()


if __name__ == "__main__":
    unittest.main()
