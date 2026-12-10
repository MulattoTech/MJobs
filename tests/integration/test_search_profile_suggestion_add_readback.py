"""Search-title suggestions are explicit, profile-scoped saved-search updates."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store, identity, upsert
from services.discovery.sources.collect import configure_source
from tests.integration.test_spine import PROFILE


class SearchProfileSuggestionAddReadbackTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="mjobs-suggestion-add-readback-")
        self.root = Path(self.directory.name)
        self.store = Store(f"sqlite:///{(self.root / 'suggestion.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(dict(PROFILE))
        self.store.save_profile({
            **PROFILE, "id": "other", "name": "Other Fixture",
            "email": "other@example.invalid",
        })
        self.profile_version = self.store.profile("fixture")["version"]
        self.first_source_id = configure_source(
            self.store, "suggestion-source-one", enabled=False,
        )
        self.second_source_id = configure_source(
            self.store, "suggestion-source-two", enabled=False,
        )
        self._seed_strong_match()
        self.client = TestClient(create_app(
            self.store, "http://127.0.0.1:1", self.root,
            "redis://127.0.0.1:1/0", operation_mode="FIXTURE",
        ))

    def tearDown(self):
        self.client.close()
        self.store.engine.dispose()
        self.directory.cleanup()

    def _seed_strong_match(self):
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "suggestion-add-company", "name": "Synthetic Employer", "domain": "",
            })
            upsert(connection, m.jobs, {
                "id": "suggestion-add-job", "company_id": "suggestion-add-company",
                "requisition": "suggestion-add-job", "title": "Infrastructure Support Engineer",
                "description": "Synthetic strong-match suggestion fixture.",
                "skills": [], "location": "Remote", "remote_type": "REMOTE",
            })
            connection.execute(insert(m.matches).values(
                id=identity("suggestion-add-match", "fixture", self.profile_version),
                job_id="suggestion-add-job", profile_id="fixture",
                profile_version=self.profile_version, score=91.0,
                missing=[], components={},
            ))

    def _initial_search_profile(self):
        return {
            "id": "search-suggestion-add", "profile_id": "fixture",
            "name": "System Administrator search", "enabled": False,
            "include_titles": ["System Administrator"],
            "exclude_titles": ["Intern"],
            "required_keywords": ["Active Directory"],
            "optional_keywords": ["PowerShell"],
            "excluded_keywords": ["commission"],
            "exact_phrases": ["Group Policy"],
            "remote": "REQUIRED", "work_arrangements": ["REMOTE"],
            "countries": ["US"], "states": ["Oklahoma"],
            "employment_types": ["FULL_TIME"], "experience_levels": ["MID"],
            "date_window": "LAST_7_DAYS",
            "job_filters": {
                "q": "systems", "title": "Administrator", "company": "Example",
                "location": "Oklahoma", "remote_type": "REMOTE", "provider": "greenhouse",
                "sort": "title",
            },
            "source_ids": [self.first_source_id, self.second_source_id],
        }

    def _search_profile(self):
        rows = self.client.get(
            "/search-profiles", params={"profile_id": "fixture"},
        ).json()["search_profiles"]
        return next(row for row in rows if row["id"] == "search-suggestion-add")

    def _view_snapshot(self):
        with self.store.engine.connect() as connection:
            search_profiles = [dict(row) for row in connection.execute(
                select(m.search_profiles).order_by(m.search_profiles.c.id)).mappings()]
            matches = [dict(row) for row in connection.execute(
                select(m.matches).order_by(m.matches.c.id)).mappings()]
            audit = [dict(row) for row in connection.execute(
                select(m.audit).order_by(m.audit.c.id)).mappings()]
            sources = [dict(row) for row in connection.execute(
                select(m.job_sources).order_by(m.job_sources.c.id)).mappings()]
        return search_profiles, matches, audit, sources, self.store.count("worker_operations")

    def test_explicit_add_round_trips_without_widening_or_losing_search_scope(self):
        initial = self._initial_search_profile()
        created = self.client.put("/search-profiles", json=initial)
        self.assertEqual(created.status_code, 200, created.text)
        self.assertEqual(created.json()["id"], initial["id"])
        normalized = self._search_profile()
        for key, value in initial["job_filters"].items():
            self.assertEqual(normalized["criteria"]["job_filters"][key], value)
        before_view = self._view_snapshot()

        suggestions = self.client.get(
            "/profiles/fixture/search-profile-suggestions",
            params={"current_title": "System Administrator"},
        )

        self.assertEqual(suggestions.status_code, 200, suggestions.text)
        self.assertEqual(suggestions.json()["suggestions"], [{
            "title": "Infrastructure Support Engineer",
            "strong_match_count": 1,
            "reason": "Observed in 1 current strong match.",
        }])
        self.assertEqual(self._view_snapshot(), before_view)

        suggested_title = suggestions.json()["suggestions"][0]["title"]
        add_payload = {
            "id": initial["id"], "profile_id": "fixture", "name": initial["name"],
            "include_titles": [*initial["include_titles"], suggested_title],
            "source_ids": initial["source_ids"],
        }
        added = self.client.put("/search-profiles", json=add_payload)
        self.assertEqual(added.status_code, 200, added.text)
        self.assertEqual(added.json()["id"], initial["id"])
        saved_after_add = self._search_profile()
        expected_titles = ["System Administrator", "Infrastructure Support Engineer"]
        self.assertEqual(saved_after_add["criteria"]["include_titles"], expected_titles)
        self.assertEqual(saved_after_add["source_ids"], initial["source_ids"])
        self.assertFalse(saved_after_add["enabled"])
        for key in (
            "exclude_titles", "required_keywords", "optional_keywords", "excluded_keywords",
            "exact_phrases", "remote", "work_arrangements", "countries", "states",
            "employment_types", "experience_levels", "date_window", "job_filters",
        ):
            with self.subTest(criteria=key):
                self.assertEqual(saved_after_add["criteria"][key], normalized["criteria"][key])

        replay = self.client.put("/search-profiles", json=add_payload)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["id"], initial["id"])
        saved_after_replay = self._search_profile()
        self.assertEqual(saved_after_replay["criteria"], saved_after_add["criteria"])
        self.assertEqual(saved_after_replay["source_ids"], initial["source_ids"])
        self.assertEqual(saved_after_replay["criteria"]["include_titles"].count(suggested_title), 1)
        self.assertEqual(len(self.client.get("/search-profiles", params={
            "profile_id": "fixture",
        }).json()["search_profiles"]), 1)

        before_foreign_update = self._search_profile()
        foreign = self.client.put("/search-profiles", json={
            **add_payload, "profile_id": "other", "include_titles": [suggested_title],
        })
        self.assertEqual(foreign.status_code, 409, foreign.text)
        self.assertEqual(self._search_profile(), before_foreign_update)
        self.assertEqual(self.client.get("/search-profiles", params={
            "profile_id": "other",
        }).json()["search_profiles"], [])


if __name__ == "__main__":
    unittest.main()
