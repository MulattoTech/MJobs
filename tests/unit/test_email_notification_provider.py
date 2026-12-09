"""Recovered strict SMTP acknowledgment grammar using an in-memory peer."""
from collections import deque
import socket
import ssl

import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult
from services.notifications.providers.email import EmailProvider, _DeadlineSMTP_SSL
from tests.unit.test_email_provider import config_data, event


class TranscriptSocket:
    def __init__(self, acknowledgement, quit_reply=b"221 closing\r\n"):
        self.buffer = bytearray(b"220 synthetic peer ready\r\n")
        self.replies = deque([
            b"250-synthetic peer\r\n250-AUTH PLAIN\r\n250 SIZE 65536\r\n",
            b"235 authentication accepted\r\n",
            b"250 sender accepted\r\n",
            b"250 recipient accepted\r\n",
            b"354 send message\r\n",
            acknowledgement,
            quit_reply,
        ])
        self.writes = []
        self.closed = False
        self.reading_ack = False
        self.ack_bytes = 0

    def settimeout(self, _timeout):
        pass

    def pending(self):
        return len(self.buffer)

    def recv(self, count):
        if self.closed:
            return b""
        result = bytes(self.buffer[:count])
        del self.buffer[:count]
        if self.reading_ack:
            self.ack_bytes += len(result)
        return result

    def sendall(self, data):
        if self.closed:
            raise OSError("Synthetic socket closed")
        self.writes.append(data)
        if b"Subject:" in data:
            self.reading_ack = True
        elif data.lower().startswith(b"quit"):
            self.reading_ack = False
        if self.replies:
            self.buffer.extend(self.replies.popleft())

    def close(self):
        self.closed = True


def deliver(tmp_path, monkeypatch, acknowledgement, *, quit_reply=b"221 closing\r\n"):
    peer = TranscriptSocket(acknowledgement, quit_reply)

    class TranscriptSMTP(_DeadlineSMTP_SSL):
        def _get_socket(self, host, port, timeout):
            assert (host, port) == ("smtp.example.test", 465)
            assert timeout > 0
            assert self.context.verify_mode == ssl.CERT_REQUIRED
            assert self.context.check_hostname is True
            return peer

    # smtplib otherwise resolves a host label for EHLO even with an injected peer.
    monkeypatch.setattr(socket, "getfqdn", lambda *_args: "synthetic.invalid")
    provider = EmailProvider(
        parse_config(config_data(tmp_path)), smtp_factory=TranscriptSMTP,
        environ={"SMTP_SYNTHETIC_PASSWORD": "synthetic-not-a-real-password"},
    )
    result = provider.send(event())
    assert sum(b"Subject:" in value for value in peer.writes) == 1
    assert peer.closed
    assert "SYNTHETIC_PRIVATE_ACK" not in repr(result)
    return result, peer


@pytest.mark.parametrize("ack", [
    b"not a status SYNTHETIC_PRIVATE_ACK\r\n",
    b"250xambiguous SYNTHETIC_PRIVATE_ACK\r\n",
    b"250-first\r\n550 inconsistent SYNTHETIC_PRIVATE_ACK\r\n",
    b"550-first\r\n250 accepted SYNTHETIC_PRIVATE_ACK\r\n",
    b"250 accepted\n",
    b"250 accepted\x00SYNTHETIC_PRIVATE_ACK\r\n",
    b"250 accepted\xff\r\n",
    b"099 accepted\r\n",
    b"600 accepted\r\n",
    b"250 " + b"x" * 507 + b"\r\n",
    b"250-more\r\n" * 64 + b"250 done\r\n",
    b"250 " + b"x" * 32768 + b"\r\n",
], ids=["non-status", "invalid-separator", "mixed-negative-final",
        "mixed-positive-final", "bare-lf", "control", "non-ascii",
        "invalid-low-code", "invalid-high-code", "line-overflow",
        "continuation-overflow", "response-overflow"])
def test_malformed_or_oversized_final_reply_never_confirms_delivery(
        tmp_path, monkeypatch, ack):
    result, _peer = deliver(tmp_path, monkeypatch, ack)
    assert result.status == "UNKNOWN"
    assert result.code in {"NOTIFICATION_SMTP_UNCERTAIN", "NOTIFICATION_ACK_INVALID"}


@pytest.mark.parametrize("ack", [
    b"250 accepted\r\n",
    b"250\r\n",
    b"250-first line\r\n250 final line\r\n",
    (b"250-" + b"x" * 506 + b"\r\n") * 63
        + b"250 " + b"x" * 506 + b"\r\n",
], ids=["simple", "empty-text", "multiline", "maximum-line-count-and-bytes"])
def test_canonical_bounded_final_reply_preserves_server_acceptance(
        tmp_path, monkeypatch, ack):
    result, _peer = deliver(tmp_path, monkeypatch, ack)
    assert result == DeliveryResult("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")


def test_oversized_reply_stops_before_consuming_unbounded_tail(tmp_path, monkeypatch):
    result, peer = deliver(tmp_path, monkeypatch, b"250-" + b"x" * 10000)
    assert result.status == "UNKNOWN"
    assert peer.ack_bytes <= 512


@pytest.mark.parametrize("reply", [
    b"221xinvalid delimiter\r\n",
    b"221-first\r\n250 inconsistent\r\n",
    b"221 closing\n",
    b"221 closing\x00\r\n",
    b"099 closing\r\n",
    b"not a status\r\n",
    b"221-more\r\n" * 64 + b"221 done\r\n",
])
def test_malformed_quit_does_not_replace_validated_data_acceptance(tmp_path, monkeypatch, reply):
    result, _peer = deliver(tmp_path, monkeypatch, b"250 accepted\r\n", quit_reply=reply)
    assert result.status == "DELIVERED"
    assert result.code == "NOTIFICATION_SMTP_ACCEPTED"


@pytest.mark.parametrize("reply,expected", [
    (b"221 closing\r\n", "DELIVERED"),
    (b"221\r\n", "DELIVERED"),
    (b"", "DELIVERED"),
    (b"500 quit rejected\r\n", "DELIVERED"),
    (b"221 " + b"x" * 507 + b"\r\n", "DELIVERED"),
])
def test_current_quit_and_eof_policy_remains_explicit(tmp_path, monkeypatch, reply, expected):
    result, _peer = deliver(tmp_path, monkeypatch, b"250 accepted\r\n", quit_reply=reply)
    assert result.status == expected
