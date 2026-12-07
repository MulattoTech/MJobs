"""Real PostgreSQL preference/refresh ordering in a disposable owned schema."""
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, select, text, update
from sqlalchemy.engine import make_url

from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.company_discovery.sources import upsert_company_job_source

POSTGRES_URL = os.environ.get("MJOBS_TEST_POSTGRES_URL")


@unittest.skipUnless(POSTGRES_URL, "Set MJOBS_TEST_POSTGRES_URL to a disposable loopback mjobs_test database")
class CompanySourceControlsPostgreSQLTests(unittest.TestCase):
    def setUp(self):
        url = make_url(POSTGRES_URL)
        if (not url.drivername.startswith("postgresql")
                or url.host not in ("localhost", "127.0.0.1", "::1")
                or not url.database
                or not (url.database == "mjobs_test" or url.database.startswith("mjobs_test_"))):
            raise RuntimeError("Disposable loopback mjobs_test PostgreSQL database required")
        self.schema = "mjobs_source_controls_" + uuid4().hex
        self.admin = create_engine(url)
        self.addCleanup(self.cleanup_schema)
        with self.admin.begin() as connection:
            connection.execute(text('CREATE SCHEMA "' + self.schema + '"'))
        scoped = url.update_query_dict({
            "options": "-csearch_path=" + self.schema + " -clock_timeout=5000 -cstatement_timeout=30000",
        })
        database_url = scoped.render_as_string(hide_password=False)
        with patch.dict(os.environ, {"MJOBS_DATABASE_URL": database_url}):
            command.upgrade(Config("alembic.ini"), "head")
        self.store = Store(database_url)
        self.addCleanup(self.store.engine.dispose)
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {"id": "controls-fixture", "name": "Fixture", "domain": ""})
        self.arguments = {
            "company_id": "controls-fixture", "provider": "remotive", "tenant_identifier": "default",
            "public_api_url": "https://remotive.com/api/remote-jobs", "collection_strategy": "PUBLIC_JSON",
        }
        self.source = upsert_company_job_source(self.store, **self.arguments)

    def cleanup_schema(self):
        try:
            with self.admin.begin() as connection:
                connection.execute(text('DROP SCHEMA IF EXISTS "' + self.schema + '" CASCADE'))
        finally:
            self.admin.dispose()

    def test_refresh_waits_for_user_choice_and_preserves_committed_controls(self):
        reached_read = threading.Event()
        completed = threading.Event()

        def observe(_connection, _cursor, statement, _parameters, _context, _many):
            normalized = " ".join(statement.lower().split())
            if (threading.current_thread().name.startswith("source-control-refresh")
                    and normalized.startswith("select company_sources.id,")
                    and "where company_sources.id =" in normalized):
                reached_read.set()

        event.listen(self.store.engine, "before_cursor_execute", observe)
        self.addCleanup(event.remove, self.store.engine, "before_cursor_execute", observe)
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="source-control-refresh") as pool:
            with self.store.engine.begin() as connection:
                connection.execute(select(m.company_sources).where(
                    m.company_sources.c.id == self.source["id"],
                ).with_for_update()).one()
                connection.execute(update(m.company_sources).where(
                    m.company_sources.c.id == self.source["id"],
                ).values(enabled=False, priority="USER_PINNED"))
                future = pool.submit(
                    upsert_company_job_source, self.store, **self.arguments, preserve_controls=True,
                    enabled=True, priority="NORMAL", last_validation="2026-12-07T00:00:00+00:00",
                )
                future.add_done_callback(lambda _future: completed.set())
                self.assertTrue(reached_read.wait(3), "Refresh did not reach the source-row read")
                self.assertFalse(completed.wait(0.2), "Refresh bypassed the active control transaction")
            result = future.result(timeout=6)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["priority"], "USER_PINNED")
        self.assertEqual(result["last_validation"], "2026-12-07T00:00:00+00:00")
