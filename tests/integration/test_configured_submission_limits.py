"""Configured limits govern durable admission without performing any submission."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx
from sqlalchemy import func, select, update

from fixtures.mock_server import create_mock_app
from packages.domain.safety import Policy
from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.applications.mock_adapter import _authorize
from services.applications import submission_admission
from services.applications.submission_admission import ROUTE_CHECKED, authorize_submission
from services.discovery import pipeline
from services.documents.generate import prepare
from tests.integration.test_spine import PROFILE


KEYS = ("MJOBS_SUBMISSION_HOURLY_LIMIT", "MJOBS_SUBMISSION_DAILY_LIMIT",
        "MJOBS_SUBMISSION_COMPANY_LIMIT")


class ConfiguredSubmissionLimitTests(unittest.TestCase):
    def _new_store(self):
        store = Store(f"sqlite:///{(self.root / 'caps.db').as_posix()}")
        store.migrate()
        return store

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-submission-caps-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = self._new_store()
        self.addCleanup(self.store.engine.dispose)
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(dict(PROFILE))
        origin = "http://127.0.0.1:18741"
        with TestClient(create_mock_app(), base_url=origin) as fixture:
            def fixture_get(request):
                self.assertEqual(request.method, "GET")
                self.assertEqual(str(request.url.copy_with(path="/", query=None)), origin + "/")
                response = fixture.get(str(request.url), follow_redirects=False)
                return httpx.Response(response.status_code, headers=dict(response.headers),
                                      content=response.content)

            with patch.object(pipeline, "SourceTransport", return_value=httpx.MockTransport(fixture_get)):
                pipeline.discover(self.store, origin, "fixture")
        self.applications = []
        for job in self.store.jobs("fixture")[:2]:
            identifier = prepare(self.store, job["id"], "fixture", self.root)
            self.store.transition(identifier, ["PREPARED"], "READY_TO_SUBMIT")
            self.applications.append(identifier)
        self.assertEqual(len(self.applications), 2)

    def test_zero_each_cap_blocks_actual_mock_admission_without_claiming(self):
        for key, reason in zip(KEYS, ("HOURLY_LIMIT_REACHED", "DAILY_LIMIT_REACHED", "COMPANY_LIMIT_REACHED")):
            with self.subTest(setting=key), patch.dict(os.environ, {
                    **dict.fromkeys(KEYS, "10000"), key: "0"}):
                decision = _authorize(self.store, self.applications[0], 100)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reasons, (reason,))
                self.assertEqual(self.store.application(self.applications[0])["state"], "READY_TO_SUBMIT")
        with self.store.engine.connect() as connection:
            self.assertEqual(connection.execute(select(func.count()).select_from(m.audit).where(
                m.audit.c.action == "SUBMITTING")).scalar_one(), 0)

    def test_configured_hourly_cap_serializes_two_distinct_application_admissions(self):
        self._assert_concurrent_admissions(KEYS[0], "HOURLY_LIMIT_REACHED")

    def test_configured_daily_cap_serializes_admissions_across_companies(self):
        self._assert_concurrent_admissions(KEYS[1], "DAILY_LIMIT_REACHED", distinct_companies=True)

    def test_configured_company_cap_serializes_distinct_jobs_at_one_company(self):
        self._assert_concurrent_admissions(KEYS[2], "COMPANY_LIMIT_REACHED")

    def _assert_concurrent_admissions(self, limit_key, expected_reason, *, distinct_companies=False):
        applications = [self.store.application(identifier) for identifier in self.applications]
        self.assertEqual({row["profile_id"] for row in applications}, {"fixture"})
        self.assertEqual({row["target"] for row in applications}, {"MOCK"})
        self.assertEqual({row["state"] for row in applications}, {"READY_TO_SUBMIT"})
        job_ids = {row["job_id"] for row in applications}
        self.assertEqual(len(job_ids), 2)
        with self.store.engine.begin() as connection:
            if distinct_companies:
                upsert(connection, m.companies, {
                    "id": "second-fixture-company",
                    "name": "Second Fictional Company",
                    "domain": "http://second.fixture.test",
                })
                connection.execute(update(m.jobs).where(
                    m.jobs.c.id == applications[1]["job_id"]
                ).values(company_id="second-fixture-company"))
            company_ids = set(connection.execute(select(m.jobs.c.company_id).where(
                m.jobs.c.id.in_(job_ids))).scalars())
        self.assertNotIn(None, company_ids)
        self.assertEqual(len(company_ids), 2 if distinct_companies else 1)

        start = Barrier(2, timeout=5)

        def contend(identifier):
            start.wait()
            return authorize_submission(self.store, identifier, 100)

        limits = {**dict.fromkeys(KEYS, "10000"), limit_key: "1"}
        with (
            patch.dict(os.environ, limits),
            patch.object(submission_admission, "resolve_aggregator_redirect",
                         side_effect=AssertionError("Unexpected route check")) as route_check,
            patch.object(httpx.Client, "send",
                         side_effect=AssertionError("Unexpected HTTP request")) as http_send,
            patch("socket.socket", side_effect=AssertionError("Unexpected Python socket")) as socket_open,
        ):
            with ThreadPoolExecutor(max_workers=2) as pool:
                contenders = {identifier: pool.submit(contend, identifier) for identifier in self.applications}
                decisions = {identifier: future.result(timeout=30) for identifier, future in contenders.items()}
            route_check.assert_not_called()
            http_send.assert_not_called()
            socket_open.assert_not_called()

        self.assertEqual(sum(decision.allowed for decision in decisions.values()), 1)
        winner = next(identifier for identifier, decision in decisions.items() if decision.allowed)
        loser = next(identifier for identifier, decision in decisions.items() if not decision.allowed)
        self.assertEqual(decisions[loser].reasons, (expected_reason,))
        reopened = Store(self.store.url)
        try:
            claimed = reopened.application(winner)
            denied = reopened.application(loser)
            self.assertEqual(claimed["state"], "SUBMITTING")
            self.assertIsNotNone(claimed["submitted_at"])
            self.assertEqual(denied["state"], "READY_TO_SUBMIT")
            self.assertIsNone(denied["submitted_at"])
            with reopened.engine.connect() as connection:
                admission_events = connection.execute(select(m.audit.c.entity_id, m.audit.c.action).where(
                    m.audit.c.action.in_(("SUBMITTING", ROUTE_CHECKED)))).all()
            self.assertEqual(admission_events, [(winner, "SUBMITTING")])
        finally:
            reopened.engine.dispose()

    def test_configured_caps_use_existing_rolling_and_company_durable_counters(self):
        first, second = (self.store.application(identifier) for identifier in self.applications)
        with self.store.engine.begin() as connection:
            company_id = connection.execute(select(m.jobs.c.company_id).where(
                m.jobs.c.id == first["job_id"])).scalar_one()
            connection.execute(update(m.jobs).where(m.jobs.c.id == second["job_id"]).values(
                company_id=company_id))
        for key, age, reason in (
                (KEYS[0], timedelta(minutes=30), "HOURLY_LIMIT_REACHED"),
                (KEYS[1], timedelta(hours=2), "DAILY_LIMIT_REACHED"),
                (KEYS[2], timedelta(days=2), "COMPANY_LIMIT_REACHED")):
            with self.subTest(setting=key):
                with self.store.engine.begin() as connection:
                    connection.execute(update(m.applications).where(
                        m.applications.c.id == first["id"]).values(
                            state="CONFIRMED", submitted_at=(datetime.now(timezone.utc) - age).isoformat()))
                with patch.dict(os.environ, {**dict.fromkeys(KEYS, "10000"), key: "1"}):
                    decision = authorize_submission(self.store, second["id"], 100)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reasons, (reason,))
                self.assertEqual(self.store.application(second["id"])["state"], "READY_TO_SUBMIT")

    def test_explicit_internal_policy_retains_existing_override_semantics(self):
        with patch.dict(os.environ, dict.fromkeys(KEYS, "0")):
            decision = authorize_submission(self.store, self.applications[0], 100, policy=Policy())
        self.assertTrue(decision.allowed)

    def test_configured_caps_cannot_enable_external_submission(self):
        identifier = self.applications[0]
        with self.store.engine.begin() as connection:
            connection.execute(update(m.applications).where(
                m.applications.c.id == identifier).values(target="REAL"))
        with patch.dict(os.environ, dict.fromkeys(KEYS, "10000")):
            decision = authorize_submission(self.store, identifier, 100)
        self.assertFalse(decision.allowed)
        self.assertIn("EXTERNAL_SUBMISSION_DISABLED", decision.reasons)
        self.assertEqual(self.store.application(identifier)["state"], "READY_TO_SUBMIT")


@unittest.skipUnless(os.environ.get("MJOBS_TEST_POSTGRES_URL"),
                     "Set MJOBS_TEST_POSTGRES_URL to an isolated disposable PostgreSQL database")
class ConfiguredSubmissionLimitPostgresTests(ConfiguredSubmissionLimitTests):
    from tests.integration.test_lever_form_review_flow import LeverFormReviewPostgresFlowTests as _Fixture
    _new_store = _Fixture._new_store
    _drop_schema = _Fixture._drop_schema


if __name__ == "__main__":
    unittest.main()
