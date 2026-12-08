"""Synthetic public API-to-worker acceptance for truthful tailored resumes."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import select

from apps.api.main import create_app
from fixtures.mock_server import fixture_server
from packages.persistence import models as m
from packages.persistence.store import Store
from services.discovery.pipeline import discover
from tests.integration.test_spine import PROFILE
from workers.tasks import execute_operation


class TailoredResumePublicFlowTests(unittest.TestCase):
    def test_application_api_worker_generates_from_approved_facts_only(self):
        with tempfile.TemporaryDirectory(prefix="mjobs-tailored-resume-flow-") as directory:
            root = Path(directory)
            database = root / "acceptance.sqlite"
            database_url = f"sqlite:///{database.as_posix()}"
            store = Store(database_url)
            store.migrate()
            store.bind_workspace_mode("FIXTURE")

            source = PROFILE["facts"][0]
            facts = [
                dict(source, id="summary", kind="summary",
                     text="Systems administrator with Python automation experience."),
                dict(source, id="python", kind="skill", text="Python"),
                dict(source, id="python-api", kind="responsibility",
                     text="Built Python APIs for internal teams."),
                dict(source, id="unmatched-vmware", kind="responsibility",
                     text="Managed VMware hosts for regional offices."),
                dict(source, id="unapproved-python", kind="responsibility",
                     text="Led Python operations for twenty teams.", verified=False,
                     user_approved=False),
            ]
            profile_version = store.save_profile({**PROFILE, "facts": facts})

            try:
                with fixture_server() as origin:
                    discover(store, origin, "fixture")
                    job = store.jobs("fixture")[0]
                    with store.engine.begin() as connection:
                        connection.execute(
                            m.jobs.update().where(m.jobs.c.id == job["id"]).values(
                                skills=["Python"]
                            )
                        )

                    app = create_app(
                        store, origin, root,
                        "redis://127.0.0.1:1/0",
                        operation_mode="FIXTURE",
                    )
                    with TestClient(app) as client:
                        queued = client.post("/applications", json={
                            "profile_id": "fixture",
                            "job_id": job["id"],
                            "request_id": "criterion-33-tailored-resume",
                            "tailor_resume": True,
                            "expected_profile_version": profile_version,
                        })
                        self.assertEqual(queued.status_code, 202, queued.text)
                        operation_id = queued.json()["operation_id"]
                        application_id = queued.json()["application_id"]

                        with patch.dict(os.environ, {
                            "MJOBS_DATABASE_URL": database_url,
                            "MJOBS_OUTPUT_DIR": str(root),
                            "MJOBS_MOCK_ORIGIN": origin,
                            "MJOBS_OPERATION_MODE": "FIXTURE",
                        }):
                            worker_result = execute_operation(operation_id)
                        self.assertEqual(worker_result["status"], "COMPLETED")

                        listed = client.get(
                            f"/profiles/fixture/applications/{application_id}/documents"
                        )
                        self.assertEqual(listed.status_code, 200, listed.text)
                        resumes = [row for row in listed.json()["documents"]
                                   if row["kind"] == "resume"]
                        self.assertEqual(len(resumes), 1)
                        resume = resumes[0]
                        self.assertEqual(resume["profile_version"], profile_version)
                        self.assertEqual(set(resume["fact_ids"]), {
                            "summary", "python", "python-api"
                        })
                        self.assertEqual(
                            {row["fact_id"] for row in resume["facts_used"]},
                            {"summary", "python", "python-api"},
                        )
                        self.assertEqual(
                            resume["generation_model"],
                            "deterministic-target-relevant-bullets-summary-skill-responsibility-order-v4",
                        )
                        document = client.get(
                            f"/profiles/fixture/documents/{resume['id']}/txt"
                        )
                        self.assertEqual(document.status_code, 200, document.text)
                        rendered = document.content.decode("utf-8")
                        self.assertIn(facts[0]["text"], rendered)
                        self.assertIn(facts[2]["text"], rendered)
                        self.assertNotIn(facts[3]["text"], rendered)
                        self.assertNotIn(facts[4]["text"], rendered)

                        with store.engine.connect() as connection:
                            prior_operations = connection.execute(
                                select(m.operations.c.id)
                            ).all()
                        rejected = client.post("/applications", json={
                            "profile_id": "fixture",
                            "job_id": job["id"],
                            "request_id": "criterion-33-unapproved-fact",
                            "tailor_resume": True,
                            "tailor_fact_ids": ["unapproved-python"],
                            "expected_profile_version": profile_version,
                        })
                        self.assertEqual(rejected.status_code, 409, rejected.text)
                        with store.engine.connect() as connection:
                            self.assertEqual(
                                connection.execute(select(m.operations.c.id)).all(),
                                prior_operations,
                            )
            finally:
                store.engine.dispose()


if __name__ == "__main__":
    unittest.main()
