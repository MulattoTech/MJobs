"""MJ-REQ-260: connected, local-only email status ingestion contract."""
from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import imaplib
import smtplib
import socket
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from apps.api.email_status import create_email_status_router
from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.tracking.applications import read_application_tracking
from tests.integration.test_spine import PROFILE


class EmailStatusIngestionSustainTests(unittest.TestCase):
    """Prove the optional boundary without a mailbox, network, or submission."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="mjobs-email-status-sustain-")
        self.root = Path(self.directory.name)
        self.url = f"sqlite:///{(self.root / 'email-status.db').as_posix()}"
        self.store = Store(self.url)
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(dict(PROFILE))
        with self.store.engine.begin() as connection:
            for suffix in ("primary", "sibling"):
                company_id = f"company-{suffix}"
                job_id = f"job-{suffix}"
                route_id = f"route-{suffix}"
                upsert(connection, m.companies, {
                    "id": company_id,
                    "name": f"Synthetic {suffix.title()} Employer",
                    "domain": f"{suffix}.example.test",
                })
                upsert(connection, m.jobs, {
                    "id": job_id,
                    "company_id": company_id,
                    "requisition": f"REQ-{suffix.upper()}",
                    "title": f"Synthetic {suffix.title()} Role",
                    "description": "Fixture-only role",
                    "skills": ["Python"],
                    "location": "Remote",
                    "remote_type": "REMOTE",
                    "attributes": {"fixture": True},
                })
                upsert(connection, m.routes, {
                    "id": route_id,
                    "job_id": job_id,
                    "company_id": company_id,
                    "provider": "fixture",
                    "tenant": suffix,
                    "requisition": f"REQ-{suffix.upper()}",
                    "url": f"https://{suffix}.example.test/apply",
                })
                upsert(connection, m.applications, {
                    "id": f"application-{suffix}",
                    "job_id": job_id,
                    "route_id": route_id,
                    "profile_id": "fixture",
                    "profile_version": self.store.profile("fixture")["version"],
                    "state": "PREPARED",
                    "target": "MOCK",
                    "fact_ids": [],
                    "trace": {},
                    "document_version": 1,
                    "confirmation": None,
                    "created_at": "2026-10-24T00:00:00+00:00",
                    "submitted_at": None,
                })
        self.client = self._client(self.store)

    def tearDown(self):
        self.client.close()
        self.store.engine.dispose()
        self.directory.cleanup()

    @staticmethod
    def _client(store):
        app = FastAPI()
        app.include_router(create_email_status_router(store))
        return TestClient(app)

    @staticmethod
    def _base(application_id):
        return f"/profiles/fixture/applications/{application_id}/email-status"

    def _preview(self, application_id, content):
        response = self.client.post(self._base(application_id) + "/preview", json={
            "content": content,
            "format": "text",
        })
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(content, response.text)
        return response.json()

    def _apply(self, application_id, preview, *, request_id, status, reviewed=True):
        return self.client.post(
            self._base(application_id) + f"/{preview['preview_id']}/apply",
            json={
                "request_id": request_id,
                "status": status,
                "expected_tracking_sequence": preview["expected_tracking_sequence"],
                "reviewed": reviewed,
            },
        )

    def test_public_api_is_durable_sanitized_idempotent_and_isolated(self):
        primary = "application-primary"
        sibling = "application-sibling"
        before = {
            application_id: self.store.application(application_id)
            for application_id in (primary, sibling)
        }
        private_values = (
            "PRIVATE_EMAIL_SUBJECT_SUSTAIN_261",
            "private.sender.sustain261@example.test",
            "PRIVATE_EMAIL_BODY_SUSTAIN_261",
            "000-12-3456",
        )
        cases = (
            (
                "CONFIRMATION",
                "APPLIED",
                f"Subject: {private_values[0]}\nFrom: {private_values[1]}\n\n"
                f"Thank you for applying. We have received your application. {private_values[2]}",
            ),
            (
                "REJECTION",
                "REJECTED",
                "We regret to inform you that we will not be moving forward with your application.",
            ),
            (
                "INTERVIEW_INVITATION",
                "INTERVIEW",
                "We would like to invite you to an interview for the position.",
            ),
            (
                "RECRUITER_OUTREACH",
                "RECRUITER_CONTACT",
                "I am a recruiter reaching out about a role that may fit your experience.",
            ),
            (
                "OFFER",
                "OFFER",
                "We are pleased to offer you the position.",
            ),
        )

        with ExitStack() as guards:
            network = guards.enter_context(patch.object(
                socket, "create_connection",
                side_effect=AssertionError("network access is forbidden")))
            getaddrinfo = guards.enter_context(patch.object(
                socket, "getaddrinfo", side_effect=AssertionError("DNS access is forbidden")))
            mailbox_clients = [
                guards.enter_context(patch.object(
                    imaplib, name, side_effect=AssertionError("mailbox access is forbidden")))
                for name in ("IMAP4", "IMAP4_SSL")
            ] + [
                guards.enter_context(patch.object(
                    smtplib, name, side_effect=AssertionError("email sending is forbidden")))
                for name in ("SMTP", "SMTP_SSL")
            ]
            submit = guards.enter_context(patch(
                "services.applications.mock_adapter.apply_mock",
                side_effect=AssertionError("application submission is forbidden"),
            ))

            previews = {}
            for category, status, content in cases:
                with self.subTest(category=category):
                    preview = self._preview(primary, content)
                    self.assertEqual(preview["category"], category)
                    self.assertEqual(preview["suggested_status"], status)
                    self.assertEqual(preview["attribution"], "USER_REPORTED_EMAIL")
                    self.assertEqual(preview["expected_tracking_sequence"], 0)
                    previews[category] = preview

            sensitive = (
                f"Sensitive identifier {private_values[3]}. This is not an offer; "
                "no decision has been made."
            )
            ambiguous = self._preview(primary, sensitive)
            self.assertEqual(ambiguous["category"], "AMBIGUOUS")
            self.assertIsNone(ambiguous["suggested_status"])
            rejected = self._apply(
                primary, ambiguous, request_id="reject-sensitive-ambiguous",
                status="OFFER",
            )
            self.assertEqual(rejected.status_code, 409, rejected.text)
            self.assertEqual(rejected.json()["detail"]["code"], "EMAIL_STATUS_NOT_APPLICABLE")

            confirmation = previews["CONFIRMATION"]
            unreviewed = self._apply(
                primary, confirmation, request_id="confirm-primary-email",
                status="APPLIED", reviewed=False,
            )
            self.assertEqual(unreviewed.status_code, 422, unreviewed.text)
            applied = self._apply(
                primary, confirmation, request_id="confirm-primary-email",
                status="APPLIED",
            )
            self.assertEqual(applied.status_code, 200, applied.text)
            self.assertFalse(applied.json()["idempotent"])
            replay = self._apply(
                primary, confirmation, request_id="confirm-primary-email",
                status="APPLIED",
            )
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertTrue(replay.json()["idempotent"])
            self.assertEqual(replay.json()["sequence"], applied.json()["sequence"])

            sibling_offer = self._preview(
                sibling, "We are delighted to offer you the role.")
            sibling_applied = self._apply(
                sibling, sibling_offer, request_id="confirm-sibling-offer",
                status="OFFER",
            )
            self.assertEqual(sibling_applied.status_code, 200, sibling_applied.text)
            self.assertEqual(sibling_applied.json()["status"], "OFFER")

            self.assertEqual(
                read_application_tracking(self.store, "fixture", primary)["status"],
                "APPLIED",
            )
            self.assertEqual(
                read_application_tracking(self.store, "fixture", sibling)["status"],
                "OFFER",
            )
            network.assert_not_called()
            getaddrinfo.assert_not_called()
            for mailbox in mailbox_clients:
                mailbox.assert_not_called()
            submit.assert_not_called()

        self.client.close()
        self.store.engine.dispose()
        self.store = Store(self.url)
        self.store.migrate()
        self.client = self._client(self.store)

        primary_history = self.client.get(self._base(primary))
        sibling_history = self.client.get(self._base(sibling))
        self.assertEqual(primary_history.status_code, 200, primary_history.text)
        self.assertEqual(sibling_history.status_code, 200, sibling_history.text)
        self.assertEqual(len(primary_history.json()["items"]), 1)
        self.assertEqual(len(sibling_history.json()["items"]), 1)
        self.assertEqual(primary_history.json()["items"][0]["reported_status"], "APPLIED")
        self.assertEqual(sibling_history.json()["items"][0]["reported_status"], "OFFER")
        for history in (primary_history.json(), sibling_history.json()):
            item = history["items"][0]
            self.assertEqual(item["attribution"], "USER_REPORTED_EMAIL")
            self.assertNotIn("content", item)
            self.assertNotIn("subject", item)
            self.assertNotIn("body", item)

        with self.store.engine.connect() as connection:
            audit_rows = list(connection.execute(select(m.audit)).mappings())
            self.assertEqual(connection.execute(select(m.attempts)).all(), [])
            self.assertEqual(connection.execute(select(m.operations)).all(), [])
        serialized = repr([dict(row) for row in audit_rows])
        for private_value in private_values:
            self.assertNotIn(private_value, serialized)
            self.assertNotIn(private_value, primary_history.text)
            self.assertNotIn(private_value, sibling_history.text)
        self.assertFalse(any(row["action"] == "APPLICATION_SUBMITTED" for row in audit_rows))
        self.assertEqual(
            read_application_tracking(self.store, "fixture", primary)["attribution"],
            "USER_REPORTED_EMAIL",
        )
        self.assertEqual(
            read_application_tracking(self.store, "fixture", sibling)["attribution"],
            "USER_REPORTED_EMAIL",
        )
        for application_id in (primary, sibling):
            after = self.store.application(application_id)
            self.assertEqual(after["state"], before[application_id]["state"])
            self.assertEqual(after["confirmation"], before[application_id]["confirmation"])
            self.assertIsNone(after["submitted_at"])


if __name__ == "__main__":
    unittest.main()
