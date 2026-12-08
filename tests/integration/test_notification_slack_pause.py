"""Slack common journal/Store/CLI behavior using explicit result stubs, not the adapter."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import socket
import sqlite3
import threading
from types import SimpleNamespace

import pytest

from cli import notifications as cli
from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult, NotificationError
from services.notifications.events import event_from_row
from services.notifications.journal import DeliveryJournal
from services.notifications.runner import run_once
from tests.integration.test_notification_delivery import Clock, add_operation, make_store, stamp
from tests.unit.test_slack_provider import config_data as slack_data


AUTH = "NOTIFICATION_AUTH_REJECTED"
UNAVAILABLE = "NOTIFICATION_DESTINATION_UNAVAILABLE"
UNSUPPORTED_RATE = "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
PERMANENT = ("NOTIFICATION_DESTINATION_REJECTED", UNAVAILABLE, UNSUPPORTED_RATE)


class ResultProvider:
    """A deliberately explicit common-contract stub; it reads no webhook URL."""
    def __init__(self, *results):
        self.results = list(results)
        self.sent = []

    def send(self, event):
        self.sent.append(event.event_key)
        if not self.results:
            raise AssertionError("Unexpected additional provider attempt")
        return self.results.pop(0)


def forbid(*args, **kwargs):
    raise AssertionError("Unexpected provider construction or network")


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "socket", forbid)
    monkeypatch.setattr(socket, "getaddrinfo", forbid)
    clock = Clock()
    config = parse_config(slack_data(tmp_path))
    return config, clock, DeliveryJournal(config, clock=clock)


def enqueue(journal, clock, identifier):
    clock.advance(.01)
    event = event_from_row({"id": identifier, "kind": "DISCOVER", "state": "COMPLETED",
                            "attempt_count": 1, "updated_at": stamp(clock)})
    assert event is not None
    cursor = journal.scan_position()[1]
    assert journal.enqueue_page([event], expected_cursor=cursor, next_cursor=identifier) == 1
    return event


def delivery(journal, key):
    return next(row for row in journal.status()["deliveries"] if row["event_key"] == key)


@pytest.mark.parametrize("code", [AUTH, *PERMANENT])
def test_slack_pause_survives_restart_secret_replacement_and_new_owned_store_events(
    tmp_path, context, monkeypatch, code,
):
    config, clock, _ = context
    secret = tmp_path / "private.webhook"
    secret.write_text("first synthetic secret contents", encoding="ascii")
    config = replace(config, token_env="", token_file=str(secret))
    journal = DeliveryJournal(config, clock=clock)
    provider = ResultProvider(DeliveryResult("REJECTED", code))
    store = make_store(tmp_path)
    try:
        add_operation(store, clock, "operation-01")
        assert run_once(store, config, journal, provider)["attempted"] == 1
        key, = provider.sent
        secret.write_text("replacement must not trigger a send", encoding="ascii")
        clock.advance()
        add_operation(store, clock, "operation-02")
        changed_reference = replace(config, token_file="", token_env="OTHER_SLACK_REFERENCE")
        assert changed_reference.binding == config.binding
        reopened = DeliveryJournal(changed_reference, clock=clock)
        assert run_once(store, changed_reference, reopened, provider)["attempted"] == 0
        clock.advance(100_000_000)
        assert run_once(store, config, DeliveryJournal(config, clock=clock), provider)["attempted"] == 0
        status = reopened.status()
        assert provider.sent == [key]
        assert status["counts"] == {"REJECTED": 1, "PENDING": 1}
        assert status["destination_paused"] is True
        assert status["pause_code"] == code
        assert status["pause_event_key"] == key
        assert status["cooldown_seconds"] == 0
        assert delivery(reopened, key)["attempts"] == 1
        if code in PERMANENT:
            with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_UNSAFE$"):
                reopened.retry(key)
            assert DeliveryJournal(config, clock=clock).status()["pause_code"] == code
    finally:
        store.engine.dispose()


def test_slack_auth_pause_requires_its_own_due_explicit_retry_and_stops_after_three_attempts(context):
    config, clock, journal = context
    other = enqueue(journal, clock, "operation-01")
    blocked = enqueue(journal, clock, "operation-02")
    first, first_token = journal.claim_next()
    assert first.event_key == other.event_key
    clock.advance(2)
    second, second_token = journal.claim_next()
    assert second.event_key == blocked.event_key
    journal.finish(other.event_key, first_token, DeliveryResult("REJECTED", "NOTIFICATION_CREDENTIAL_UNAVAILABLE"))
    journal.finish(blocked.event_key, second_token, DeliveryResult("REJECTED", AUTH, retry_after=30))
    reopened = DeliveryJournal(config, clock=clock)
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_DESTINATION_PAUSED$"):
        reopened.retry(other.event_key)
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_NOT_DUE$"):
        reopened.retry(blocked.event_key)
    assert reopened.claim_next() is None
    assert reopened.status()["pause_event_key"] == blocked.event_key
    clock.advance(31)
    reopened.retry(blocked.event_key)
    assert DeliveryJournal(config, clock=clock).status()["destination_paused"] is False
    for attempt in (2, 3):
        event, token = reopened.claim_next()
        assert event.event_key == blocked.event_key
        reopened.finish(event.event_key, token, DeliveryResult("REJECTED", AUTH))
        assert delivery(reopened, blocked.event_key)["attempts"] == attempt
        clock.advance(2)
        if attempt == 2:
            reopened.retry(blocked.event_key)
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_EXHAUSTED$"):
        reopened.retry(blocked.event_key)
    assert DeliveryJournal(config, clock=clock).status()["pause_code"] == AUTH
    assert reopened.claim_next() is None


@pytest.mark.parametrize("first_code,second_code,expected_owner", [
    (AUTH, AUTH, 0),
    (AUTH, UNAVAILABLE, 1), (AUTH, UNSUPPORTED_RATE, 1),
    (UNAVAILABLE, AUTH, 0), (UNSUPPORTED_RATE, AUTH, 0),
    (UNAVAILABLE, UNSUPPORTED_RATE, 0), (UNSUPPORTED_RATE, UNAVAILABLE, 0),
])
def test_slack_racing_rejections_preserve_first_auth_owner_and_permanent_precedence(
    context, first_code, second_code, expected_owner,
):
    config, clock, journal = context
    events = [enqueue(journal, clock, "operation-01"), enqueue(journal, clock, "operation-02")]
    _, first_token = journal.claim_next()
    clock.advance(2)
    _, second_token = journal.claim_next()
    journal.finish(events[0].event_key, first_token, DeliveryResult("REJECTED", first_code))
    journal.finish(events[1].event_key, second_token, DeliveryResult("REJECTED", second_code))
    expected_code = (first_code, second_code)[expected_owner]
    reopened = DeliveryJournal(config, clock=clock)
    assert reopened.status()["pause_code"] == expected_code
    assert reopened.status()["pause_event_key"] == events[expected_owner].event_key
    enqueue(reopened, clock, "operation-03")
    clock.advance(2)
    assert reopened.claim_next() is None
    if expected_code in PERMANENT:
        for event in events:
            with pytest.raises(NotificationError):
                reopened.retry(event.event_key)
        assert reopened.status()["pause_code"] == expected_code
    else:
        with pytest.raises(NotificationError, match=r"^NOTIFICATION_DESTINATION_PAUSED$"):
            reopened.retry(events[1].event_key)
        assert reopened.status()["pause_event_key"] == events[0].event_key


@pytest.mark.parametrize("code", PERMANENT)
@pytest.mark.parametrize("later", [
    DeliveryResult("DELIVERED", "NOTIFICATION_SERVER_ACKNOWLEDGED"),
    DeliveryResult("UNKNOWN", "NOTIFICATION_TRANSPORT_UNCERTAIN"),
])
def test_slack_permanent_stop_survives_an_already_reserved_completion(context, code, later):
    config, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, first_token = journal.claim_next()
    clock.advance(2)
    _, second_token = journal.claim_next()
    journal.finish(first.event_key, first_token, DeliveryResult("REJECTED", code))
    journal.finish(second.event_key, second_token, later)
    reopened = DeliveryJournal(config, clock=clock)
    assert reopened.status()["pause_code"] == code
    assert reopened.status()["pause_event_key"] == first.event_key
    enqueue(reopened, clock, "operation-03")
    clock.advance(2)
    assert reopened.claim_next() is None


def test_slack_wrong_reservation_cannot_commit_a_result_or_pause(context):
    config, clock, journal = context
    event = enqueue(journal, clock, "operation-01")
    _, token = journal.claim_next()
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_DELIVERY_OWNERSHIP_LOST$"):
        journal.finish(event.event_key, "wrong-owner", DeliveryResult("REJECTED", UNAVAILABLE))
    status = DeliveryJournal(config, clock=clock).status()
    assert status["counts"] == {"SENDING": 1}
    assert status["destination_paused"] is False
    journal.finish(event.event_key, token, DeliveryResult("REJECTED", UNAVAILABLE))
    assert DeliveryJournal(config, clock=clock).status()["pause_code"] == UNAVAILABLE


def test_slack_observer_reads_rejection_and_pause_from_one_committed_snapshot(context):
    config, clock, journal = context
    event = enqueue(journal, clock, "operation-01")
    _, token = journal.claim_next()
    observer = DeliveryJournal(config, clock=clock)
    barrier = threading.Barrier(2)

    def finish():
        barrier.wait(timeout=3)
        journal.finish(event.event_key, token, DeliveryResult("REJECTED", AUTH))

    observations = [observer.status()]
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(finish)
        barrier.wait(timeout=3)
        observations.extend(observer.status() for _ in range(12))
        future.result(timeout=3)
    observations.append(observer.status())
    for status in observations:
        row, = status["deliveries"]
        rejected = row["status"] == "REJECTED"
        assert status["destination_paused"] == rejected
        assert status["pause_code"] == (AUTH if rejected else None)
        assert status["pause_event_key"] == (event.event_key if rejected else None)
    assert observations[-1]["destination_paused"] is True


@pytest.mark.parametrize("code", ["NOTIFICATION_RATE_LIMITED", "NOTIFICATION_NOT_CONNECTED"])
def test_slack_supported_cooldown_blocks_new_reservations_without_replaying_rejection(context, code):
    _, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, token = journal.claim_next()
    journal.finish(first.event_key, token, DeliveryResult("REJECTED", code, retry_after=10))
    assert journal.status()["destination_paused"] is False
    assert journal.claim_next() is None
    clock.advance(11)
    event, _ = journal.claim_next()
    assert event.event_key == second.event_key
    assert delivery(journal, first.event_key)["status"] == "REJECTED"
    assert delivery(journal, first.event_key)["attempts"] == 1


@pytest.mark.parametrize("finish_unknown", [False, True])
def test_slack_interrupted_or_uncertain_attempt_never_replays_after_reopen(context, finish_unknown):
    config, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, token = journal.claim_next()
    if finish_unknown:
        journal.finish(first.event_key, token, DeliveryResult("UNKNOWN", "NOTIFICATION_TRANSPORT_UNCERTAIN"))
    clock.advance(61)
    reopened = DeliveryJournal(config, clock=clock)
    assert delivery(reopened, first.event_key)["status"] == "UNKNOWN"
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_UNSAFE$"):
        reopened.retry(first.event_key)
    event, _ = reopened.claim_next()
    assert event.event_key == second.event_key
    assert delivery(reopened, first.event_key)["attempts"] == 1


@pytest.mark.parametrize("code", PERMANENT)
def test_slack_changed_destination_refuses_old_state_and_does_not_migrate_queued_events(tmp_path, context, code):
    config, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    enqueue(journal, clock, "operation-02")
    _, token = journal.claim_next()
    journal.finish(first.event_key, token, DeliveryResult("REJECTED", code))
    changed = replace(config, slack_team_id="T0987654321")
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_STATE_BINDING_MISMATCH$"):
        DeliveryJournal(changed, clock=clock)
    fresh = DeliveryJournal(replace(changed, state_path=str(tmp_path / "new-binding.sqlite3")), clock=clock)
    assert fresh.status()["counts"] == {}
    assert fresh.status()["destination_paused"] is False
    assert DeliveryJournal(config, clock=clock).status()["counts"] == {"PENDING": 1, "REJECTED": 1}
    assert DeliveryJournal(config, clock=clock).status()["pause_code"] == code


@pytest.mark.parametrize("metadata", [
    {},
    {"slack_pause_code": AUTH, "slack_pause_event_key": ""},
    {"slack_pause_code": "", "slack_pause_event_key": "a" * 64},
    {"slack_pause_code": "PRIVATE_UNKNOWN_CODE", "slack_pause_event_key": "a" * 64},
    {"slack_pause_code": AUTH, "slack_pause_event_key": "not-a-canonical-event"},
])
def test_slack_missing_or_invalid_pause_metadata_fails_closed_on_reopen(context, metadata):
    config, clock, journal = context
    with sqlite3.connect(journal.path) as connection:
        connection.execute("DELETE FROM metadata WHERE key IN ('slack_pause_code','slack_pause_event_key')")
        connection.executemany("INSERT INTO metadata(key,value) VALUES (?,?)", metadata.items())
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_STATE_INVALID$"):
        DeliveryJournal(config, clock=clock)


@pytest.mark.parametrize("code,retry_after", [(AUTH, 0), (AUTH, 5), *[(code, 0) for code in PERMANENT]])
def test_slack_offline_status_health_and_retry_keep_secrets_private(tmp_path, context, monkeypatch, capsys, code, retry_after):
    config, clock, journal = context
    event = enqueue(journal, clock, "operation-01")
    _, token = journal.claim_next()
    journal.finish(event.event_key, token, DeliveryResult("REJECTED", code, retry_after=retry_after))
    journal.mark_tick()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(slack_data(tmp_path)), encoding="utf-8")
    monkeypatch.setattr(cli, "create_provider", forbid)
    # Reopen the real durable journal on the same controlled clock as its writer.
    # Never depend on wall-clock elapsed time catching up to synthetic events.
    monkeypatch.setattr(cli, "DeliveryJournal", lambda loaded: DeliveryJournal(loaded, clock=clock))
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=clock))
    args = ["--config", str(path)]
    assert cli.main([*args, "status"]) == 0
    output = capsys.readouterr().out
    status = json.loads(output)
    assert status["provider"] == "slack"
    assert status["pause_event_key"] == event.event_key
    assert status["pause_code"] == code
    for private in (config.profile_id, config.token_env, config.slack_team_id, config.state_path):
        assert private not in output
    assert cli.main([*args, "health"]) == 1
    assert json.loads(capsys.readouterr().out) == {
        "healthy": False, "worker_healthy": True, "destination_paused": True, "pause_code": code,
    }
    if code == AUTH:
        if retry_after:
            assert cli.main([*args, "retry", event.event_key]) == 2
            assert json.loads(capsys.readouterr().out)["code"] == "NOTIFICATION_RETRY_NOT_DUE"
            assert DeliveryJournal(config, clock=clock).status()["pause_event_key"] == event.event_key
            clock.advance(retry_after)
        assert cli.main([*args, "retry", event.event_key]) == 0
        assert json.loads(capsys.readouterr().out)["result"] == "RETRY_QUEUED"
        assert cli.main([*args, "health"]) == 0
        assert json.loads(capsys.readouterr().out) == {
            "healthy": True, "worker_healthy": True, "destination_paused": False, "pause_code": None,
        }
    else:
        assert cli.main([*args, "retry", event.event_key]) == 2
        assert json.loads(capsys.readouterr().out)["code"] == "NOTIFICATION_RETRY_UNSAFE"
        assert DeliveryJournal(config, clock=clock).status()["pause_code"] == code

def test_slack_logging_preflight_refusal_is_not_retryable_and_is_not_a_destination_pause(context):
    _, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, token = journal.claim_next()
    journal.finish(first.event_key, token, DeliveryResult("REJECTED", "NOTIFICATION_LOGGING_UNSAFE"))
    assert journal.status()["destination_paused"] is False
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_RETRY_UNSAFE$"):
        journal.retry(first.event_key)
    clock.advance(2)
    event, _ = journal.claim_next()
    assert event.event_key == second.event_key
    assert delivery(journal, first.event_key)["attempts"] == 1
