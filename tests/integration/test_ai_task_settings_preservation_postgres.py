"""Restored AI task settings remain editable on disposable PostgreSQL."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, text

from packages.persistence import models as m
from packages.persistence.store import Store
from tests.integration import test_ai_seven_task_settings_acceptance as contract
from tests.integration.test_lever_form_review_flow import _disposable_postgres_url


POSTGRES_URL = os.environ.get("MJOBS_TEST_POSTGRES_URL")


@unittest.skipUnless(POSTGRES_URL, "Requires disposable loopback MJOBS_TEST_POSTGRES_URL")
class RestoredAITaskSettingsPostgreSQLTests(unittest.TestCase):
    def setUp(self):
        url = _disposable_postgres_url(POSTGRES_URL)
        self.schema = "mjobs_ai_settings_" + uuid4().hex
        self.admin = create_engine(url)
        with self.admin.begin() as connection:
            connection.execute(text('CREATE SCHEMA "' + self.schema + '"'))
        self.addCleanup(self.cleanup_schema)
        database_url = url.update_query_dict({
            "options": "-csearch_path=" + self.schema
            + " -clock_timeout=5000 -cstatement_timeout=30000",
        }).render_as_string(hide_password=False)

        class PostgreSQLTestStore(Store):
            def __init__(self, _ignored):
                super().__init__(database_url)

            def migrate(self):
                from packages.persistence import resume_workspace  # noqa: F401
                m.metadata.create_all(self.engine)

        store_patch = patch.object(contract, "Store", PostgreSQLTestStore)
        store_patch.start()
        self.addCleanup(store_patch.stop)
        self.case = contract.SevenTaskSettingsAcceptanceTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.database_url = database_url

    def cleanup_schema(self):
        try:
            with self.admin.begin() as connection:
                connection.execute(text('DROP SCHEMA "' + self.schema + '" CASCADE'))
        finally:
            self.admin.dispose()

    def test_restored_settings_preserve_row_ids_and_atomic_saves(self):
        self.case.test_restored_settings_preserve_row_ids_and_atomic_saves()


if __name__ == "__main__":
    unittest.main()
