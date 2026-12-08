"""Profile changes revoke old Lever intents in the same database commit."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from sqlalchemy import select

from packages.persistence import models as m
from packages.persistence.store import Store
from tests.integration.test_spine import PROFILE


class LeverProfileRevocationTests(unittest.TestCase):
    def test_unchanged_round_trip_preserves_version(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(f"sqlite:///{(Path(directory) / 'noop.db').as_posix()}")
            try:
                store.migrate()
                initial = store.save_profile(deepcopy(PROFILE))
                self.assertEqual(store.save_profile(store.profile('fixture')), initial)
                edited = deepcopy(store.profile('fixture'))
                edited['preferences']['career_goals'] = 'Different goal'
                self.assertNotEqual(store.save_profile(edited), initial)
            finally:
                store.engine.dispose()

    def test_durable_profile_edits_change_version(self):
        edits = {
            "contact_identity": lambda profile: profile.update(name="Alex Updated"),
            "career_fact": lambda profile: profile["facts"][0].update(text="Updated Python experience"),
            "reusable_answer": lambda profile: profile["answers"][0].update(text="Updated answer"),
        }
        for label, edit in edits.items():
            with self.subTest(field=label), tempfile.TemporaryDirectory() as directory:
                store = Store(f"sqlite:///{(Path(directory) / 'change.db').as_posix()}")
                try:
                    store.migrate()
                    initial = store.save_profile(deepcopy(PROFILE))
                    changed = deepcopy(store.profile("fixture"))
                    edit(changed)
                    updated = store.save_profile(changed)
                    self.assertNotEqual(updated, initial)
                finally:
                    store.engine.dispose()

    def test_changed_profile_revokes_only_its_old_pending_intents(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(f"sqlite:///{(Path(directory) / 'revoke.db').as_posix()}")
            try:
                store.migrate()
                store.save_profile(deepcopy(PROFILE))
                store.save_profile(dict(deepcopy(PROFILE), id="other", email="other@example.test"))
                original = store.profile("fixture")
                other = store.profile("other")
                # Only this isolated fixture seeds orphan pending ledger rows:
                # production staging must never bypass referential integrity.
                with store.engine.connect() as connection:
                    connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
                    connection.commit()
                    with connection.begin():
                        for profile, identifier in ((original, "fixture"), (other, "other")):
                            connection.execute(m.lever_bootstrap_pending_intents.insert().values(
                                id=f"intent-{identifier}", request_id=f"request-{identifier}",
                                request_revision=1, operation_id=f"operation-{identifier}",
                                operation_attempt=1, profile_id=identifier,
                                profile_version=profile["version"], source_id="source",
                                source_sha256="a" * 64, binding_sha256="b" * 64,
                                intent={"authority": "PENDING_ONLY"}, state="PENDING",
                                created_at="2026-11-17T00:00:00Z"))
                    connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                    connection.commit()
                changed = deepcopy(store.profile("fixture"))
                changed["preferences"]["career_goals"] = "A new career direction"
                store.save_profile(changed)
                with store.engine.connect() as connection:
                    states = dict(connection.execute(select(
                        m.lever_bootstrap_pending_intents.c.profile_id,
                        m.lever_bootstrap_pending_intents.c.state)).all())
                self.assertEqual(states, {"fixture": "REVOKED", "other": "PENDING"})
            finally:
                store.engine.dispose()


if __name__ == "__main__":
    unittest.main()
