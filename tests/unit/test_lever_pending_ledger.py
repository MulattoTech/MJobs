"""Isolated Lever intent table has no implicit worker transition."""
from pathlib import Path
import tempfile
import unittest

from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError

from packages.persistence import models as m
from packages.persistence.store import Store


class LeverPendingLedgerTests(unittest.TestCase):
    def test_additive_table_is_empty_and_constrained(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(f"sqlite:///{(Path(directory) / 'lever-ledger.db').as_posix()}")
            try:
                store.migrate()
                store.bind_workspace_mode("FIXTURE")
                columns = {row["name"] for row in inspect(store.engine).get_columns(
                    "lever_bootstrap_pending_intents")}
                self.assertEqual(columns, {
                    "id", "request_id", "request_revision", "operation_id",
                    "operation_attempt", "profile_id", "profile_version",
                    "source_id", "source_sha256", "binding_sha256",
                    "intent", "state", "created_at",
                })
                with store.engine.connect() as connection:
                    self.assertEqual(connection.execute(select(
                        m.lever_bootstrap_pending_intents)).all(), [])
                # A ledger row cannot exist without valid parent references.
                with self.assertRaises(IntegrityError):
                    with store.engine.begin() as connection:
                        connection.execute(m.lever_bootstrap_pending_intents.insert().values(
                            id="intent-1", request_id="missing", request_revision=1,
                            operation_id="missing", operation_attempt=1,
                            profile_id="missing", profile_version="a" * 64,
                            source_id="source-1", source_sha256="b" * 64,
                            binding_sha256="c" * 64, intent={"authority": "PENDING_ONLY"},
                            state="PENDING", created_at="2026-11-17T00:00:00Z",
                        ))
            finally:
                store.engine.dispose()


if __name__ == "__main__":
    unittest.main()
