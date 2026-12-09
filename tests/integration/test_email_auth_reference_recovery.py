"""Owned TLS proves native AUTH credentials are released before later SMTP work."""
import pytest

from services.notifications.configuration import parse_config
from services.notifications.providers.email import EmailProvider
from tests.integration.test_email_notification_live import (
    PASSWORD, SMTPPeer, factory_for, tls_contexts,
)
from tests.unit.test_email_provider import config_data, event


@pytest.mark.parametrize("accepted", [True, False], ids=["accepted-auth", "rejected-auth"])
def test_actual_tls_auth_clears_native_references_before_next_protocol_stage(tmp_path, accepted):
    with tls_contexts() as (server, trusted), SMTPPeer(tls_context=server,
            auth=("mjobs-app", PASSWORD if accepted else "synthetic-other-password")) as sink:
        factory = factory_for(sink, trusted)
        clients = []
        observed = []

        def capture_factory(*args, **kwargs):
            client = factory(*args, **kwargs)
            clients.append(client)
            original_send = client.send

            def capture_send(data):
                verb = data.encode("ascii") if isinstance(data, str) else data
                if verb.lower().startswith((b"mail ", b"quit")):
                    observed.append((verb.split(b" ", 1)[0].strip().lower(),
                                     getattr(client, "user", ""), getattr(client, "password", "")))
                return original_send(data)

            client.send = capture_send
            return client

        sender = EmailProvider(parse_config(config_data(tmp_path, request_timeout=2)),
            smtp_factory=capture_factory, environ={"SMTP_SYNTHETIC_PASSWORD": PASSWORD})
        result = sender.send(event())
        expected = ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED") if accepted else ("REJECTED", "NOTIFICATION_AUTH_REJECTED")
        assert (result.status, result.code) == expected
        assert sink.peer_closed.wait(1) and sink.errors == []
        assert len(sink.messages) == int(accepted)
        assert [phase for phase, *_ in observed] == ([b"mail", b"quit"] if accepted else [b"quit"])
        assert all(username == password == "" for _, username, password in observed)
        assert len(clients) == 1 and clients[0].user == clients[0].password == ""
        assert clients[0].sock is None
        assert PASSWORD not in repr(result)
