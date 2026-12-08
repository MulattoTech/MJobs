"""The registered source-candidate API keeps review profile-bound and passive."""
from pathlib import Path
import tempfile
import unittest

from fastapi.testclient import TestClient

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store
from tests.integration.test_spine import PROFILE


class SourceCandidateReviewApiContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-source-review-contract-")
        self.root = Path(self.temp.name)
        self.store = Store(f"sqlite:///{(self.root / 'review.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(dict(PROFILE))
        self.store.save_profile({
            **PROFILE, "id": "other", "name": "Other Profile",
            "email": "other@example.invalid",
        })
        self.client = TestClient(create_app(
            self.store, "http://127.0.0.1:1", self.root, operation_mode="FIXTURE",
        ))

    def tearDown(self):
        self.client.close()
        self.store.engine.dispose()
        self.temp.cleanup()

    def test_registered_review_route_is_profile_bound_idempotent_and_passive(self):
        captured = self.client.post("/source-candidates", json={
            "profile_id": "fixture",
            "request_id": "review-contract-capture-1",
            "source_url": "https://www.linkedin.com/jobs/view/123?session=private-value",
            "application_url": "https://jobs.example.invalid/apply/123",
            "discovery_origin": "LinkedIn",
            "observed_hops": [],
        })
        self.assertEqual(captured.status_code, 201, captured.text)
        candidate = captured.json()["candidate"]
        candidate_id = candidate["id"]
        self.assertEqual(candidate["state"], "NEEDS_REVIEW")
        self.assertFalse(candidate["collection_enabled"])
        observation = candidate["observations"][0]
        self.assertEqual(observation["discovery_origin"], "LinkedIn")
        self.assertEqual(observation["origin_attribution"], "USER_REPORTED")
        self.assertEqual(observation["observed_hops"], [{"state": "UNKNOWN"}])

        review_url = f"/profiles/fixture/source-candidates/{candidate_id}/review"
        review_payload = {
            "state": "BLOCKED",
            "site_type": "ATS",
            "reason": "Only an application destination is evidenced.",
            "api_feed_evidence_status": "BLOCKED",
            "api_feed_evidence_reference": None,
            "api_feed_evidence_note": "No public listing feed was inspected or found.",
            "access_terms_note": "Automated read access terms are unknown.",
            "capabilities_limits_note": "The destination supports applications; collection is not enabled.",
            "expected_value_maintenance_note": "Potential value and maintenance cost remain unknown.",
            "request_id": "review-contract-review-1",
        }

        def passive_counts():
            return {
                "candidate": self.store.count("source_candidates"),
                "observation": self.store.count("source_candidate_observations"),
                "review": self.store.count("source_candidate_reviews"),
                "job": self.store.count("canonical_jobs"),
                "application": self.store.count("applications"),
                "collector_source": self.store.count("job_sources"),
            }

        before_review = passive_counts()
        self.assertEqual(before_review["candidate"], 1)
        self.assertEqual(before_review["observation"], 1)
        self.assertEqual(before_review["job"], 0)
        self.assertEqual(before_review["application"], 0)
        self.assertEqual(before_review["collector_source"], 0)

        reviewed = self.client.put(review_url, json=review_payload)
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        reviewed_candidate = reviewed.json()
        self.assertEqual(reviewed_candidate["state"], "BLOCKED")
        self.assertEqual(reviewed_candidate["review_history"][0]["reason"], review_payload["reason"])
        self.assertFalse(reviewed_candidate["collection_enabled"])
        after_first_review = passive_counts()
        self.assertEqual(after_first_review["review"], before_review["review"] + 1)

        replay = self.client.put(review_url, json=review_payload)
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json(), reviewed_candidate)
        self.assertEqual(passive_counts()["review"], after_first_review["review"])

        readback = self.client.get("/source-candidates", params={"profile_id": "fixture"})
        self.assertEqual(readback.status_code, 200, readback.text)
        readback_candidate = readback.json()["candidates"][0]
        self.assertEqual(readback_candidate["id"], candidate_id)
        self.assertEqual(readback_candidate["state"], "BLOCKED")
        self.assertEqual(len(readback_candidate["review_history"]), 1)
        self.assertFalse(readback_candidate["collection_enabled"])

        foreign_review = self.client.put(
            f"/profiles/other/source-candidates/{candidate_id}/review",
            json={**review_payload, "request_id": "foreign-profile-review"},
        )
        self.assertEqual(foreign_review.status_code, 404, foreign_review.text)
        other_profile_candidates = self.client.get(
            "/source-candidates", params={"profile_id": "other"},
        )
        self.assertEqual(other_profile_candidates.status_code, 200, other_profile_candidates.text)
        self.assertEqual(other_profile_candidates.json()["candidates"], [])

        final_counts = passive_counts()
        self.assertEqual(final_counts["review"], after_first_review["review"])
        self.assertEqual(final_counts["candidate"], 1)
        self.assertEqual(final_counts["observation"], 1)
        self.assertEqual(final_counts["job"], 0)
        self.assertEqual(final_counts["application"], 0)
        self.assertEqual(final_counts["collector_source"], 0)


if __name__ == "__main__":
    unittest.main()
