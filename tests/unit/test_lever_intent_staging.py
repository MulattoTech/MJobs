"""Staging is fail-closed and inert without a complete queued source binding."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from sqlalchemy import select

from packages.persistence import models as m
from packages.persistence.store import Store
from services.company_discovery.lever_intent_staging import (
    LeverIntentStagingError, stage_lever_pending_intent,
)
from tests.integration.test_spine import PROFILE


class LeverIntentStagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(f"sqlite:///{(Path(self.temp.name) / 'stage.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(deepcopy(PROFILE))
        self.pointer = "https://jobs.lever.co/example/00000000-0000-0000-0000-000000000001"
        self.employer = "https://example.org/jobs/python"

    def tearDown(self):
        self.store.engine.dispose()
        self.temp.cleanup()

    def test_missing_transaction_and_request_never_insert(self):
        with self.store.engine.connect() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "TRANSACTION_REQUIRED"):
                stage_lever_pending_intent(self.store, connection, "missing", "missing",
                                           pointer_url=self.pointer, employer_url=self.employer)
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "BINDING_CHANGED"):
                stage_lever_pending_intent(self.store, connection, "missing", "missing",
                                           pointer_url=self.pointer, employer_url=self.employer)
        with self.store.engine.connect() as connection:
            self.assertEqual(connection.execute(select(m.lever_bootstrap_pending_intents)).all(), [])

    def test_forged_queued_operation_cannot_stage_without_bound_request(self):
        with self.store.engine.begin() as connection:
            connection.execute(m.operations.insert().values(
                id="unbound", kind="COMPANY_DISCOVER", entity_id="company",
                state="QUEUED", updated_at="2026-11-17T00:00:00Z",
                attempt_count=0, params={
                    "lever_bootstrap": "LEVER_BOOTSTRAP_PENDING_V1",
                    "discovery_request_id": "missing",
                    "discovery_request_revision": 1,
                    "profile_id": "fixture",
                    "profile_version": self.store.profile("fixture")["version"],
                    "lever_pointer_url": self.pointer,
                    "lever_employer_url": self.employer}))
            with self.assertRaisesRegex(LeverIntentStagingError, "BINDING_CHANGED"):
                stage_lever_pending_intent(self.store, connection, "missing", "unbound",
                                           pointer_url=self.pointer, employer_url=self.employer)
        with self.store.engine.connect() as connection:
            self.assertEqual(connection.execute(select(m.lever_bootstrap_pending_intents)).all(), [])


if __name__ == "__main__":
    unittest.main()
