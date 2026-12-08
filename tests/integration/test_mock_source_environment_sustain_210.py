"""Sustain the deterministic local mock job-board contract for MJ-REQ-209."""

from collections import defaultdict
import unittest
from urllib.parse import urljoin, urlparse

from fastapi.testclient import TestClient

from fixtures.mock_server import create_mock_app


class MockSourceEnvironmentSustainTests(unittest.TestCase):
    def test_board_is_deterministic_and_covers_required_source_variants(self):
        with TestClient(create_mock_app(scenario="coverage"), base_url="http://mock-source.test") as client:
            first = client.get("/board/jobs", params={"complete": "true"})
            second = client.get("/board/jobs", params={"complete": "true"})

            self.assertEqual(first.status_code, 200, first.text)
            self.assertEqual(second.status_code, 200, second.text)
            self.assertEqual(second.json(), first.json())

            jobs = first.json()["jobs"]
            by_requisition = defaultdict(list)
            for job in jobs:
                by_requisition[job["requisition"]].append(job)

            self.assertGreaterEqual(len(jobs), 3)
            self.assertGreaterEqual(len(by_requisition), 2)

            duplicate_groups = [rows for rows in by_requisition.values() if len(rows) > 1]
            self.assertTrue(duplicate_groups, "mock board must expose a duplicate requisition")
            duplicate = duplicate_groups[0]
            self.assertEqual(
                len({row["source_job_id"] for row in duplicate}),
                len(duplicate),
                "duplicate requisitions must retain distinct source identities",
            )
            self.assertGreater(
                len({(row["salary_min"], row["salary_max"]) for row in duplicate}),
                1,
                "duplicate requisition must include salary variants",
            )
            self.assertGreater(
                len({row["remote_type"] for row in duplicate}),
                1,
                "duplicate requisition must include remote variants",
            )

            unknown_company = [
                row for row in jobs
                if row.get("company") is None and row.get("company_website") is None
            ]
            self.assertEqual(len(unknown_company), 1)

            expected_origin = ("http", "mock-source.test")
            for job in jobs:
                application = urlparse(job["application_url"])
                self.assertEqual((application.scheme, application.netloc), expected_origin)
                redirect = client.get(job["application_url"], follow_redirects=False)
                self.assertIn(redirect.status_code, {301, 302, 303, 307, 308})
                destination = urlparse(urljoin(job["application_url"], redirect.headers["location"]))
                self.assertEqual((destination.scheme, destination.netloc), expected_origin)
                self.assertEqual(destination.path, f"/ats/apply/{job['requisition']}")


if __name__ == "__main__":
    unittest.main()
