import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store


class BrowserCompanionCaptureApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-browser-companion-")
        self.root = Path(self.temp.name)
        self.store = Store(f"sqlite:///{(self.root / 'capture.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile({
            "id": "profile-1", "name": "Fixture Profile",
            "email": "fixture@example.invalid", "facts": [],
        })
        self.client = TestClient(create_app(
            self.store, "http://127.0.0.1:1", self.root, operation_mode="FIXTURE"))

    def tearDown(self):
        self.client.close()
        self.store.engine.dispose()
        self.temp.cleanup()

    def test_reviewed_capture_retries_idempotently_and_sanitizes_page_url(self):
        payload = {
            "request_id": "browser-companion-capture-1",
            "profile_id": "profile-1",
            "title": "Systems Engineer",
            "company": "Example Employer",
            "description": "Review this untrusted job description before use.",
            "location": "Remote",
            "remote_type": "UNKNOWN",
            "reference_url": "https://jobs.example.test/session/path-secret/role?job=123&token=private#apply",
            "application_url": None,
            "discovery_origin": "jobs.example.test",
            "source_details": {
                "capture_method": "BROWSER_COMPANION",
                "extraction_source": "JOBPOSTING_SCHEMA",
            },
        }

        first = self.client.post("/jobs/manual", json=payload)
        replay = self.client.post("/jobs/manual", json=payload)

        self.assertEqual(first.status_code, 201)
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(first.json()["created"])
        self.assertFalse(replay.json()["created"])
        job_id = first.json()["job"]["id"]
        self.assertEqual(replay.json()["job"]["id"], job_id)
        self.assertEqual(self.store.count("canonical_jobs"), 1)
        with self.store.engine.connect() as connection:
            posting = connection.execute(select(m.postings.c.raw).where(
                m.postings.c.job_id == job_id)).scalar_one()
        submitted = posting["submitted_fields"]
        self.assertEqual(
            submitted["reference_url"],
            "https://jobs.example.test/session/[REDACTED]/role?job=123")
        self.assertEqual(submitted["source_details"]["capture_method"], "BROWSER_COMPANION")
        self.assertNotIn("private", str(posting))
