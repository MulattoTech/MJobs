"""Wire-to-journal contracts for recovered Discord cooldown and auth outcomes."""
from dataclasses import replace
import json
import time

import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError
from services.notifications.journal import DeliveryJournal
from services.notifications.providers import create_provider
from services.notifications.providers.discord import _Deadline
from services.notifications.runner import run_once
from tests.integration.test_notification_delivery import Clock, add_operation, make_store
from tests.integration.test_discord_notification_live import TOKEN, local_provider
from tests.integration.test_slack_notification_live import HTTPPeer, LoopbackTransport
from tests.unit.test_discord_provider import acknowledgement, config_data, event


@pytest.mark.parametrize("body,headers,code,delay", [
    (b'{"retry_after":740.1}', [("Retry-After", "60"), ("X-RateLimit-Reset-After", "200.01")],
     "NOTIFICATION_RATE_LIMITED", 741),
    (b'{"retry_after":1}', [("X-RateLimit-Reset-After", "400.25")],
     "NOTIFICATION_RATE_LIMITED", 401),
    (b'{"retry_after":31536000}', [], "NOTIFICATION_RATE_LIMITED", 31536000),
    (b'{"retry_after":1}', [("Retry-After", "NaN")], "NOTIFICATION_RATE_LIMIT_UNSUPPORTED", 0),
    (b'{"retry_after":1,"retry_after":1000}', [("Retry-After", "1")],
     "NOTIFICATION_RATE_LIMIT_UNSUPPORTED", 0),
])
def test_real_rate_reply_preserves_longest_delay_or_stops(tmp_path, body, headers, code, delay):
    with HTTPPeer(status=429, body=body, headers=[("Content-Type", "application/json"), *headers]) as peer:
        with LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
            result = local_provider(tmp_path, transport).send(event())
            assert (result.status, result.code, result.retry_after) == ("REJECTED", code, delay)
            assert len(peer.requests) == 1
        assert transport.closed


def test_slow_429_body_cannot_fall_back_to_short_header(tmp_path):
    started = time.monotonic()
    with HTTPPeer(status=429, body=b'{"retry_after":1000}', mode="slow_body",
                  headers=[("Content-Type", "application/json"), ("Retry-After", "1")]) as peer:
        with LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
            result = local_provider(tmp_path, transport).send(event())
            assert (result.status, result.code, result.retry_after) == (
                "REJECTED", "NOTIFICATION_RATE_LIMIT_UNSUPPORTED", 0)
            assert len(peer.requests) == 1
        assert transport.closed
    assert time.monotonic() - started < 4.5


@pytest.mark.parametrize("status,body,code,retry_allowed", [
    (401, b"", "NOTIFICATION_AUTH_REJECTED", True),
    (403, b"", "NOTIFICATION_AUTH_REJECTED", True),
    (404, b"", "NOTIFICATION_DESTINATION_REJECTED", False),
    (429, b'{"retry_after":"1000"}', "NOTIFICATION_RATE_LIMIT_UNSUPPORTED", False),
])
def test_actual_provider_rejection_persists_pause_and_exact_binding(
        tmp_path, status, body, code, retry_allowed):
    clock = Clock()
    store = make_store(tmp_path)
    config = parse_config(config_data(tmp_path))
    journal = DeliveryJournal(config, clock=clock)
    try:
        with HTTPPeer(status=status, body=body, headers=[("Content-Type", "application/json")]) as peer:
            with LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
                provider = create_provider(config, transport=transport,
                                           environ={"DISCORD_SYNTHETIC_TOKEN": TOKEN})
                add_operation(store, clock, "operation-01")
                outcome = run_once(store, config, journal, provider)
                assert outcome["attempted"] == 1 and outcome["outcome"] == code
                first = journal.status()["deliveries"][0]
                key = first["event_key"]
                assert first["status"] == "REJECTED"
                assert journal.status()["pause_code"] == code
                clock.advance(5)
                add_operation(store, clock, "operation-02")
                rotated = replace(config, token_env="ROTATED_SYNTHETIC_TOKEN")
                assert rotated.binding == config.binding
                reopened = DeliveryJournal(rotated, clock=clock)
                assert run_once(store, rotated, reopened, provider)["attempted"] == 0
                assert reopened.status()["pause_event_key"] == key
                with pytest.raises(NotificationError, match="NOTIFICATION_STATE_BINDING_MISMATCH"):
                    DeliveryJournal(replace(config, webhook_id="22345678901234567"), clock=clock)
                assert len(peer.requests) == 1
                if retry_allowed:
                    reopened.retry(key)
                    ack = acknowledgement()
                    ack["content"] = json.loads(peer.requests[0]["body"])["content"]
                    peer.body, peer.status = json.dumps(ack).encode(), 200
                    assert run_once(store, rotated, reopened, provider)["attempted"] == 1
                    assert next(row for row in reopened.status()["deliveries"]
                                if row["event_key"] == key)["status"] == "DELIVERED"
                    assert reopened.status()["destination_paused"] is False
                    assert len(peer.requests) == 2
                else:
                    with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
                        reopened.retry(key)
                    assert reopened.status()["destination_paused"] is True
                    assert len(peer.requests) == 1
    finally:
        store.engine.dispose()


def test_actual_longest_rate_hint_survives_restart_and_due_explicit_retry(tmp_path):
    clock = Clock()
    store = make_store(tmp_path)
    config = parse_config(config_data(tmp_path))
    journal = DeliveryJournal(config, clock=clock)
    try:
        with HTTPPeer(status=429, body=b'{"retry_after":740.1}',
                      headers=[("Content-Type", "application/json"), ("Retry-After", "1"),
                               ("X-RateLimit-Reset-After", "60.5")]) as peer:
            with LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
                provider = create_provider(config, transport=transport,
                                           environ={"DISCORD_SYNTHETIC_TOKEN": TOKEN})
                add_operation(store, clock)
                assert run_once(store, config, journal, provider)["outcome"] == "NOTIFICATION_RATE_LIMITED"
                key = journal.status()["deliveries"][0]["event_key"]
                reopened = DeliveryJournal(config, clock=clock)
                assert reopened.status()["cooldown_seconds"] == 741
                clock.advance(740)
                assert run_once(store, config, reopened, provider)["attempted"] == 0
                with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_NOT_DUE"):
                    reopened.retry(key)
                clock.advance(2)
                reopened.retry(key)
                ack = acknowledgement()
                ack["content"] = json.loads(peer.requests[0]["body"])["content"]
                peer.body, peer.status = json.dumps(ack).encode(), 200
                assert run_once(store, config, reopened, provider)["outcome"] == "NOTIFICATION_SERVER_ACCEPTED"
                assert len(peer.requests) == 2
    finally:
        store.engine.dispose()
