"""Read generated MIME metadata from an actual owned implicit-TLS SMTP peer."""
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
import re
import socket

from tests.integration.test_email_notification_live import (
    PASSWORD, SMTPPeer, provider, event, tls_contexts,
)


def test_opaque_message_id_and_utc_date_reach_owned_tls_peer(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "getfqdn", lambda *_args: "synthetic.invalid")
    before = datetime.now(timezone.utc).replace(microsecond=0)
    with tls_contexts() as (server, trusted):
        with SMTPPeer(tls_context=server, auth=("mjobs-app", PASSWORD)) as sink:
            sender = provider(tmp_path, sink, trusted)
            for _ in range(2):
                result = sender.send(event())
                assert (result.status, result.code) == ("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
                assert sink.peer_closed.wait(1)
            assert len(sink.messages) == 2
            messages = [BytesParser(policy=policy.default).parsebytes(raw) for raw in sink.messages]
            identifiers = [message["Message-ID"] for message in messages]
            assert len(set(identifiers)) == 2
            after = datetime.now(timezone.utc)
            for raw, message, identifier in zip(sink.messages, messages, identifiers):
                assert identifier is not None and re.fullmatch(r"<[a-f0-9]{32}@mjobs\.invalid>", identifier)
                assert message["Date"] is not None
                observed = parsedate_to_datetime(message["Date"])
                assert observed.utcoffset().total_seconds() == 0
                assert before <= observed <= after
                assert message["Subject"] == "MJobs activity"
                assert message.get_content().strip() == event().message
                assert message["To"] == "owner@example.test"
                assert b"private-operation-id" not in raw and PASSWORD.encode() not in raw
            assert sink.errors == []
