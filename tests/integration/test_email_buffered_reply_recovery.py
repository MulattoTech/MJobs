"""Reject premature SMTP replies using a real owned TLS stream."""
import socket

import pytest

from tests.integration.test_email_notification_live import (
    PASSWORD, SMTPPeer, provider, event, tls_contexts,
)


@pytest.fixture(autouse=True)
def synthetic_ehlo_identity(monkeypatch):
    monkeypatch.setattr(socket, "getfqdn", lambda *_args: "synthetic.invalid")


class InjectedReplyContext:
    """Alter only the owned server's wire reply, never the production client."""
    def __init__(self, inner, prefix, extra):
        self.inner, self.prefix, self.extra = inner, prefix, extra
        self.injections = 0

    def wrap_socket(self, *args, **kwargs):
        native = self.inner.wrap_socket(*args, **kwargs)
        owner = self

        class ReplySocket:
            def __getattr__(self, name):
                return getattr(native, name)

            def sendall(self, data, *send_args, **send_kwargs):
                if owner.injections == 0 and data.startswith(owner.prefix):
                    data += owner.extra
                    owner.injections += 1
                return native.sendall(data, *send_args, **send_kwargs)

        return ReplySocket()


def test_buffered_unsolicited_greeting_reply_blocks_first_command(tmp_path):
    with tls_contexts() as (server, trusted):
        injected = InjectedReplyContext(server, b"220 ", b"250 premature greeting reply\r\n")
        with SMTPPeer(tls_context=injected, auth=("mjobs-app", PASSWORD)) as sink:
            result = provider(tmp_path, sink, trusted).send(event())
            assert sink.peer_closed.wait(1)
            assert injected.injections == 1 and sink.tls_established.is_set()
            assert sink.commands == [], "No command may follow a buffered unsolicited greeting reply"
            assert sink.messages == []
            assert (result.status, result.code) == ("REJECTED", "NOTIFICATION_NOT_CONNECTED")


@pytest.mark.parametrize("extra", [b"250 early accepted\r\n", b"550 early rejected\r\n"],
                         ids=["early-positive", "early-negative"])
def test_buffered_reply_after_354_prevents_any_message_body(tmp_path, extra):
    with tls_contexts() as (server, trusted):
        injected = InjectedReplyContext(server, b"354 ", extra)
        with SMTPPeer(tls_context=injected, auth=("mjobs-app", PASSWORD)) as sink:
            result = provider(tmp_path, sink, trusted).send(event())
            assert sink.peer_closed.wait(1)
            assert injected.injections == 1
            assert sink.messages == [], "Premature DATA acknowledgement must not authorize a body write"
            assert not sink.body_received.is_set()
            verbs = [line.split(b" ", 1)[0].strip().upper() for _, line in sink.commands]
            assert verbs == [b"EHLO", b"AUTH", b"MAIL", b"RCPT", b"DATA"]
            assert (result.status, result.code) == ("UNKNOWN", "NOTIFICATION_SMTP_UNCERTAIN")


def test_buffered_unsolicited_reply_cannot_confirm_later_quit(tmp_path):
    with tls_contexts() as (server, trusted):
        injected = InjectedReplyContext(server, b"250 accepted ", b"221 premature quit reply\r\n")
        with SMTPPeer(tls_context=injected, auth=("mjobs-app", PASSWORD)) as sink:
            result = provider(tmp_path, sink, trusted).send(event())
            assert sink.peer_closed.wait(1)
            assert injected.injections == 1 and len(sink.messages) == 1
            verbs = [line.split(b" ", 1)[0].strip().upper() for _, line in sink.commands]
            assert verbs[-1] == b"DATA" and b"QUIT" not in verbs
            assert (result.status, result.code) == ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
