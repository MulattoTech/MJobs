"""Persisted local city/state search behavior through the Jobs API."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store, identity, upsert
from tests.integration.test_spine import PROFILE


class LocalGeographicSavedSearchTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="mjobs-local-geographic-search-")
        self.root = Path(self.directory.name)
        self.store = Store(f"sqlite:///{(self.root / 'jobs.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(deepcopy(PROFILE))
        self._seed_synthetic_jobs()
        self.client = TestClient(create_app(
            self.store, "http://127.0.0.1:1", self.root,
            "redis://127.0.0.1:1/0", operation_mode="FIXTURE"))

    def tearDown(self):
        self.client.close()
        self.store.engine.dispose()
        self.directory.cleanup()

    def _seed_synthetic_jobs(self):
        company_id = identity("local-geographic-search-company")
        rows = (
            ("durant", "Durant, OK", "ONSITE", {}),
            ("denison-tx", "Denison, TX", "ONSITE", {"state": "IN", "city": "Denison"}),
            ("sherman", "Sherman, TX", "HYBRID", {"state": "TX", "city": "Sherman"}),
            ("denison-ia", "Denison, IA", "ONSITE", {"state": "TX", "city": "Denison"}),
            ("austin", "Austin, TX", "ONSITE", {"state": "TX", "city": "Austin"}),
            ("multiple-localities", "Austin, TX / Boston, MA", "ONSITE",
             {"state": "MA", "city": "Austin"}),
            ("remote-denison", "Remote, US", "REMOTE_US", {
                "state": "TX", "city": "Denison", "remote_indicated": True,
            }),
            ("legacy-geography", "Unknown", "ONSITE", {"state": "OK", "city": "Durant"}),
        )
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": company_id, "name": "Synthetic Local Employer", "domain": "synthetic.example",
            })
            for requisition, location, remote_type, attributes in rows:
                job_id = identity("local-geographic-search-job", requisition)
                upsert(connection, m.jobs, {
                    "id": job_id, "company_id": company_id, "requisition": requisition,
                    "title": f"Synthetic {requisition}", "description": "Synthetic local search fixture",
                    "skills": [], "location": location, "remote_type": remote_type,
                    "attributes": attributes,
                })
                upsert(connection, m.routes, {
                    "id": identity("local-geographic-search-route", requisition), "job_id": job_id,
                    "company_id": company_id, "provider": "mock-ats", "tenant": "synthetic-local-geo",
                    "requisition": requisition, "url": f"https://jobs.synthetic.example/{requisition}",
                })

    def _seed_country_suffix_and_radius_jobs(self):
        company_id = identity("local-country-suffix-company")
        denison = {"latitude": 33.7557, "longitude": -96.5367}
        durant = {"latitude": 33.9939, "longitude": -96.3708}
        rows = (
            ("denison-us-country", "Synthetic Denison role", "Denison, TX, United States", {
                "state": "IN", "city": "Denison", "coordinates": denison,
            }),
            ("denison-usa-suffix", "Synthetic Denison role", "Denison, TX, U.S.A.", {
                "state": "IN", "city": "Denison", "coordinates": denison,
            }),
            ("country-wrong-role", "Synthetic Other role", "Denison, TX, United States", {
                "state": "IN", "city": "Denison", "coordinates": denison,
            }),
            ("incidental-state-token", "Synthetic Denison role", "Work may be performed in Texas", {
                "state": "TX", "city": "Denison", "coordinates": denison,
            }),
            ("foreign-city", "Synthetic Denison role", "Toronto, ON", {
                "state": "TX", "city": "Denison", "coordinates": denison,
            }),
            ("foreign-country", "Synthetic Denison role", "Denison, TX, Canada", {
                "state": "TX", "city": "Denison", "coordinates": denison,
            }),
            ("cross-tuple", "Synthetic Denison role", "Denison, TX / Durant, OK", {
                "state": "TX", "city": "Denison", "coordinates": denison,
            }),
            ("radius-near", "Synthetic Radius control", "Durant, OK", {
                "coordinates": durant,
            }),
            ("radius-far", "Synthetic Radius control", "Durant, OK", {
                "coordinates": {"latitude": 35.0, "longitude": -98.0},
            }),
            ("radius-missing", "Synthetic Radius control", "Durant, OK", {}),
        )
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": company_id, "name": "Synthetic Country Employer", "domain": "country.synthetic.example",
            })
            for requisition, title, location, attributes in rows:
                job_id = identity("local-country-suffix-job", requisition)
                upsert(connection, m.jobs, {
                    "id": job_id, "company_id": company_id, "requisition": requisition,
                    "title": title, "description": "Synthetic saved-search geography control",
                    "skills": [], "location": location, "remote_type": "ONSITE",
                    "attributes": attributes,
                })
                upsert(connection, m.routes, {
                    "id": identity("local-country-suffix-route", requisition), "job_id": job_id,
                    "company_id": company_id, "provider": "mock-ats", "tenant": "synthetic-country-geo",
                    "requisition": requisition, "url": f"https://jobs.synthetic.example/{requisition}",
                })

    def test_country_suffix_and_explicit_locality_are_saved_and_reopened(self):
        self._seed_country_suffix_and_radius_jobs()
        country_search = {
            "id": "denison-country-suffix", "profile_id": "fixture", "name": "Denison country suffix",
            "enabled": False, "include_titles": ["Synthetic Denison role"],
            "work_arrangements": ["ONSITE"], "states": ["TX"], "cities": ["Denison"],
        }
        radius_search = {
            "id": "radius-control", "profile_id": "fixture", "name": "Radius control",
            "enabled": False, "include_titles": ["Synthetic Radius control"],
            "work_arrangements": ["ONSITE"], "radius_miles": 5,
            "radius_latitude": 33.9939, "radius_longitude": -96.3708,
        }
        for profile in (country_search, radius_search):
            saved = self.client.put("/search-profiles", json=profile)
            self.assertEqual(saved.status_code, 200, saved.text)

        country_params = {"profile_id": "fixture", "search_profile_id": country_search["id"], "limit": 100}
        radius_params = {"profile_id": "fixture", "search_profile_id": radius_search["id"], "limit": 100}
        country_before = self.client.get("/jobs", params=country_params)
        radius_before = self.client.get("/jobs", params=radius_params)
        self.assertEqual(country_before.status_code, 200, country_before.text)
        self.assertEqual(radius_before.status_code, 200, radius_before.text)
        country_expected = {"denison-us-country", "denison-usa-suffix", "incidental-state-token"}
        self.assertEqual({row["requisition"] for row in country_before.json()["jobs"]}, country_expected)
        self.assertEqual({row["requisition"] for row in radius_before.json()["jobs"]}, {"radius-near"})

        self.client.close()
        self.store.engine.dispose()
        reopened = Store(self.store.url)
        try:
            with TestClient(create_app(
                    reopened, "http://127.0.0.1:1", self.root,
                    "redis://127.0.0.1:1/0", operation_mode="FIXTURE")) as client:
                stored = client.get(f"/search-profiles/{country_search['id']}")
                self.assertEqual(stored.status_code, 200, stored.text)
                self.assertEqual(stored.json()["criteria"]["states"], ["TX"])
                self.assertEqual(stored.json()["criteria"]["cities"], ["Denison"])
                country_after = client.get("/jobs", params=country_params)
                radius_after = client.get("/jobs", params=radius_params)
                self.assertEqual(country_after.status_code, 200, country_after.text)
                self.assertEqual(radius_after.status_code, 200, radius_after.text)
                self.assertEqual({row["requisition"] for row in country_after.json()["jobs"]}, country_expected)
                self.assertEqual({row["requisition"] for row in radius_after.json()["jobs"]}, {"radius-near"})
        finally:
            reopened.engine.dispose()

    def test_saved_local_search_uses_location_text_and_reopens(self):
        profile = {
            "id": "texoma-local", "profile_id": "fixture", "name": "Synthetic Texoma search",
            "enabled": False, "work_arrangements": ["ONSITE", "HYBRID"],
            "states": ["OK", "TX"], "cities": ["Durant", "Denison", "Sherman"],
        }
        saved = self.client.put("/search-profiles", json=profile)
        self.assertEqual(saved.status_code, 200, saved.text)
        params = {
            "profile_id": "fixture", "search_profile_id": "texoma-local",
            "sort": "title", "limit": 100,
        }
        expected = {
            "Synthetic durant", "Synthetic denison-tx", "Synthetic sherman",
            "Synthetic legacy-geography",
        }
        before_reopen = self.client.get("/jobs", params=params)
        self.assertEqual(before_reopen.status_code, 200, before_reopen.text)
        self.assertEqual({row["title"] for row in before_reopen.json()["jobs"]}, expected)

        onsite_only = {**profile, "id": "texoma-onsite", "name": "Synthetic onsite-only search",
                       "work_arrangements": ["ONSITE"]}
        onsite_saved = self.client.put("/search-profiles", json=onsite_only)
        self.assertEqual(onsite_saved.status_code, 200, onsite_saved.text)
        onsite_rows = self.client.get("/jobs", params={**params, "search_profile_id": "texoma-onsite"})
        self.assertEqual(onsite_rows.status_code, 200, onsite_rows.text)
        self.assertEqual({row["title"] for row in onsite_rows.json()["jobs"]},
                         expected - {"Synthetic sherman"})

        ambiguous_profile = {
            "id": "ambiguous-locality", "profile_id": "fixture", "name": "Ambiguous locality control",
            "enabled": False, "work_arrangements": ["ONSITE"],
            "states": ["MA"], "cities": ["Austin"],
        }
        ambiguous_saved = self.client.put("/search-profiles", json=ambiguous_profile)
        self.assertEqual(ambiguous_saved.status_code, 200, ambiguous_saved.text)
        ambiguous_params = {**params, "search_profile_id": "ambiguous-locality"}
        ambiguous_rows = self.client.get("/jobs", params=ambiguous_params)
        self.assertEqual(ambiguous_rows.status_code, 200, ambiguous_rows.text)
        self.assertEqual(ambiguous_rows.json()["jobs"], [])

        self.client.close()
        self.store.engine.dispose()
        reopened = Store(self.store.url)
        try:
            with TestClient(create_app(
                    reopened, "http://127.0.0.1:1", self.root,
                    "redis://127.0.0.1:1/0", operation_mode="FIXTURE")) as client:
                stored = client.get("/search-profiles/texoma-local")
                self.assertEqual(stored.status_code, 200, stored.text)
                self.assertEqual(stored.json()["criteria"]["states"], ["OK", "TX"])
                self.assertEqual(stored.json()["criteria"]["work_arrangements"], ["ONSITE", "HYBRID"])
                after_reopen = client.get("/jobs", params=params)
                self.assertEqual(after_reopen.status_code, 200, after_reopen.text)
                self.assertEqual({row["title"] for row in after_reopen.json()["jobs"]}, expected)
                ambiguous_after_reopen = client.get("/jobs", params=ambiguous_params)
                self.assertEqual(ambiguous_after_reopen.status_code, 200, ambiguous_after_reopen.text)
                self.assertEqual(ambiguous_after_reopen.json()["jobs"], [])
        finally:
            reopened.engine.dispose()
