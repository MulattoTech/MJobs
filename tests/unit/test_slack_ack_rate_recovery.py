"""Strict Slack native acknowledgement and explicit-retry safety, synthetic only."""
from datetime import datetime, timezone

import httpx
import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError
from services.notifications.events import event_from_row
from services.notifications.journal import DeliveryJournal
from services.notifications.providers.slack import SlackProvider
from tests.unit.test_slack_provider import config_data, event

TOKEN = "synthetic_slack_webhook_secret"


class UnreadRateBody(httpx.SyncByteStream):
    def __init__(self):
        self.closed = 0
    def __iter__(self):
        raise AssertionError("A rate-limit result must not consume the response body")
        yield b""
    def close(self):
        self.closed += 1


def provider(config, replies, requests):
    def handle(request):
        requests.append(request)
        assert request.method == "POST" and request.url.host == "hooks.slack.com"
        assert str(request.url).endswith("/" + TOKEN)
        return replies.pop(0)
    return SlackProvider(config, transport=httpx.MockTransport(handle),
                         environ={"SLACK_SYNTHETIC_TOKEN": TOKEN})


@pytest.mark.parametrize("body", [b"ok", b"", b"ok\n", b"ok\r\n", b" ok", b"ok ", b"\tok",
    b"okay", b"okok", b"ok\x00", b'{"ok":true}', b"\xef\xbb\xbfok", b"\xff",
    b"invalid_token", b"no_active_hooks", b"no_team"])
def test_only_exact_native_ok_confirms_delivery(tmp_path, body):
    config = parse_config(config_data(tmp_path)); requests = []
    response = httpx.Response(200, headers={"Content-Type": "text/plain"}, content=body)
    result = provider(config, [response], requests).send(event())
    assert (result.status, result.code) == (("DELIVERED", "NOTIFICATION_SERVER_ACKNOWLEDGED")
        if body == b"ok" else ("UNKNOWN", "NOTIFICATION_ACK_INVALID"))
    assert len(requests) == 1 and response.is_closed
    assert TOKEN not in repr(result)


@pytest.mark.parametrize("value,delay", [("0", 1), ("1", 1), ("60", 60), ("0007", 7),
    ("31536000", 31536000), ("0" * 128, 1), ("0" * 120 + "31536000", 31536000)])
def test_single_bounded_decimal_retry_hint_is_preserved_without_body_read(tmp_path, value, delay):
    stream = UnreadRateBody(); requests = []
    response = httpx.Response(429, headers=[("Retry-After", value)], stream=stream)
    result = provider(parse_config(config_data(tmp_path)), [response], requests).send(event())
    assert (result.status, result.code, result.retry_after) == ("REJECTED", "NOTIFICATION_RATE_LIMITED", delay)
    assert len(requests) == stream.closed == 1
    assert result.message_id is None


UNSUPPORTED = [
    [], [("Retry-After", "1"), ("retry-after", "1")], [("Retry-After", "1,2")],
    [("Retry-After", "")], [("Retry-After", "-1")], [("Retry-After", "+1")],
    [("Retry-After", "1.5")], [("Retry-After", "nan")], [("Retry-After", "Infinity")],
    [("Retry-After", "1e2")], [("Retry-After", " 1 ")], [("Retry-After", "31536001")],
    [("Retry-After", "9" * 129)], [("Retry-After", "0" * 129)],
    [("Retry-After", "Fri, 13 Nov 2026 12:00:00 GMT")],
    [("Retry-After", "Friday, 13-Nov-26 12:00:00 GMT")],
    [("Retry-After", "Fri Nov 13 12:00:00 2026")],
    [(b"retry-after", "١".encode("utf-8"))],
]


@pytest.mark.parametrize("headers", UNSUPPORTED)
def test_unsupported_retry_hint_never_invents_a_delay_or_reads_body(tmp_path, headers):
    stream = UnreadRateBody(); requests = []
    response = httpx.Response(429, headers=headers, stream=stream)
    result = provider(parse_config(config_data(tmp_path)), [response], requests).send(event())
    assert (result.status, result.code, result.retry_after) == ("REJECTED", "NOTIFICATION_RATE_LIMIT_UNSUPPORTED", 0)
    assert len(requests) == stream.closed == 1
    assert result.message_id is None


def queued(config, clock):
    journal = DeliveryJournal(config, clock=lambda: clock[0])
    clock[0] += 1
    observed = event_from_row({"id": "synthetic-slack-operation", "kind": "DISCOVER", "state": "COMPLETED",
        "updated_at": datetime.fromtimestamp(clock[0], timezone.utc).isoformat(), "attempt_count": 1})
    assert journal.enqueue_page([observed], expected_cursor="", next_cursor="synthetic") == 1
    claimed, token = journal.claim_next()
    assert claimed.event_key == observed.event_key
    return journal, observed, token


@pytest.mark.parametrize("headers", [[], [("Retry-After", "1"), ("Retry-After", "2")],
    [("Retry-After", "1.5")], [("Retry-After", "Fri, 13 Nov 2026 12:00:00 GMT")],
    [("Retry-After", "31536001")]])
def test_actual_unsupported_provider_result_stays_permanently_paused_after_restart(tmp_path, headers):
    config = parse_config(config_data(tmp_path)); clock = [1800000000.0]
    journal, observed, token = queued(config, clock)
    requests = []; stream = UnreadRateBody()
    sender = provider(config, [httpx.Response(429, headers=headers, stream=stream)], requests)
    journal.finish(observed.event_key, token, sender.send(observed))
    clock[0] += 100000000
    reopened = DeliveryJournal(config, clock=lambda: clock[0])
    assert reopened.status()["pause_code"] == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
    assert reopened.status()["destination_paused"] is True
    assert reopened.claim_next() is None
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_UNSAFE$"):
        reopened.retry(observed.event_key)
    assert len(requests) == stream.closed == 1


def test_valid_rate_result_requires_due_explicit_retry_and_never_replays_automatically(tmp_path):
    config = parse_config(config_data(tmp_path)); clock = [1800000000.0]
    journal, observed, token = queued(config, clock)
    requests = []; stream = UnreadRateBody()
    sender = provider(config, [httpx.Response(429, headers={"Retry-After": "23"}, stream=stream),
        httpx.Response(200, headers={"Content-Type": "text/plain"}, content=b"ok")], requests)
    journal.finish(observed.event_key, token, sender.send(observed))
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_NOT_DUE$"):
        journal.retry(observed.event_key)
    clock[0] += 24
    reopened = DeliveryJournal(config, clock=lambda: clock[0])
    assert reopened.claim_next() is None and len(requests) == 1
    reopened.retry(observed.event_key)
    claimed, reservation = reopened.claim_next()
    result = sender.send(claimed)
    reopened.finish(claimed.event_key, reservation, result)
    assert result.status == "DELIVERED" and len(requests) == 2
    assert reopened.status()["counts"] == {"DELIVERED": 1}
