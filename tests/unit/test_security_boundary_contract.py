"""Cross-boundary security inputs stay inert, bounded, and fail closed."""

import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import httpx
from sqlalchemy import inspect, select

from packages.persistence import models as m
from packages.persistence.store import Store
from services.ai.structured_output import (
    JobScoreResult,
    MAX_STRUCTURED_OUTPUT_CHARACTERS,
    StructuredOutputError,
    parse_structured_output,
)
from services.company_discovery.public_client import PublicCompanyClient, PublicFetchError
from services.discovery.manual_capture import capture_manual_job
from services.discovery.sources.structured_text import structured_text
from services.documents.uploads import MAX_UPLOAD_BYTES, save_resume


class SecurityBoundaryContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="mjobs-security-contract-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = Store(f"sqlite:///{(self.root / 'mjobs.db').as_posix()}")
        self.addCleanup(self.store.engine.dispose)
        self.store.migrate()
        self.store.save_profile({
            "id": "fixture",
            "name": "Fixture Profile",
            "email": "fixture@example.test",
            "facts": [],
        })
        network = patch.object(
            socket,
            "create_connection",
            side_effect=AssertionError("security contract tests must not use the network"),
        )
        network.start()
        self.addCleanup(network.stop)

    def test_active_html_is_inert_while_benign_description_text_remains(self):
        attacks = (
            '<script>window.xss="script-sentinel"</script><p>Build safe systems</p>',
            '<img src=x onerror="event-sentinel"><p>Support users</p>',
            '<a href="javascript:javascript-sentinel">Review role</a>',
            '<style>body{background:url(javascript:style-sentinel)}</style><p>Remote role</p>',
        )

        for attack in attacks:
            with self.subTest(attack=attack):
                rendered = structured_text(attack)
                self.assertNotIn("<", rendered)
                self.assertNotIn("javascript:", rendered.casefold())
                for sentinel in (
                    "script-sentinel", "event-sentinel", "javascript-sentinel", "style-sentinel",
                ):
                    self.assertNotIn(sentinel, rendered)

        self.assertEqual(
            structured_text("<h2>Responsibilities</h2><p>Build Python &amp; SQL services.</p>"),
            "Responsibilities\nBuild Python & SQL services.",
        )

    def test_sql_shaped_job_values_round_trip_literally_without_schema_changes(self):
        title = "Engineer'); DROP TABLE canonical_jobs;--"
        company = "Example'; DELETE FROM companies;--"
        description = "Use parameterized SQL: ' OR 1=1; -- as inert documentation."
        before_tables = set(inspect(self.store.engine).get_table_names())

        captured = capture_manual_job(self.store, {
            "request_id": "security-sql-literal",
            "title": title,
            "company": company,
            "description": description,
            "reference_url": "https://jobs.example.test/security-sql-literal",
            "application_url": "https://apply.example.test/security-sql-literal",
            "profile_id": "fixture",
            "source_details": {},
        })

        self.assertEqual(captured["job"]["title"], title)
        self.assertEqual(captured["job"]["company"], company)
        self.assertEqual(captured["job"]["description"], description)
        self.assertEqual(set(inspect(self.store.engine).get_table_names()), before_tables)
        with self.store.engine.connect() as connection:
            self.assertEqual(connection.execute(select(m.jobs.c.id)).all(), [(captured["job"]["id"],)])
            self.assertEqual(connection.execute(select(m.companies.c.id)).all(), [
                (captured["job"]["company_id"],),
            ])

    def test_unsafe_filename_mime_and_oversized_uploads_write_nothing(self):
        valid_pdf = b"%PDF-1.4\n%%EOF"
        cases = (
            ("../outside.pdf", "application/pdf", valid_pdf),
            ("..\\outside.pdf", "application/pdf", valid_pdf),
            ("C:\\outside.pdf", "application/pdf", valid_pdf),
            ("resume.pdf", "text/plain", valid_pdf),
            ("resume.exe", "application/octet-stream", b"MZ"),
            ("resume.pdf", "application/pdf", b"not-a-pdf"),
            ("resume.pdf", "application/pdf", b"x" * (MAX_UPLOAD_BYTES + 1)),
        )

        for filename, media_type, data in cases:
            with self.subTest(filename=filename, media_type=media_type, size=len(data)):
                with self.assertRaises(ValueError):
                    save_resume(
                        self.store, self.root, "fixture", filename, media_type, data,
                    )
                self.assertFalse((self.root.parent / "outside.pdf").exists())
                self.assertEqual(self.store.count("uploaded_resumes"), 0)
                uploads = self.root / "uploads"
                self.assertEqual(list(uploads.iterdir()) if uploads.exists() else [], [])

        saved = save_resume(
            self.store,
            self.root,
            "fixture",
            "Résumé-2026.pdf",
            "application/pdf",
            valid_pdf,
        )
        stored = self.root / "uploads" / f"{saved['id']}.pdf"
        self.assertTrue(stored.is_file())
        self.assertTrue(stored.resolve().is_relative_to((self.root / "uploads").resolve()))
        self.assertEqual(stored.read_bytes(), valid_pdf)

    def test_ssrf_and_malformed_redirects_are_rejected_before_second_request(self):
        invalid_origins = (
            "http://example.test/jobs",
            "https://localhost/jobs",
            "https://user:password@example.test/jobs",
            "https://example.test:444/jobs",
            "https://example.test/jobs#fragment",
            "https://example.test\\@127.0.0.1/jobs",
        )
        for origin in invalid_origins:
            with self.subTest(origin=origin), self.assertRaises(PublicFetchError) as raised:
                PublicCompanyClient(origin)
            self.assertEqual(raised.exception.code, "URL_NOT_ALLOWED")

        for origin, family, sockaddr in (
            ("https://127.0.0.1/jobs", socket.AF_INET, ("127.0.0.1", 443)),
            ("https://[::1]/jobs", socket.AF_INET6, ("::1", 443, 0, 0)),
        ):
            literal_client = PublicCompanyClient(origin)
            self.addCleanup(literal_client.close)

            class Resolver:
                stopped = True

                def resolve(self, *_args):
                    return [(family, socket.SOCK_STREAM, 6, "", sockaddr)]

            with (
                self.subTest(origin=origin),
                patch("services.company_discovery.public_client.ResolverProcess", Resolver),
                patch.object(literal_client, "_load_robots"),
                patch.object(literal_client, "_wait"),
                self.assertRaises(PublicFetchError) as raised,
            ):
                literal_client.get(origin)
            self.assertEqual(raised.exception.code, "DNS_PRIVATE")

        client = PublicCompanyClient("https://example.test/jobs")
        self.addCleanup(client.close)
        self.assertTrue(client.allowed("https://example.test/careers"))
        for target in (
            "http://example.test/careers",
            "https://other.example.test/careers",
            "https://127.0.0.1/private",
            "https://example.test/careers#fragment",
            "https://user@example.test/careers",
        ):
            with self.subTest(target=target):
                self.assertFalse(client.allowed(target))

        redirect = httpx.Response(
            302,
            headers={"location": "https://127.0.0.1/private"},
            request=httpx.Request("GET", "https://example.test/jobs"),
        )
        with (
            patch.object(client, "_load_robots"),
            patch.object(client, "_wait"),
            patch.object(client, "_request_once", return_value=redirect) as request,
            self.assertRaises(PublicFetchError) as raised,
        ):
            client.get("https://example.test/jobs")
        self.assertEqual(raised.exception.code, "REDIRECT_BLOCKED")
        request.assert_called_once()

    def test_malformed_ai_json_fails_with_stable_codes_and_no_payload_echo(self):
        secret = "private-model-output-sentinel"
        malformed = (
            (f'{{"score": 90, "score": 1, "category": "STRONG", "rationale": "{secret}"}}',
             "AI_STRUCTURED_OUTPUT_INVALID"),
            (f'{{"score": NaN, "category": "STRONG", "rationale": "{secret}"}}',
             "AI_STRUCTURED_OUTPUT_INVALID"),
            (json.dumps({"score": 90, "category": "STRONG", "rationale": secret,
                         "unexpected": "field"}), "AI_STRUCTURED_OUTPUT_INVALID"),
            (json.dumps([90, "STRONG", secret]), "AI_STRUCTURED_OUTPUT_INVALID"),
            ("x" * (MAX_STRUCTURED_OUTPUT_CHARACTERS + 1), "AI_STRUCTURED_OUTPUT_TOO_LARGE"),
        )

        for raw, code in malformed:
            with self.subTest(code=code), self.assertRaises(StructuredOutputError) as raised:
                parse_structured_output(raw, JobScoreResult)
            self.assertEqual(raised.exception.code, code)
            self.assertEqual(str(raised.exception), code)
            self.assertNotIn(secret, str(raised.exception))

        parsed = parse_structured_output(
            '{"score":91,"category":"STRONG","rationale":"Bounded synthetic result."}',
            JobScoreResult,
        )
        self.assertEqual(parsed.model_dump(), {
            "score": 91,
            "category": "STRONG",
            "rationale": "Bounded synthetic result.",
        })


if __name__ == "__main__":
    unittest.main()
