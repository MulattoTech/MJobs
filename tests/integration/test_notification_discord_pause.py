"""Real journal/Store behavior for Discord destination stops; no adapter or network."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import socket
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
from tests.unit.test_discord_provider import config_data as discord_data


AUTH = "NOTIFICATION_AUTH_REJECTED"
UNAVAILABLE = "NOTIFICATION_DESTINATION_UNAVAILABLE"
UNSUPPORTED_RATE = "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
PERMANENT = ("NOTIFICATION_DESTINATION_REJECTED", UNAVAILABLE, UNSUPPORTED_RATE)


class Provider:
    def __init__(self, *results):
        self.results = list(results)
        self.sent = []

    def send(self, event):
        self.sent.append(event.event_key)
        if not self.results:
            return DeliveryResult("FAILED", "UNEXPECTED_EXTRA_SEND")
        return self.results.pop(0)


def forbid(*args, **kwargs):
    raise AssertionError("Unexpected provider construction or network")


@pytest.fixture
def context(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "socket", forbid)
    monkeypatch.setattr(socket, "getaddrinfo", forbid)
    clock = Clock()
    config = parse_config(discord_data(tmp_path))
    journal = DeliveryJournal(config, clock=clock)
    return config, clock, journal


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
def test_pause_survives_restart_token_rotation_and_new_store_events(tmp_path, context, code):
    config, clock, journal = context
    store = make_store(tmp_path)
    provider = Provider(DeliveryResult("REJECTED", code))
    try:
        add_operation(store, clock, "operation-01")
        assert run_once(store, config, journal, provider)["attempted"] == 1
        key, = provider.sent
        assert journal.status()["pause_event_key"] == key
        clock.advance()
        add_operation(store, clock, "operation-02")
        rotated = replace(config, token_env="ROTATED_DISCORD_TOKEN")
        assert rotated.binding == config.binding
        reopened = DeliveryJournal(rotated, clock=clock)
        assert run_once(store, rotated, reopened, provider)["attempted"] == 0
        clock.advance(100_000_000)
        assert run_once(store, rotated, DeliveryJournal(rotated, clock=clock), provider)["attempted"] == 0
        status = reopened.status()
        assert provider.sent == [key]
        assert status["counts"] == {"REJECTED": 1, "PENDING": 1}
        assert status["destination_paused"] is True
        assert status["pause_code"] == code
        assert status["cooldown_seconds"] == 0
        assert delivery(reopened, key)["attempts"] == 1
        if code in PERMANENT:
            with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
                reopened.retry(key)
            assert DeliveryJournal(rotated, clock=clock).status()["pause_code"] == code
    finally:
        store.engine.dispose()


def test_auth_pause_clears_only_for_its_due_explicit_retry_and_honors_attempt_limit(context):
    config, clock, journal = context
    other = enqueue(journal, clock, "operation-01")
    blocked = enqueue(journal, clock, "operation-02")
    event, token = journal.claim_next()
    assert event.event_key == other.event_key
    clock.advance(2)
    target, target_token = journal.claim_next()
    assert target.event_key == blocked.event_key
    journal.finish(event.event_key, token, DeliveryResult("REJECTED", "NOTIFICATION_CREDENTIAL_UNAVAILABLE"))
    journal.finish(target.event_key, target_token, DeliveryResult("REJECTED", AUTH, retry_after=30))
    reopened = DeliveryJournal(config, clock=clock)
    with pytest.raises(NotificationError, match="NOTIFICATION_DESTINATION_PAUSED"):
        reopened.retry(other.event_key)
    with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_NOT_DUE"):
        reopened.retry(blocked.event_key)
    assert reopened.status()["pause_event_key"] == blocked.event_key
    assert reopened.claim_next() is None
    clock.advance(31)
    reopened.retry(blocked.event_key)
    assert DeliveryJournal(config, clock=clock).status()["destination_paused"] is False
    assert delivery(reopened, blocked.event_key)["status"] == "PENDING"
    for expected_attempt in (2, 3):
        event, token = reopened.claim_next()
        assert event.event_key == blocked.event_key
        reopened.finish(event.event_key, token, DeliveryResult("REJECTED", AUTH))
        assert delivery(reopened, blocked.event_key)["attempts"] == expected_attempt
        assert reopened.status()["pause_code"] == AUTH
        clock.advance(2)
        if expected_attempt < 3:
            reopened.retry(blocked.event_key)
    with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_EXHAUSTED"):
        reopened.retry(blocked.event_key)
    assert DeliveryJournal(config, clock=clock).status()["destination_paused"] is True
    assert reopened.claim_next() is None


@pytest.mark.parametrize("stop_code", PERMANENT)
@pytest.mark.parametrize("later_status,later_code", [
    ("DELIVERED", "NOTIFICATION_SERVER_ACKNOWLEDGED"),
    ("REJECTED", AUTH),
    ("UNKNOWN", "NOTIFICATION_DELIVERY_TIMEOUT"),
])
def test_permanent_stop_survives_completion_of_an_already_reserved_attempt(context, later_status, later_code, stop_code):
    config, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    claimed, first_token = journal.claim_next()
    assert claimed.event_key == first.event_key
    clock.advance(2)
    claimed, second_token = journal.claim_next()
    assert claimed.event_key == second.event_key
    journal.finish(first.event_key, first_token, DeliveryResult("REJECTED", stop_code))
    journal.finish(second.event_key, second_token, DeliveryResult(later_status, later_code))
    reopened = DeliveryJournal(config, clock=clock)
    assert reopened.status()["pause_code"] == stop_code
    assert reopened.status()["pause_event_key"] == first.event_key
    enqueue(reopened, clock, "operation-03")
    clock.advance(2)
    assert reopened.claim_next() is None
    if later_code == AUTH:
        with pytest.raises(NotificationError, match="NOTIFICATION_DESTINATION_PAUSED"):
            reopened.retry(second.event_key)
    assert reopened.status()["destination_paused"] is True


@pytest.mark.parametrize("stop_code", PERMANENT)
def test_permanent_rejection_overrides_auth_pause_and_cannot_be_cleared_by_auth_retry(context, stop_code):
    config, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, first_token = journal.claim_next()
    clock.advance(2)
    _, second_token = journal.claim_next()
    journal.finish(first.event_key, first_token, DeliveryResult("REJECTED", AUTH))
    journal.finish(second.event_key, second_token, DeliveryResult("REJECTED", stop_code))
    assert journal.status()["pause_code"] == stop_code
    assert journal.status()["pause_event_key"] == second.event_key
    with pytest.raises(NotificationError, match="NOTIFICATION_DESTINATION_PAUSED"):
        journal.retry(first.event_key)
    with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
        journal.retry(second.event_key)
    changed = replace(config, webhook_id="123456789012345679")
    with pytest.raises(NotificationError, match="NOTIFICATION_STATE_BINDING_MISMATCH"):
        DeliveryJournal(changed, clock=clock)
    assert DeliveryJournal(config, clock=clock).status()["pause_code"] == stop_code


@pytest.mark.parametrize("first_stop,second_stop", [
    (UNAVAILABLE, UNSUPPORTED_RATE), (UNSUPPORTED_RATE, UNAVAILABLE),
])
def test_later_permanent_result_retains_the_first_stop_owner(context, first_stop, second_stop):
    config, clock, journal = context
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, first_token = journal.claim_next()
    clock.advance(2)
    _, second_token = journal.claim_next()
    journal.finish(first.event_key, first_token, DeliveryResult("REJECTED", first_stop))
    journal.finish(second.event_key, second_token, DeliveryResult("REJECTED", second_stop))
    reopened = DeliveryJournal(config, clock=clock)
    assert reopened.status()["pause_code"] == first_stop
    assert reopened.status()["pause_event_key"] == first.event_key
    assert reopened.claim_next() is None
    with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
        reopened.retry(second.event_key)


def test_wrong_reservation_cannot_set_pause_or_finalize_the_event(context):
    config, clock, journal = context
    event = enqueue(journal, clock, "operation-01")
    _, token = journal.claim_next()
    with pytest.raises(NotificationError, match="NOTIFICATION_DELIVERY_OWNERSHIP_LOST"):
        journal.finish(event.event_key, "not-the-reservation", DeliveryResult("REJECTED", AUTH))
    status = DeliveryJournal(config, clock=clock).status()
    assert status["destination_paused"] is False
    assert status["counts"] == {"SENDING": 1}
    journal.finish(event.event_key, token, DeliveryResult("REJECTED", AUTH))
    status = DeliveryJournal(config, clock=clock).status()
    assert status["destination_paused"] is True
    assert status["counts"] == {"REJECTED": 1}


def test_independent_observer_never_sees_rejection_without_its_committed_pause(context):
    config, clock, journal = context
    event = enqueue(journal, clock, "operation-01")
    _, token = journal.claim_next()
    observer = DeliveryJournal(config, clock=clock)
    barrier = threading.Barrier(2)

    def complete():
        barrier.wait(timeout=3)
        journal.finish(event.event_key, token, DeliveryResult("REJECTED", AUTH))

    observations = [observer.status()]
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(complete)
        barrier.wait(timeout=3)
        observations.extend(observer.status() for _ in range(12))
        pending.result(timeout=3)
    observations.append(observer.status())
    for status in observations:
        row, = status["deliveries"]
        assert status["destination_paused"] == (row["status"] == "REJECTED")
        assert status["pause_code"] == (AUTH if row["status"] == "REJECTED" else None)
    assert observations[-1]["destination_paused"] is True


@pytest.mark.parametrize("code", ["NOTIFICATION_RATE_LIMITED", "NOTIFICATION_NOT_CONNECTED"])
def test_retryable_non_auth_results_keep_existing_cooldown_and_never_pause(context, code):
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


@pytest.mark.parametrize("provider", ["ntfy", "email"])
@pytest.mark.parametrize("code", [AUTH, *PERMANENT])
def test_existing_providers_keep_their_output_and_new_event_behavior(tmp_path, provider, code):
    clock = Clock()
    common = {"version": 1, "enabled": True, "provider": provider, "profile_id": "fixture",
              "state_path": str(tmp_path / (provider + ".sqlite3"))}
    fields = ({"server_url": "https://ntfy.example.test", "topic": "topic"} if provider == "ntfy"
              else {"smtp_host": "smtp.example.test", "smtp_sender": "mjobs@example.test",
                    "smtp_recipient": "recipient@example.test", "smtp_username": "fixture",
                    "smtp_password_env": "SYNTHETIC_SMTP_PASSWORD"})
    journal = DeliveryJournal(parse_config({**common, **fields}), clock=clock)
    first = enqueue(journal, clock, "operation-01")
    second = enqueue(journal, clock, "operation-02")
    _, token = journal.claim_next()
    journal.finish(first.event_key, token, DeliveryResult("REJECTED", code))
    assert set(journal.status()) == {"enabled", "provider", "counts", "last_tick",
                                     "cooldown_seconds", "deliveries"}
    clock.advance(2)
    claimed, _ = journal.claim_next()
    assert claimed.event_key == second.event_key


@pytest.mark.parametrize("code,retry_after", [(AUTH, 0), (AUTH, 5), *[(code, 0) for code in PERMANENT]])
def test_offline_cli_reports_paused_destination_with_healthy_worker(tmp_path, context, monkeypatch, capsys, code, retry_after):
    config, clock, journal = context
    event = enqueue(journal, clock, "operation-01")
    _, token = journal.claim_next()
    journal.finish(event.event_key, token, DeliveryResult("REJECTED", code, retry_after=retry_after))
    journal.mark_tick()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(discord_data(tmp_path)), encoding="utf-8")
    monkeypatch.setattr(cli, "create_provider", forbid)
    # Reopen the real durable journal on the same controlled clock as its writer.
    # Never depend on wall-clock elapsed time catching up to synthetic events.
    monkeypatch.setattr(cli, "DeliveryJournal", lambda loaded: DeliveryJournal(loaded, clock=clock))
    monkeypatch.setattr(cli, "time", SimpleNamespace(time=clock))
    args = ["--config", str(path)]
    assert cli.main([*args, "status"]) == 0
    output = capsys.readouterr().out
    status = json.loads(output)
    assert status["destination_paused"] is True and status["pause_code"] == code
    assert status["pause_event_key"] == event.event_key
    for private in (config.webhook_id, config.profile_id,
                    config.token_env, config.state_path):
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
        assert DeliveryJournal(config, clock=clock).status()["destination_paused"] is True
