"""Execute the new migration in isolated SQLite fixtures, including downgrade guards."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from packages.persistence import models as m
from packages.persistence.store import Store


class SavedSearchMatchMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-search-results-migration-")
        self.addCleanup(self.temp.cleanup)
        self.store = Store(f"sqlite:///{(Path(self.temp.name) / 'migration.db').as_posix()}")
        self.addCleanup(self.store.engine.dispose)
        path = Path(__file__).resolve().parents[2] / "migrations/versions/20261210ss01_saved_search_match_snapshots.py"
        self.assertTrue(path.is_file(), "Versioned result-storage migration is absent")
        spec = importlib.util.spec_from_file_location("selected_search_result_migration_under_test", path)
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        with self.store.engine.begin() as connection:
            m.profiles.create(connection)
            connection.execute(m.profiles.insert().values(
                id="fixture", name="Synthetic", email="fixture@example.test", version="a" * 64,
            ))
            with Operations.context(MigrationContext.configure(connection)):
                self.migration.upgrade()

    def _snapshot(self, connection, *, snapshot_id="snapshot", request_id="request", sequence=1):
        connection.execute(text(
            "INSERT INTO selected_search_match_snapshots "
            "(id, profile_id, search_profile_id, profile_version, context, context_sha256, "
            "request_id, sequence, evaluated_at, batch_sha256, result_count, created_at) "
            "VALUES (:id, 'fixture', 'search', :version, '{}', :digest, :request, :sequence, "
            "'2026-12-01T12:00:00+00:00', :digest, 0, '2026-12-01T12:00:00+00:00')"
        ), {"id": snapshot_id, "version": "a" * 64, "digest": "b" * 64,
            "request": request_id, "sequence": sequence})

    def test_upgrade_has_identity_constraints_and_correct_existing_parent(self):
        self.assertEqual(self.migration.down_revision, "20261117lv01")
        with self.store.engine.begin() as connection:
            names = set(inspect(connection).get_table_names())
            self.assertEqual(names, {"career_profiles", "selected_search_match_snapshots", "selected_search_match_results"})
            self._snapshot(connection)
            with self.assertRaises(IntegrityError):
                with connection.begin_nested():
                    self._snapshot(connection, snapshot_id="different", request_id="request", sequence=2)
            with self.assertRaises(IntegrityError):
                with connection.begin_nested():
                    self._snapshot(connection, snapshot_id="different", request_id="other", sequence=1)
            with self.assertRaises(IntegrityError):
                with connection.begin_nested():
                    connection.execute(text(
                        "INSERT INTO selected_search_match_results "
                        "(id, snapshot_id, job_id, job_input_sha256, score, missing, components) "
                        "VALUES ('bad-score', 'snapshot', 'job', :digest, 101, '[]', '{}')"
                    ), {"digest": "c" * 64})

    def test_empty_downgrade_removes_only_new_tables(self):
        with self.store.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                self.migration.downgrade()
            self.assertEqual(inspect(connection).get_table_names(), ["career_profiles"])

    def test_populated_downgrade_refuses_without_losing_history(self):
        with self.store.engine.begin() as connection:
            self._snapshot(connection)
        with self.store.engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                with self.assertRaisesRegex(RuntimeError, "Refusing to discard saved-search match history"):
                    self.migration.downgrade()
            self.assertEqual(connection.scalar(text("SELECT COUNT(*) FROM selected_search_match_snapshots")), 1)
            self.assertIn("selected_search_match_results", inspect(connection).get_table_names())


if __name__ == "__main__":
    unittest.main()
