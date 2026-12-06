"""Intention-oriented company catalog API tests."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.company_discovery.sources import upsert_company_job_source


class CompanyCatalogApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(f"sqlite:///{(self.root / 'test.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "company-with-source", "name": "Alpha Company", "domain": "",
            })
            upsert(connection, m.companies, {
                "id": "company-without-source", "name": "Beta Company", "domain": "",
            })
        upsert_company_job_source(
            self.store,
            company_id="company-with-source",
            provider="rss",
            tenant_identifier="alpha",
            career_url="https://careers.alpha.example/jobs",
            feed_url="https://careers.alpha.example/jobs.xml",
            collection_strategy="RSS",
            discovered_automatically=False,
        )
        self.app = create_app(
            self.store,
            "http://127.0.0.1:8090",
            self.root,
            operation_mode="FIXTURE",
        )

    def tearDown(self):
        self.store.engine.dispose()
        self.temp.cleanup()

    def test_catalog_lists_companies_without_sources_and_reports_source_counts(self):
        with TestClient(self.app) as client:
            response = client.get("/companies")

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {
            "companies": [
                {"id": "company-with-source", "name": "Alpha Company", "source_count": 1},
                {"id": "company-without-source", "name": "Beta Company", "source_count": 0},
            ],
            "limit": 100,
            "offset": 0,
        })

    def test_catalog_search_and_pagination_have_stable_bounds(self):
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "company-gamma", "name": "Gamma Company", "domain": "",
            })

        with TestClient(self.app) as client:
            response = client.get("/companies", params={"q": "company", "limit": 1, "offset": 1})
            oversized = client.get("/companies", params={"limit": 501})

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {
            "companies": [
                {"id": "company-without-source", "name": "Beta Company", "source_count": 0},
            ],
            "limit": 1,
            "offset": 1,
        })
        self.assertEqual(oversized.status_code, 422)


if __name__ == "__main__":
    unittest.main()
