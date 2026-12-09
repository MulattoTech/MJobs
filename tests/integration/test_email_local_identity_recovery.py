"""Historical native SMTP identity never resolves or transmits machine identity."""
import socket
import ssl

import pytest

from services.notifications.configuration import parse_config
from services.notifications.providers.email import EmailProvider, _DeadlineSMTP_SSL
from tests.integration.test_email_notification_live import PASSWORD, SMTPPeer, provider, tls_contexts
from tests.unit.test_email_notification_provider import TranscriptSocket
from tests.unit.test_email_provider import config_data, event


@pytest.fixture(autouse=True)
def deny_local_identity_lookup(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("SMTP must not query machine hostname or FQDN")
    monkeypatch.setattr(socket, "getfqdn", denied)
    monkeypatch.setattr(socket, "gethostname", denied)


def test_native_smtp_state_machine_never_resolves_local_hostname(tmp_path):
    peer = TranscriptSocket(b"250 accepted\r\n")

    class NativeTranscript(_DeadlineSMTP_SSL):
        def _get_socket(self, host, port, timeout):
            assert (host, port) == ("smtp.example.test", 465)
            assert self.context.verify_mode == ssl.CERT_REQUIRED and self.context.check_hostname
            return peer

    sender = EmailProvider(parse_config(config_data(tmp_path)), smtp_factory=NativeTranscript,
                           environ={"SMTP_SYNTHETIC_PASSWORD": PASSWORD})
    result = sender.send(event())
    assert (result.status, result.code) == ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
    assert peer.writes[0].lower() == b"ehlo mjobs.invalid\r\n"
    assert peer.closed


def test_actual_owned_tls_sends_only_fixed_synthetic_ehlo(tmp_path):
    with tls_contexts() as (server, trusted):
        with SMTPPeer(tls_context=server, auth=("mjobs-app", PASSWORD)) as sink:
            result = provider(tmp_path, sink, trusted).send(event())
            assert (result.status, result.code) == ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
            assert sink.peer_closed.wait(1)
            assert len(sink.messages) == 1
            ehlo = [line for _, line in sink.commands if line.lower().startswith(b"ehlo")]
            assert ehlo == [b"ehlo mjobs.invalid\r\n"]
            assert sink.errors == []
