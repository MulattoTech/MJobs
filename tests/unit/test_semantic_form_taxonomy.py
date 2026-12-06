"""Shared semantic field taxonomy regressions for #389."""
import json
from pathlib import Path
import unittest

from services.applications.form_analysis import analyze_controls
from services.applications.form_review import analyze_form_html


class SemanticFormTaxonomyTests(unittest.TestCase):
    def test_docker_web_build_includes_the_repository_root_taxonomy_contract(self):
        root = Path(__file__).resolve().parents[2]
        dockerfile = (root / "infra/docker/Dockerfile").read_text(encoding="utf-8")

        self.assertIn("COPY contracts/ /contracts/", dockerfile)

    def test_playwright_analysis_uses_versioned_semantics_without_capturing_values(self):
        result = analyze_controls([
            {"tag": "input", "name": "first_name", "labels": ["First name"]},
            {"tag": "input", "name": "professional_profile_url",
             "labels": ["Professional profile URL"]},
            {"tag": "input", "name": "work_authorization",
             "labels": ["Are you authorized to work in this country?"]},
        ])

        self.assertEqual(result["status"], "PASS")
        fields = result["fields"]
        self.assertEqual([field.get("semantic_field_id") for field in fields], [
            "first_name", "professional_profile_url", "work_authorization",
        ])
        self.assertTrue(all(field.get("semantic_contract_version") == 1 for field in fields))
        self.assertTrue(fields[0].get("offline_eligible"))
        self.assertTrue(fields[1].get("offline_eligible"))
        self.assertFalse(fields[2].get("offline_eligible"))
        self.assertEqual(fields[2]["sensitivity"], "SENSITIVE")
        self.assertNotIn("value", json.dumps(result).lower())

    def test_conflicting_semantic_metadata_fails_closed_without_guessing(self):
        result = analyze_controls([{
            "tag": "input", "name": "first_name", "labels": ["Last name"],
        }])

        self.assertEqual(result["status"], "PASS")
        self.assertIsNone(result["fields"][0].get("semantic_field_id"))

    def test_sensitive_alias_stays_behind_the_online_human_review_gate(self):
        report = analyze_form_html(
            "greenhouse",
            '<form><label for="work_auth">Are you authorized to work in this country?</label>'
            '<input id="work_auth" name="work_authorization" type="text"></form>',
            route_url="https://boards.greenhouse.io/example/jobs/123",
        )

        self.assertEqual(report["status"], "REVIEW_REQUIRED")
        self.assertEqual(report["fields"][0]["review_reason"], "SENSITIVE_FIELD")


if __name__ == "__main__":
    unittest.main()
