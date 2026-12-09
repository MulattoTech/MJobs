"""Recover current-contract Slack store, journal, restart and explicit retry proof."""
import json
import pytest
from sqlalchemy import update
from packages.persistence import models as m
from packages.persistence.store import Store
from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError
from services.notifications.journal import DeliveryJournal
from services.notifications.providers.slack import SlackProvider
from services.notifications.runner import run_once
from tests.integration.test_notification_delivery import Clock, add_operation, make_store, stamp
from tests.integration.test_slack_notification_live import HTTPPeer, LoopbackTransport, TOKEN
from tests.unit.test_slack_provider import config_data


def test_owned_event_and_watermark_then_restart_dedupe_and_distinct_attempt(tmp_path):
    clock = Clock(); store = make_store(tmp_path)
    try:
        add_operation(store, clock, "historical", at=stamp(clock, -10))
        config = parse_config(config_data(tmp_path)); journal = DeliveryJournal(config, clock=clock)
        add_operation(store, clock, "PRIVATE_owned", params={"private": "PRIVATE_DETAIL"})
        add_operation(store, clock, "PRIVATE_foreign", entity="other")
        with HTTPPeer() as peer, LoopbackTransport(peer.port) as transport:
            provider = SlackProvider(config, transport=transport, environ={"SLACK_SYNTHETIC_TOKEN": TOKEN})
            first = run_once(store, config, journal, provider)
            assert (first["queued"], first["attempted"], first["outcome"]) == (1, 1, "NOTIFICATION_SERVER_ACKNOWLEDGED")
            assert peer.connections == len(peer.requests) == 1
            assert "PRIVATE" not in peer.requests[0]["body"].decode() + json.dumps(journal.status())
            clock.advance()
            with store.engine.begin() as db:
                db.execute(update(m.operations).where(m.operations.c.id == "PRIVATE_owned").values(updated_at=stamp(clock), error="PRIVATE_CHANGED"))
            url = store.url; store.engine.dispose(); store = Store(url)
            journal = DeliveryJournal(config, clock=clock)
            assert run_once(store, config, journal, provider)["attempted"] == 0
            with store.engine.begin() as db:
                db.execute(update(m.operations).where(m.operations.c.id == "PRIVATE_owned").values(attempt_count=2, completed_at=stamp(clock)))
            assert run_once(store, config, journal, provider)["attempted"] == 1
            assert journal.status()["counts"] == {"DELIVERED": 2}
            assert peer.connections == len(peer.requests) == 2
    finally:
        store.engine.dispose()


def test_lost_ack_remains_unknown_after_restart_and_rejects_retry(tmp_path):
    clock = Clock(); store = make_store(tmp_path)
    try:
        config = parse_config(config_data(tmp_path)); journal = DeliveryJournal(config, clock=clock)
        add_operation(store, clock)
        with HTTPPeer(mode="lost_ack") as peer, LoopbackTransport(peer.port) as transport:
            provider = SlackProvider(config, transport=transport, environ={"SLACK_SYNTHETIC_TOKEN": TOKEN})
            assert run_once(store, config, journal, provider)["attempted"] == 1
            row = journal.status()["deliveries"][0]; assert row["status"] == "UNKNOWN"
            clock.advance(120); reopened = DeliveryJournal(config, clock=clock)
            with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
                reopened.retry(row["event_key"])
            assert run_once(store, config, reopened, provider)["attempted"] == 0
            assert peer.connections == len(peer.requests) == 1
    finally:
        store.engine.dispose()


def test_supported_rate_delay_persists_and_requires_due_explicit_retry(tmp_path):
    clock = Clock(); store = make_store(tmp_path)
    try:
        config = parse_config(config_data(tmp_path)); journal = DeliveryJournal(config, clock=clock)
        add_operation(store, clock)
        with HTTPPeer(status=429, body=b"", headers=[("Retry-After", "3")]) as peer, LoopbackTransport(peer.port) as transport:
            provider = SlackProvider(config, transport=transport, environ={"SLACK_SYNTHETIC_TOKEN": TOKEN})
            assert run_once(store, config, journal, provider)["outcome"] == "NOTIFICATION_RATE_LIMITED"
            row = journal.status()["deliveries"][0]
            assert row["retry_after_seconds"] == journal.status()["cooldown_seconds"] == 3
            reopened = DeliveryJournal(config, clock=clock)
            with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_NOT_DUE"):
                reopened.retry(row["event_key"])
            clock.advance(3)
            assert run_once(store, config, reopened, provider)["attempted"] == 0
            peer.status, peer.body, peer.headers = 200, b"ok", [("Content-Type", "text/plain")]
            reopened.retry(row["event_key"])
            assert run_once(store, config, reopened, provider)["outcome"] == "NOTIFICATION_SERVER_ACKNOWLEDGED"
            assert peer.connections == len(peer.requests) == 2
    finally:
        store.engine.dispose()


def test_missing_private_file_needs_explicit_retry_before_owned_delivery(tmp_path):
    clock = Clock(); store = make_store(tmp_path)
    try:
        path = tmp_path / "synthetic-token.secret"
        config = parse_config(config_data(tmp_path, token_env="", token_file=str(path)))
        journal = DeliveryJournal(config, clock=clock)
        add_operation(store, clock)
        with HTTPPeer() as peer, LoopbackTransport(peer.port) as transport:
            provider = SlackProvider(config, transport=transport, environ={})
            assert run_once(store, config, journal, provider)["outcome"] == "NOTIFICATION_CREDENTIAL_UNAVAILABLE"
            row = journal.status()["deliveries"][0]
            assert row["status"] == "REJECTED" and peer.connections == 0
            path.write_text(TOKEN, encoding="ascii")
            path.chmod(0o600)
            clock.advance()
            assert run_once(store, config, journal, provider)["attempted"] == 0
            journal.retry(row["event_key"])
            assert run_once(store, config, journal, provider)["outcome"] == "NOTIFICATION_SERVER_ACKNOWLEDGED"
            assert peer.connections == len(peer.requests) == 1
    finally:
        store.engine.dispose()


def test_destination_change_refuses_state_and_secret_rotation_preserves_binding(tmp_path):
    config = parse_config(config_data(tmp_path)); DeliveryJournal(config)
    rotated = parse_config(config_data(tmp_path, token_env="ROTATED_SLACK_SECRET"))
    assert rotated.binding == config.binding
    assert DeliveryJournal(rotated).status()["counts"] == {}
    changed = parse_config(config_data(tmp_path, slack_service_id="B9123456789"))
    assert changed.binding != config.binding
    with pytest.raises(NotificationError, match="NOTIFICATION_STATE_BINDING_MISMATCH"):
        DeliveryJournal(changed)
