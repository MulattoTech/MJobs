"""Profile-scoped encrypted mailbox token storage migration safety."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


class GmailVerificationMigrationTests(unittest.TestCase):
    def config(self, url):
        root = Path(__file__).resolve().parents[2]
        config = Config(str(root / "alembic.ini"))
        config.set_main_option("script_location", str(root / "migrations"))
        config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
        return config

    def test_mailbox_credentials_upgrade_and_empty_downgrade(self):
        with tempfile.TemporaryDirectory(prefix="mjobs-gmail-migration-") as directory:
            url = f"sqlite:///{(Path(directory) / 'empty.db').as_posix()}"
            config = self.config(url)
            engine = create_engine(url)
            try:
                with patch.dict(os.environ, {"MJOBS_DATABASE_URL": url}):
                    command.upgrade(config, "20261104rv01")
                    command.upgrade(config, "head")
                    self.assertIn("profile_gmail_credentials", inspect(engine).get_table_names())
                    command.downgrade(config, "20261104rv01")
                    self.assertNotIn("profile_gmail_credentials", inspect(engine).get_table_names())
            finally:
                engine.dispose()

    def test_populated_mailbox_token_downgrade_refuses_data_loss(self):
        with tempfile.TemporaryDirectory(prefix="mjobs-gmail-migration-") as directory:
            url = f"sqlite:///{(Path(directory) / 'populated.db').as_posix()}"
            config = self.config(url)
            engine = create_engine(url)
            try:
                with patch.dict(os.environ, {"MJOBS_DATABASE_URL": url}):
                    command.upgrade(config, "head")
                    with engine.begin() as connection:
                        connection.execute(text(
                            "INSERT INTO career_profiles (id, name, email, version) "
                            "VALUES ('profile', 'Synthetic', 'synthetic@example.invalid', 'v1')"
                        ))
                        connection.execute(text(
                            "INSERT INTO profile_gmail_credentials "
                            "(id, profile_id, encrypted_refresh_token, created_at, updated_at) "
                            "VALUES ('credential', 'profile', X'0102', 'now', 'now')"
                        ))
                    with self.assertRaisesRegex(RuntimeError, "Refusing to discard Gmail mailbox credentials"):
                        command.downgrade(config, "20261104rv01")
                    with engine.connect() as connection:
                        self.assertEqual(connection.execute(text(
                            "SELECT COUNT(*) FROM profile_gmail_credentials"
                        )).scalar_one(), 1)
            finally:
                engine.dispose()


if __name__ == "__main__":
    unittest.main()
