"""Captured saved-search result contracts on disposable PostgreSQL schemas."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import OperationalError

from packages.persistence import models as m
from packages.persistence.store import Store
from tests.integration import test_saved_search_match_snapshots as contract
from tests.integration.test_lever_form_review_flow import _disposable_postgres_url


POSTGRES_URL = os.environ.get("MJOBS_AI_EVALUATION_POSTGRES_URL")


@unittest.skipUnless(POSTGRES_URL, "Requires disposable loopback MJOBS_AI_EVALUATION_POSTGRES_URL")
class SavedSearchMatchSnapshotPostgreSQLTests(unittest.TestCase):
    def setUp(self):
        url = _disposable_postgres_url(POSTGRES_URL)
        schema = "mjobs_search_matches_" + uuid4().hex
        admin = create_engine(url, connect_args={
            "connect_timeout": 5,
            "options": "-clock_timeout=5000 -cstatement_timeout=30000",
        })
        self.addCleanup(admin.dispose)
        with admin.begin() as connection:
            connection.execute(text('CREATE SCHEMA "' + schema + '"'))

        def drop_schema():
            with admin.begin() as connection:
                connection.execute(text('DROP SCHEMA "' + schema + '" CASCADE'))

        self.addCleanup(drop_schema)
        database_url = url.update_query_dict({
            "options": "-csearch_path=" + schema + " -clock_timeout=5000 -cstatement_timeout=30000",
        }).render_as_string(hide_password=False)

        class PostgreSQLStore(Store):
            def __init__(self, ignored):
                super().__init__(database_url)

            def migrate(self):
                from packages.persistence import resume_outcomes, resume_workspace  # noqa: F401

                m.metadata.create_all(self.engine)

        self.case = contract.SavedSearchMatchSnapshotTests()
        # Register before setup so partial setup failures still close connections
        # and remove the temporary directory before the isolated schema is dropped.
        self.addCleanup(self.case.doCleanups)
        with patch.object(contract, "Store", PostgreSQLStore):
            self.case.setUp()
        self.assertEqual(self.case.store.engine.dialect.name, "postgresql")

    def test_overlapping_search_results_and_current_readback(self):
        self.case.test_existing_scorer_persists_overlapping_searches_without_global_changes()

    def test_concurrent_identical_publication_and_durable_replay(self):
        case = self.case
        context, rows = case._batch()
        start = Barrier(2)

        def submit():
            start.wait(timeout=5)
            return case.results.persist_captured_results(
                case.store, context=context, request_id="postgres-same-delivery",
                evaluated_at=case.at, results=rows,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(submit) for _ in range(2)]
            receipts = [future.result(timeout=15) for future in futures]
        self.assertEqual(len({row["snapshot_id"] for row in receipts}), 1)
        self.assertEqual(sorted(row["replayed"] for row in receipts), [False, True])
        self.assertEqual(case._counts(), (1, 1))
        # Close the publishing pool and read through a new Store/connection.
        case.store.engine.dispose()
        reopened = Store(case.store.url)
        self.addCleanup(reopened.engine.dispose)
        current = case.results.read_latest_captured_results(reopened, "fixture", "search-a")
        self.assertEqual(current, {key: value for key, value in receipts[0].items()
                                  if key != "replayed"})
        replay = case.results.persist_captured_results(
            reopened, context=context, request_id="postgres-same-delivery",
            evaluated_at=case.at, results=rows,
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["snapshot_id"], current["snapshot_id"])
        self.assertEqual(case._counts(), (1, 1))

    def test_revoked_profile_inputs_refuse_publication_and_current_read(self):
        self.case.test_revoked_profile_facts_block_stale_write_and_current_read()

    def test_changed_job_inputs_refuse_publication_and_current_read(self):
        self.case.test_job_input_changes_reject_new_publication_and_current_read()

    def test_current_read_holds_shared_job_lock_until_snapshot_closes(self):
        case = self.case
        saved = case._persist()
        real_jobs_match = case.results._jobs_match
        observed = []

        def check_while_read_holds_locks(connection, results, *, shared=False):
            real_jobs_match(connection, results, shared=shared)
            self.assertTrue(shared)
            self.assertEqual(connection.get_isolation_level(), "REPEATABLE READ")
            # This separate connection must be blocked by the real reader's row
            # lock. No sleeps or assumed thread scheduling establish the proof.
            with self.assertRaises(OperationalError) as caught:
                with case.store.engine.begin() as writer:
                    writer.exec_driver_sql("SET LOCAL lock_timeout = '250ms'")
                    writer.execute(m.jobs.update().where(m.jobs.c.id == "shared-job").values(
                        description="Must not replace the row during current readback.",
                    ))
            self.assertEqual(getattr(caught.exception.orig, "sqlstate", None), "55P03")
            observed.append(True)

        with patch.object(case.results, "_jobs_match", check_while_read_holds_locks):
            actual = case.results.read_latest_captured_results(case.store, "fixture", "search-a")
        self.assertEqual(observed, [True])
        self.assertEqual(actual, {key: value for key, value in saved.items() if key != "replayed"})
        # The reader's exit releases its locks. The same update can now commit,
        # after which a new current read must refuse the stale captured batch.
        with case.store.engine.begin() as connection:
            changed = connection.execute(m.jobs.update().where(m.jobs.c.id == "shared-job").values(
                description="Changed after readback completed.",
            ))
            self.assertEqual(changed.rowcount, 1)
        with case.store.engine.connect() as connection:
            self.assertEqual(connection.scalar(select(m.jobs.c.description).where(
                m.jobs.c.id == "shared-job",
            )), "Changed after readback completed.")
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_JOB_INPUTS_STALE"):
            case.results.read_latest_captured_results(case.store, "fixture", "search-a")
        self.assertEqual(case._counts(), (1, 1))
