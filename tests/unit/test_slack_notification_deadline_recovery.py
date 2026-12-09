"""Retained historical Slack deadline and injection contracts under the current API."""
import pytest

from services.notifications.providers import slack
from tests.unit.test_slack_notification_provider import (
    ReplyStream, RecordingTransport, TOKEN, assert_private, sender,
)
from tests.unit.test_slack_provider import event


@pytest.mark.parametrize("phase", ["before_body", "after_body"])
@pytest.mark.parametrize("elapsed,expected", [(9.0, "DELIVERED"), (10.0, "UNKNOWN")])
def test_complete_acknowledgement_respects_the_absolute_request_deadline(
        tmp_path, monkeypatch, caplog, phase, elapsed, expected):
    clock = [100.0]
    monkeypatch.setattr(slack.time, "monotonic", lambda: clock[0])
    class TimedReply(ReplyStream):
        def __iter__(self):
            if phase == "before_body":
                clock[0] += elapsed
            yield b"ok"
            if phase == "after_body":
                clock[0] += elapsed
    stream = TimedReply()
    transport = RecordingTransport(stream)
    result = sender(tmp_path, transport).send(event())
    assert result.status == expected
    assert result.code == ("NOTIFICATION_SERVER_ACKNOWLEDGED" if expected == "DELIVERED"
                           else "NOTIFICATION_DELIVERY_TIMEOUT")
    assert len(transport.requests) == 1
    assert stream.closed == transport.closed == 1
    assert_private(result, caplog)


@pytest.mark.parametrize("explicit_empty_environment", [False, True])
def test_falsey_transport_and_explicit_empty_environment_keep_their_identity(
        tmp_path, monkeypatch, caplog, explicit_empty_environment):
    class FalseyTransport(RecordingTransport):
        def __bool__(self):
            return False
    def unexpected_default_transport(_deadline):
        raise AssertionError("An explicit falsey transport must not fall through to default networking")
    monkeypatch.setattr(slack, "SourceTransport", unexpected_default_transport)
    monkeypatch.setenv("SLACK_SYNTHETIC_TOKEN", TOKEN)
    stream = ReplyStream()
    transport = FalseyTransport(stream)
    provider = sender(tmp_path, transport)
    if explicit_empty_environment:
        provider.environ = {}
    result = provider.send(event())
    if explicit_empty_environment:
        assert result.status == "REJECTED" and result.code == "NOTIFICATION_CREDENTIAL_UNAVAILABLE"
        assert transport.requests == [] and transport.closed == stream.closed == 0
    else:
        assert result.status == "DELIVERED"
        assert len(transport.requests) == 1 and transport.closed == stream.closed == 1
    assert_private(result, caplog)


def test_deadline_expiring_during_client_setup_sends_no_request_and_closes_owned_transport(
        tmp_path, monkeypatch, caplog):
    clock = [100.0]
    monkeypatch.setattr(slack.time, "monotonic", lambda: clock[0])
    stream = ReplyStream()
    transport = RecordingTransport(stream)
    def bounded_setup(_deadline):
        clock[0] += 10.0
        return transport
    monkeypatch.setattr(slack, "SourceTransport", bounded_setup)
    result = sender(tmp_path, None).send(event())
    assert result.status == "UNKNOWN" and result.code == "NOTIFICATION_DELIVERY_TIMEOUT"
    assert transport.requests == [] and transport.closed == 1 and stream.closed == 0
    assert_private(result, caplog)
