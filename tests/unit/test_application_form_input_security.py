"""Adversarial input stays data across public application form boundaries."""
from __future__ import annotations

import html
import json
import socket
import subprocess
import unittest
from unittest.mock import patch
from urllib import request

from pydantic import ValidationError

from apps.api.application_form_review import FormReviewRequest
from services.applications.adapters.greenhouse import GreenhouseApplicationAdapter
from services.applications.dynamic_form_state import reconcile_dynamic_form_state
from services.applications.form_review import analyze_form_html


ADVERSARIAL_VALUES = (
    'plain "double" and \'single\' quotes',
    "Unicode: café — 東京 — 🧪",
    "ampersands: A&B && x&y",
    "hyphens: --flag -- ; path-like ../folder-name",
    "apostrophe: user's value",
    "shell: $(touch sentinel); `echo unsafe` | && $HOME",
    "line breaks:\r\nnext-line\r\n",
    '<input name="injected"><script>submit()</script>',
    "SQL-shaped: x'; DROP TABLE applications; --",
)


FORM_SCHEMA = {
    "schema_version": 1,
    "questions": [
        {"question_id": "country", "kind": "select", "required": True,
         "options": ["US", "CA"]},
        {"question_id": "region", "kind": "select", "required": True,
         "condition": {"question_id": "country", "equals": "US"},
         "options_by": {"question_id": "country", "choices": {
             "US": ["NY", "CA"], "CA": ["ON", "QC"],
         }}},
        {"question_id": "note", "kind": "text", "required": False},
    ],
}


class ApplicationFormInputSecurityTests(unittest.TestCase):
    def test_hostile_answer_values_round_trip_as_data_without_changing_form_structure(self):
        baseline = reconcile_dynamic_form_state(
            FORM_SCHEMA, {"country": "US", "region": "NY", "note": "ordinary note"},
        )
        self.assertEqual(baseline["status"], "PASS")
        self.assertEqual(baseline["dependent_choices"], {"region": ["NY", "CA"]})

        for value in ADVERSARIAL_VALUES:
            with self.subTest(value=value):
                # The public JSON boundary preserves the exact user value; the
                # state projection reports only presence/validity, never echo.
                snapshot = {"country": "US", "region": "NY", "note": value}
                serialized = json.dumps(snapshot, ensure_ascii=False, allow_nan=False)
                recovered = json.loads(serialized)
                self.assertEqual(recovered, snapshot)
                result = reconcile_dynamic_form_state(FORM_SCHEMA, recovered)

                self.assertEqual(result["status"], "PASS")
                self.assertEqual([field["field_id"] for field in result["fields"]],
                                 ["country", "region", "note"])
                self.assertEqual(result["visible_field_ids"], baseline["visible_field_ids"])
                self.assertEqual(result["required_field_ids"], baseline["required_field_ids"])
                self.assertEqual(result["dependent_choices"], baseline["dependent_choices"])
                self.assertTrue(result["fields_by_id"]["note"]["answered"])
                self.assertNotIn(value, json.dumps(result, ensure_ascii=False))
                self.assertFalse(any(key.casefold() in {"action", "actions", "command", "path"}
                                     for key in result))

    def test_form_review_serialization_discards_hostile_control_values(self):
        for value in ADVERSARIAL_VALUES:
            with self.subTest(value=value):
                document = (
                    '<form><input id="comment" name="comment" type="text" value="'
                    + html.escape(value, quote=True)
                    + '"></form>'
                )
                result = analyze_form_html(
                    "greenhouse", document,
                    route_url="https://boards.greenhouse.io/example/jobs/1234",
                )
                encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
                self.assertEqual(result["status"], "ANALYZED")
                self.assertEqual(result["fields"], [{
                    "id": "comment", "name": "comment", "type": "text",
                    "required": False, "review_reason": None,
                }])
                self.assertNotIn(value, encoded)
                self.assertNotIn("submit", encoded.casefold())
                self.assertNotIn("command", encoded.casefold())

    def test_review_request_rejects_injection_shaped_identifiers(self):
        for value in ADVERSARIAL_VALUES:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    FormReviewRequest.model_validate({"request_id": value}, strict=True)

    def test_malformed_schema_fails_closed_without_external_or_submit_calls(self):
        malformed = (
            None,
            {**FORM_SCHEMA, "unexpected": "<script>submit()</script>"},
            {**FORM_SCHEMA, "questions": [FORM_SCHEMA["questions"][0],
                                           FORM_SCHEMA["questions"][0]]},
            {"schema_version": 1, "questions": [{
                "question_id": "note", "kind": "text",
                "condition": {"question_id": "missing", "equals": "go"},
            }]},
        )
        forbidden = AssertionError("malformed form input invoked an external side effect")
        with (
            patch.object(socket, "socket", side_effect=forbidden),
            patch.object(socket, "create_connection", side_effect=forbidden),
            patch.object(subprocess, "Popen", side_effect=forbidden),
            patch.object(subprocess, "run", side_effect=forbidden),
            patch.object(request, "urlopen", side_effect=forbidden),
            patch.object(GreenhouseApplicationAdapter, "analyze_page", side_effect=forbidden),
            patch.object(GreenhouseApplicationAdapter, "validate_page", side_effect=forbidden),
            patch("services.applications.provider_registry.get_provider", side_effect=forbidden),
            patch("apps.api.application_form_review.enqueue_operation", side_effect=forbidden),
        ):
            for schema in malformed:
                with self.subTest(schema=schema):
                    result = reconcile_dynamic_form_state(
                        schema, {"note": "<script>submit()</script>"},
                    )
                    self.assertEqual(result["status"], "UNKNOWN")
                    self.assertEqual(result["fields"], [])
                    self.assertEqual(result["fields_by_id"], {})
                    self.assertNotIn("<script>", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
