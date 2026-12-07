from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import importlib
import importlib.util
import json
import unittest


MODULE_NAME = "services.tracking.verification_assistant"


def assistant_api():
    spec = importlib.util.find_spec(MODULE_NAME)
    if spec is None:
        raise AssertionError("read-only verification assistant service is not implemented")
    return importlib.import_module(MODULE_NAME)


class FakeReadOnlyMailbox:
    is_read_only = True

    def __init__(self, headers, bodies):
        self.headers = headers
        self.bodies = bodies
        self.operations = []

    def list_headers(self, *, since, limit):
        self.operations.append(("headers", since, limit))
        return self.headers

    def fetch_text_body(self, message_id, *, max_bytes):
        self.operations.append(("body", message_id, max_bytes))
        return self.bodies[message_id]


class VerificationAssistantTests(unittest.TestCase):
    def setUp(self):
        self.api = assistant_api()
        self.now = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)

    def header(self, message_id, sender, subject, received_at=None):
        return self.api.MessageHeader(
            message_id=message_id,
            sender=sender,
            subject=subject,
            received_at=received_at or datetime(2026, 12, 6, 17, 30, tzinfo=timezone.utc),
        )

    def test_fetches_body_only_after_recent_ats_or_company_verification_headers(self):
        mailbox = FakeReadOnlyMailbox(
            [
                self.header("ats", "alerts@boards.greenhouse.io", "Your verification code"),
                self.header("company", "security@acme.example", "Sign-in security code"),
                self.header("unrelated", "updates@gmail.com", "Your verification code"),
                self.header("old", "alerts@boards.greenhouse.io", "Your verification code",
                            datetime(2026, 12, 4, 17, 0, tzinfo=timezone.utc)),
                self.header("wrong-purpose", "alerts@boards.greenhouse.io", "Application received"),
            ],
            {
                "ats": "Your verification code is 483920.",
                "company": "Use code 7K2P to sign in.",
            },
        )

        result = self.api.find_verification_candidates(
            mailbox, now=self.now, company_domains=("acme.example",),
        )

        self.assertEqual([item.message_id for item in result], ["ats", "company"])
        self.assertEqual([operation[0] for operation in mailbox.operations],
                         ["headers", "body", "body"])
        self.assertEqual([operation[1] for operation in mailbox.operations[1:]],
                         ["ats", "company"])
        self.assertEqual([operation[2] for operation in mailbox.operations[1:]],
                         [self.api.MAX_BODY_BYTES, self.api.MAX_BODY_BYTES])
        self.assertEqual(result[0].codes, ("483920",))
        self.assertEqual(result[1].codes, ("7K2P",))

    def test_returns_timestamp_and_verification_link_without_message_body(self):
        header = self.header("m-1", "security@accounts.greenhouse.io", "Verify your application")
        body = (
            '<p>Continue by <a href="https://accounts.example/verify?token=opaque">'
            "verifying your email address</a>.</p>"
            '<a href="https://accounts.example/help">help</a>'
        )
        mailbox = FakeReadOnlyMailbox([header], {"m-1": body})

        result = self.api.find_verification_candidates(mailbox, now=self.now)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].source_timestamp, "2026-12-06T17:30:00Z")
        self.assertEqual(result[0].links,
                         ("https://accounts.example/verify?token=opaque",))
        self.assertNotIn("Continue by", json.dumps(asdict(result[0])))

    def test_ignores_unlabeled_numbers_and_non_verification_urls(self):
        mailbox = FakeReadOnlyMailbox(
            [self.header("m-1", "security@accounts.greenhouse.io", "Your security code")],
            {"m-1": "Reference 123456; phone 3125550188; https://example.com/home"},
        )

        result = self.api.find_verification_candidates(mailbox, now=self.now)

        self.assertEqual(result, [])

    def test_does_not_mistake_a_date_near_verification_wording_for_a_code(self):
        mailbox = FakeReadOnlyMailbox(
            [self.header("m-1", "security@accounts.greenhouse.io", "Your verification code")],
            {"m-1": "Your verification code was sent on 2026-12-06. No code is shown."},
        )

        result = self.api.find_verification_candidates(mailbox, now=self.now)

        self.assertEqual(result, [])

    def test_accepts_verification_path_even_when_link_text_is_generic(self):
        mailbox = FakeReadOnlyMailbox(
            [self.header("m-1", "security@accounts.greenhouse.io", "Verify your account")],
            {"m-1": '<a href="https://accounts.example/verify?token=opaque">Continue</a>'},
        )

        result = self.api.find_verification_candidates(mailbox, now=self.now)

        self.assertEqual(result[0].links,
                         ("https://accounts.example/verify?token=opaque",))

    def test_rejects_mailbox_not_declared_read_only_before_listing(self):
        mailbox = FakeReadOnlyMailbox([], {})
        mailbox.is_read_only = False

        with self.assertRaises(self.api.VerificationAssistantError) as raised:
            self.api.find_verification_candidates(mailbox, now=self.now)

        self.assertEqual(raised.exception.code, "MAILBOX_NOT_READ_ONLY")
        self.assertEqual(mailbox.operations, [])

    def test_skips_malformed_and_oversized_bodies_without_echoing_content(self):
        mailbox = FakeReadOnlyMailbox(
            [
                self.header("bad-time", "security@accounts.greenhouse.io", "Verification code",
                            "not-a-timestamp"),
                self.header("large", "security@accounts.greenhouse.io", "Verification code"),
            ],
            {"large": "PRIVATE-BODY-" + ("x" * (256 * 1024))},
        )

        result = self.api.find_verification_candidates(mailbox, now=self.now)

        self.assertEqual(result, [])
        self.assertNotIn("PRIVATE-BODY", repr(result))
        self.assertEqual([operation[1] for operation in mailbox.operations if operation[0] == "body"],
                         ["large"])


if __name__ == "__main__":
    unittest.main()
