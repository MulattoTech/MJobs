"""Bounded Greenhouse detail selection for verified employer collections."""
import unittest

from services.discovery.sources.collect import (
    _GREENHOUSE_DETAIL_NAMESPACE,
    _greenhouse_detail_candidates,
    _verified_greenhouse_detail,
)
from services.discovery.sources.contract import SourceCompany, SourceItem
from services.discovery.sources.greenhouse import Greenhouse


def item(identifier, title):
    return SourceItem({
        "id": identifier,
        "title": title,
        "absolute_url": f"https://job-boards.greenhouse.io/example/jobs/{identifier}",
    }, SourceCompany(("greenhouse", "example"), "Example", "https://example.com"))


def normalized(source_item):
    return source_item, {
        "title": source_item.raw["title"],
        "description": "",
        "attributes": {"description_status": "UNAVAILABLE"},
    }


class VerifiedNativeDetailTests(unittest.TestCase):
    def test_candidates_are_role_matched_deterministic_and_capped(self):
        rows = [normalized(item(i, title)) for i, title in [
            (9, "Technical Support Engineer"),
            (4, "Systems Administrator"),
            (7, "IT Support Specialist"),
            (3, "Account Executive"),
            (2, "Systems Administrator"),
            (1, "Systems Administrator"),
        ]]
        profile = {"preferences": {"desired_roles": ["Systems Administrator", "IT Support"]}}

        selected = _greenhouse_detail_candidates(rows, profile)

        self.assertEqual([row.raw["id"] for row in selected], [1, 2, 4])
        self.assertLessEqual(len(selected), 3)
        self.assertEqual(_greenhouse_detail_candidates(rows, {"preferences": {}}), [])

    def test_verified_detail_is_namespaced_without_replacing_original_inventory_row(self):
        adapter = Greenhouse("example")
        original = item(42, "Systems Administrator").raw
        detail = {
            **original,
            "content": "<p>Maintain Windows systems.</p>",
            "pay_input_ranges": [{"min_cents": 90000, "max_cents": 110000, "currency_type": "USD"}],
        }

        result = _verified_greenhouse_detail(original, detail, adapter)

        self.assertIsNotNone(result)
        persisted, for_normalization = result
        self.assertNotIn("content", persisted)
        self.assertEqual(persisted["id"], original["id"])
        self.assertEqual(persisted["title"], original["title"])
        self.assertEqual(persisted["absolute_url"], original["absolute_url"])
        self.assertEqual(persisted[_GREENHOUSE_DETAIL_NAMESPACE]["detail"], detail)
        self.assertEqual(for_normalization["content"], detail["content"])
        self.assertEqual(for_normalization["pay_input_ranges"], detail["pay_input_ranges"])

    def test_mismatched_native_identity_or_application_url_is_not_published(self):
        adapter = Greenhouse("example")
        original = item(42, "Systems Administrator").raw
        valid = {**original, "content": "<p>Details</p>"}

        for altered in (
            {**valid, "id": 43},
            {**valid, "title": "Network Administrator"},
            {**valid, "absolute_url": "https://job-boards.greenhouse.io/other/jobs/42"},
        ):
            with self.subTest(altered=altered):
                self.assertIsNone(_verified_greenhouse_detail(original, altered, adapter))

    def test_exact_employer_locator_can_supply_match_evidence_but_no_application_route(self):
        adapter = Greenhouse("example")
        adapter.set_authoritative_tenant_binding(True)
        original = {
            **item(42, "Data Scientist").raw,
            "absolute_url": "https://example.com/jobs/search?gh_jid=42",
        }
        detail = {**original, "content": "<p>Work in Python and SQL.</p>"}
        result = _verified_greenhouse_detail(
            original, detail, adapter, career_url="https://example.com/jobs")
        self.assertIsNotNone(result)
        persisted, normalized = result
        self.assertEqual(persisted["absolute_url"], original["absolute_url"])
        self.assertEqual(adapter.normalize(normalized)["application_url"], "")
        self.assertEqual(set(adapter.normalize(normalized)["skills"]), {"Python", "SQL"})
        self.assertEqual(persisted[_GREENHOUSE_DETAIL_NAMESPACE]["original_application_url"], "")
        for bad_url in (
            "https://example.com/jobs/search?gh_jid=43",
            "https://example.com/jobs/search?gh_jid=42&gh_jid=42",
            "https://other.example/jobs/search?gh_jid=42",
        ):
            with self.subTest(bad_url=bad_url):
                self.assertIsNone(_verified_greenhouse_detail(
                    {**original, "absolute_url": bad_url},
                    {**detail, "absolute_url": bad_url},
                    adapter, career_url="https://example.com/jobs"))


if __name__ == "__main__":
    unittest.main()
