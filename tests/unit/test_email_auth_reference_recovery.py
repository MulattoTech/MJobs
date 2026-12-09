"""Release native SMTP AUTH references at the authentication boundary."""
from collections import deque
import smtplib

import pytest

from services.notifications.configuration import parse_config
from services.notifications.providers.email import EmailProvider, _DeadlineSMTP_SSL
from tests.unit.test_email_notification_provider import TranscriptSocket
from tests.unit.test_email_provider import config_data, event

PASSWORD = "synthetic-auth-reference-password"


@pytest.mark.parametrize("mode,status,code", [
    ("accepted", "DELIVERED", "NOTIFICATION_SMTP_ACCEPTED"),
    ("rejected", "REJECTED", "NOTIFICATION_AUTH_REJECTED"),
    ("unsupported", "REJECTED", "NOTIFICATION_AUTH_UNSUPPORTED"),
])
def test_native_auth_references_are_empty_before_message_or_context_exit(
        tmp_path, mode, status, code):
    peer = TranscriptSocket(b"250 accepted\r\n")
    if mode == "rejected":
        peer.replies = deque([peer.replies[0], b"535 rejected\r\n", b"221 closing\r\n"])
    elif mode == "unsupported":
        peer.replies = deque([b"250-synthetic\r\n250 HELP\r\n", b"221 closing\r\n"])
    observed = []

    class NativeSMTP(_DeadlineSMTP_SSL):
        def _get_socket(self, host, port, timeout):
            assert (host, port) == ("smtp.example.test", 465)
            return peer

        def send_message(self, *args, **kwargs):
            observed.append(("message", getattr(self, "user", ""), getattr(self, "password", "")))
            return super().send_message(*args, **kwargs)

        def __exit__(self, *args):
            observed.append(("exit", getattr(self, "user", ""), getattr(self, "password", "")))
            return super().__exit__(*args)

    sender = EmailProvider(parse_config(config_data(tmp_path)), smtp_factory=NativeSMTP,
                           environ={"SMTP_SYNTHETIC_PASSWORD": PASSWORD})
    result = sender.send(event())
    assert (result.status, result.code) == (status, code)
    assert [phase for phase, *_ in observed] == (["message", "exit"] if mode == "accepted" else ["exit"])
    assert all(username == password == "" for _, username, password in observed)
    assert sum(b"Subject:" in value for value in peer.writes) == (mode == "accepted")
    assert peer.closed
    assert PASSWORD not in repr(result)


@pytest.mark.parametrize("reject", [False, True])
def test_injected_slot_only_factory_needs_no_native_auth_attributes(tmp_path, reject):
    class SlotSMTP:
        __slots__ = ("authenticated",)

        def __init__(self, *_args, **_kwargs):
            self.authenticated = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def login(self, username, password):
            assert (username, password) == ("mjobs-app", PASSWORD)
            if reject:
                raise smtplib.SMTPAuthenticationError(535, b"synthetic rejected")
            self.authenticated = True
            return 235, b"accepted"

        def send_message(self, *_args, **_kwargs):
            assert self.authenticated
            return {}

    result = EmailProvider(parse_config(config_data(tmp_path)), smtp_factory=SlotSMTP,
        environ={"SMTP_SYNTHETIC_PASSWORD": PASSWORD}).send(event())
    expected = ("REJECTED", "NOTIFICATION_AUTH_REJECTED") if reject else ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
    assert (result.status, result.code) == expected
