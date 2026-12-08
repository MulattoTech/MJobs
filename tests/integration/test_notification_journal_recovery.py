"""Existing journal upgrades and actual webhook result mapping, using inert fixtures."""
import sqlite3

import httpx
import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult, NotificationError
from services.notifications.events import event_from_row
from services.notifications.journal import DeliveryJournal
from services.notifications.providers import create_provider
from services.notifications.runner import run_once
from tests.integration.test_notification_delivery import Clock, add_operation, make_store, stamp
from tests.unit.test_discord_provider import config_data as discord_data
from tests.unit.test_email_provider import config_data as email_data
from tests.unit.test_notification_configuration import config_data as ntfy_data
from tests.unit.test_slack_provider import config_data as slack_data


CONFIGS = {"discord": discord_data, "slack": slack_data, "email": email_data, "ntfy": ntfy_data}


def enqueue(journal, clock, identifier):
    clock.advance(.01)
    event = event_from_row({"id": identifier, "kind": "DISCOVER", "state": "COMPLETED",
                            "attempt_count": 1, "updated_at": stamp(clock)})
    cursor = journal.scan_position()[1]
    assert journal.enqueue_page([event], expected_cursor=cursor, next_cursor=identifier) == 1
    return event


def legacy_metadata(journal, provider):
    """Remove only the optional pause extension to represent a pre-upgrade v1 journal."""
    with sqlite3.connect(journal.path) as connection:
        connection.execute(
            "DELETE FROM metadata WHERE key IN (?, ?, ?)",
            (f"{provider}_pause_schema", f"{provider}_pause_code", f"{provider}_pause_event_key"),
        )
        return connection.execute("SELECT * FROM deliveries ORDER BY event_key").fetchall()


@pytest.mark.parametrize("provider", CONFIGS)
def test_status_reports_the_configured_provider_without_destination_values(tmp_path, provider):
    config = parse_config(CONFIGS[provider](tmp_path))
    status = DeliveryJournal(config).status()
    assert status["provider"] == provider
    assert "state_path" not in status and "profile_id" not in status


@pytest.mark.parametrize("provider", ["discord", "slack"])
def test_pre_pause_schema1_journal_upgrades_without_reinterpreting_delivery_rows(tmp_path, provider):
    config = parse_config(CONFIGS[provider](tmp_path))
    clock = Clock()
    journal = DeliveryJournal(config, clock=clock)
    first = enqueue(journal, clock, "operation-01")
    journal.mark_tick()
    before = legacy_metadata(journal, provider)
    reopened = DeliveryJournal(config, clock=clock)
    assert reopened.status()["destination_paused"] is False
    assert reopened.status()["last_tick"] == clock()
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute("SELECT * FROM deliveries ORDER BY event_key").fetchall() == before
        assert dict(connection.execute("SELECT key,value FROM metadata"))["binding"] == config.binding
    claimed, _ = reopened.claim_next()
    assert claimed.event_key == first.event_key


@pytest.mark.parametrize("provider", ["discord", "slack"])
@pytest.mark.parametrize("code", ["NOTIFICATION_AUTH_REJECTED", "NOTIFICATION_DESTINATION_REJECTED"])
def test_upgrade_recovers_an_unresolved_destination_rejection_without_sending(tmp_path, provider, code):
    config = parse_config(CONFIGS[provider](tmp_path))
    clock = Clock()
    journal = DeliveryJournal(config, clock=clock)
    event = enqueue(journal, clock, "operation-01")
    enqueue(journal, clock, "operation-02")
    _, token = journal.claim_next()
    journal.finish(event.event_key, token, DeliveryResult("REJECTED", code, retry_after=10))
    before = legacy_metadata(journal, provider)
    clock.advance(2)
    reopened = DeliveryJournal(config, clock=clock)
    status = reopened.status()
    assert status["destination_paused"] is True
    assert status["pause_code"] == code and status["pause_event_key"] == event.event_key
    assert reopened.claim_next() is None
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute("SELECT * FROM deliveries ORDER BY event_key").fetchall() == before
    if code == "NOTIFICATION_AUTH_REJECTED":
        with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_NOT_DUE"):
            reopened.retry(event.event_key)
        clock.advance(9)
        reopened.retry(event.event_key)
        assert reopened.status()["destination_paused"] is False
    else:
        with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
            reopened.retry(event.event_key)


@pytest.mark.parametrize("provider", ["discord", "slack"])
def test_upgrade_prioritizes_permanent_rejection_over_earlier_auth_rejection(tmp_path, provider):
    config = parse_config(CONFIGS[provider](tmp_path))
    clock = Clock()
    journal = DeliveryJournal(config, clock=clock)
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, first_token = journal.claim_next()
    clock.advance(2)
    _, second_token = journal.claim_next()
    journal.finish(first.event_key, first_token, DeliveryResult("REJECTED", "NOTIFICATION_AUTH_REJECTED"))
    journal.finish(second.event_key, second_token, DeliveryResult("REJECTED", "NOTIFICATION_DESTINATION_REJECTED"))
    before = legacy_metadata(journal, provider)
    reopened = DeliveryJournal(config, clock=clock)
    status = reopened.status()
    assert status["pause_event_key"] == second.event_key
    assert status["pause_code"] == "NOTIFICATION_DESTINATION_REJECTED"
    with pytest.raises(NotificationError, match="NOTIFICATION_DESTINATION_PAUSED"):
        reopened.retry(first.event_key)
    with sqlite3.connect(journal.path) as connection:
        assert connection.execute("SELECT * FROM deliveries ORDER BY event_key").fetchall() == before


@pytest.mark.parametrize("provider", ["discord", "slack"])
@pytest.mark.parametrize("damage", ["missing-key", "missing-version", "unknown-version"])
def test_partial_or_unknown_pause_extension_fails_closed(tmp_path, provider, damage):
    config = parse_config(CONFIGS[provider](tmp_path))
    journal = DeliveryJournal(config)
    with sqlite3.connect(journal.path) as connection:
        if damage == "missing-key":
            connection.execute("DELETE FROM metadata WHERE key=?", (f"{provider}_pause_code",))
        elif damage == "missing-version":
            connection.execute("DELETE FROM metadata WHERE key=?", (f"{provider}_pause_schema",))
        else:
            connection.execute("UPDATE metadata SET value='999' WHERE key=?", (f"{provider}_pause_schema",))
    with pytest.raises(NotificationError, match="NOTIFICATION_STATE_INVALID"):
        DeliveryJournal(config)


@pytest.mark.parametrize("provider,status,body,code", [
    ("discord", 401, "", "NOTIFICATION_DESTINATION_REJECTED"),
    ("discord", 403, "", "NOTIFICATION_DESTINATION_REJECTED"),
    ("discord", 404, "", "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 401, "", "NOTIFICATION_AUTH_REJECTED"),
    ("slack", 400, "", "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 403, "", "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 404, "", "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 200, "invalid_token", "NOTIFICATION_AUTH_REJECTED"),
])
def test_actual_current_webhook_rejection_pauses_later_owned_events(
    tmp_path, provider, status, body, code,
):
    config = parse_config(CONFIGS[provider](tmp_path))
    clock = Clock()
    journal = DeliveryJournal(config, clock=clock)
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(status, text=body, headers={"content-type": "text/plain"})

    sender = create_provider(
        config, transport=httpx.MockTransport(handler),
        environ={config.token_env: "synthetic_token"},
    )
    store = make_store(tmp_path)
    try:
        add_operation(store, clock, "operation-01")
        assert run_once(store, config, journal, sender)["attempted"] == 1
        assert journal.status()["pause_code"] == code
        clock.advance()
        add_operation(store, clock, "operation-02")
        assert run_once(store, config, DeliveryJournal(config, clock=clock), sender)["attempted"] == 0
        assert len(requests) == 1
        assert journal.status()["counts"] == {"REJECTED": 1, "PENDING": 1}
    finally:
        store.engine.dispose()
