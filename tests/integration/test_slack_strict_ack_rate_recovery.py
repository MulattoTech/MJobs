"""Recovered strict Slack acknowledgement/rate contracts over owned synthetic wire.

The real provider keeps its fixed HTTPS logical origin. Only the test transport
maps that request to an ephemeral peer created by this process.
"""
import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError
from services.notifications.journal import DeliveryJournal
from services.notifications.providers import create_provider
from services.notifications.runner import run_once
from tests.integration.test_notification_delivery import Clock, add_operation, make_store
from tests.integration.test_slack_notification_live import (
    HTTPPeer, LoopbackTransport, TOKEN, local_provider,
)
from tests.unit.test_slack_provider import config_data, event


@pytest.mark.parametrize("body", [b"ok ", b"\tok", b"ok\r\n", b"invalid_token"])
def test_nonexact_wire_ack_is_uncertain_and_cannot_be_replayed(tmp_path, body):
    clock = Clock()
    store = make_store(tmp_path)
    config = parse_config(config_data(tmp_path))
    journal = DeliveryJournal(config, clock=clock)
    try:
        add_operation(store, clock)
        with HTTPPeer(body=body) as peer, LoopbackTransport(peer.port) as transport:
            provider = create_provider(config, transport=transport,
                                       environ={"SLACK_SYNTHETIC_TOKEN": TOKEN})
            result = run_once(store, config, journal, provider)
            assert result["attempted"] == 1
            assert result["outcome"] == "NOTIFICATION_ACK_INVALID"
            row = journal.status()["deliveries"][0]
            assert row["status"] == "UNKNOWN"
            assert journal.status()["destination_paused"] is False
            assert journal.status()["pause_code"] is None
            clock.advance(120)
            reopened = DeliveryJournal(config, clock=clock)
            with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
                reopened.retry(row["event_key"])
            assert run_once(store, config, reopened, provider)["attempted"] == 0
            assert len(peer.requests) == 1
        assert transport.closed and not peer.thread.is_alive()
    finally:
        store.engine.dispose()


@pytest.mark.parametrize("headers", [
    [],
    [("Retry-After", "1"), ("retry-after", "2")],
    [("Retry-After", "1.5")],
    [("Retry-After", "Wed, 21 Oct 2015 07:28:00 GMT")],
    [("Retry-After", "31536001")],
    [("Retry-After", "-1")],
], ids=["missing", "duplicate", "fraction", "http-date", "over-bound", "negative"])
def test_unsupported_wire_rate_reply_persists_destination_stop(tmp_path, headers):
    clock = Clock()
    store = make_store(tmp_path)
    config = parse_config(config_data(tmp_path))
    journal = DeliveryJournal(config, clock=clock)
    try:
        add_operation(store, clock, "first-owned-operation")
        with HTTPPeer(status=429, body=b"PRIVATE_RATE_DETAIL", headers=headers) as peer:
            with LoopbackTransport(peer.port) as transport:
                provider = create_provider(config, transport=transport,
                                           environ={"SLACK_SYNTHETIC_TOKEN": TOKEN})
                result = run_once(store, config, journal, provider)
                assert result["attempted"] == 1
                assert result["outcome"] == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
                status = journal.status()
                row = status["deliveries"][0]
                assert row["status"] == "REJECTED"
                assert status["destination_paused"] is True
                assert status["pause_code"] == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
                assert status["pause_event_key"] == row["event_key"]
                assert "PRIVATE_RATE_DETAIL" not in repr(result) + repr(status)
                clock.advance(120)
                reopened = DeliveryJournal(config, clock=clock)
                add_operation(store, clock, "second-owned-operation")
                with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
                    reopened.retry(row["event_key"])
                assert run_once(store, config, reopened, provider)["attempted"] == 0
                assert reopened.status()["destination_paused"] is True
                assert len(peer.requests) == 1
            assert transport.closed
        assert not peer.thread.is_alive()
    finally:
        store.engine.dispose()


@pytest.mark.parametrize("delay", [0, 1, 31536000])
def test_supported_wire_rate_boundaries_preserve_conservative_delay(tmp_path, delay):
    with HTTPPeer(status=429, body=b"", headers=[("Retry-After", str(delay))]) as peer:
        with LoopbackTransport(peer.port) as transport:
            result = local_provider(tmp_path, transport).send(event())
            assert (result.status, result.code, result.retry_after) == (
                "REJECTED", "NOTIFICATION_RATE_LIMITED", max(1, delay))
            assert len(peer.requests) == 1
        assert transport.closed
    assert not peer.thread.is_alive()
