"""Historical no-pipelining SMTP regressions under the current implicit-TLS API."""
import socket
import ssl

import pytest

from services.notifications.configuration import parse_config
from services.notifications.providers.email import EmailProvider, _DeadlineSMTP_SSL
from tests.unit.test_email_notification_provider import TranscriptSocket
from tests.unit.test_email_provider import config_data, event


def deliver_peer(tmp_path, monkeypatch, peer):
    class TranscriptSMTP(_DeadlineSMTP_SSL):
        def _get_socket(self, host, port, timeout):
            assert (host, port) == ("smtp.example.test", 465)
            assert self.context.verify_mode == ssl.CERT_REQUIRED and self.context.check_hostname
            return peer

    monkeypatch.setattr(socket, "getfqdn", lambda *_args: "synthetic.invalid")
    result = EmailProvider(
        parse_config(config_data(tmp_path)), smtp_factory=TranscriptSMTP,
        environ={"SMTP_SYNTHETIC_PASSWORD": "synthetic-password-only"},
    ).send(event())
    assert peer.closed
    assert "UNSOLICITED_PRIVATE_DETAIL" not in repr(result)
    return result


def test_unsolicited_greeting_is_not_a_reply_to_the_next_command(tmp_path, monkeypatch):
    peer = TranscriptSocket(b"250 accepted\r\n")
    peer.buffer.extend(b"250 UNSOLICITED_PRIVATE_DETAIL\r\n")
    result = deliver_peer(tmp_path, monkeypatch, peer)
    assert peer.writes == []
    assert (result.status, result.code) == ("REJECTED", "NOTIFICATION_NOT_CONNECTED")


@pytest.mark.parametrize("data_reply,status,code", [
    (b"354 send\r\n250 UNSOLICITED_PRIVATE_DETAIL\r\n", "UNKNOWN", "NOTIFICATION_SMTP_UNCERTAIN"),
    (b"354 send\r\n550 UNSOLICITED_PRIVATE_DETAIL\r\n", "UNKNOWN", "NOTIFICATION_SMTP_UNCERTAIN"),
    (b"250 UNSOLICITED_PRIVATE_DETAIL\r\n", "REJECTED", "NOTIFICATION_SMTP_REJECTED"),
], ids=["premature-positive", "premature-negative", "illegal-early-data-success"])
def test_premature_data_reply_prevents_message_body(
        tmp_path, monkeypatch, data_reply, status, code):
    peer = TranscriptSocket(b"250 accepted\r\n")
    peer.replies[4] = data_reply
    if not data_reply.startswith(b"354"):
        # No body exchange follows a rejected DATA command; QUIT gets221.
        del peer.replies[5]
    result = deliver_peer(tmp_path, monkeypatch, peer)
    assert not any(b"Subject:" in value for value in peer.writes)
    assert (result.status, result.code) == (status, code)


def test_buffered_reply_after_acceptance_preserves_confirmed_delivery(tmp_path, monkeypatch):
    peer = TranscriptSocket(b"250 accepted\r\n221 UNSOLICITED_PRIVATE_DETAIL\r\n")
    result = deliver_peer(tmp_path, monkeypatch, peer)
    assert sum(b"Subject:" in value for value in peer.writes) == 1
    assert not any(value.lower().startswith(b"quit") for value in peer.writes)
    assert (result.status, result.code) == ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
