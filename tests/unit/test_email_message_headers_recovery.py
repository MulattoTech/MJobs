"""Historical opaque fixed-domain identity and UTC message-generation metadata."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
import socket

from tests.unit.test_email_provider import FakeSMTP, event, make_provider


def test_message_identifiers_are_opaque_unique_and_do_not_query_hostname(tmp_path, monkeypatch):
    def unexpected_hostname(*_args):
        raise AssertionError("Message metadata must not query the machine hostname")
    monkeypatch.setattr(socket, "getfqdn", unexpected_hostname)
    sender = make_provider(tmp_path)
    assert sender.send(event()).status == sender.send(event()).status == "DELIVERED"
    messages = [smtp.send_args[0] for smtp in FakeSMTP.instances]
    identifiers = [message["Message-ID"] for message in messages]
    assert len(messages) == len(set(identifiers)) == 2
    for message, identifier in zip(messages, identifiers):
        assert identifier is not None and re.fullmatch(r"<[a-f0-9]{32}@mjobs\.invalid>", identifier)
        assert len(message.get_all("Message-ID")) == 1
        assert "private-operation-id" not in message.as_string()
        assert "synthetic-password-42" not in message.as_string()


def test_message_date_is_single_utc_generation_time(tmp_path):
    before = datetime.now(timezone.utc).replace(microsecond=0)
    assert make_provider(tmp_path).send(event()).status == "DELIVERED"
    after = datetime.now(timezone.utc)
    message = FakeSMTP.instances[0].send_args[0]
    assert message["Date"] is not None
    assert len(message.get_all("Date")) == 1
    observed = parsedate_to_datetime(message["Date"])
    assert observed.utcoffset().total_seconds() == 0
    assert before <= observed <= after
