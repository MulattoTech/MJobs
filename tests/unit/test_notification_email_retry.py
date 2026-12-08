"""Definite SMTP rejection retries remain explicit, bounded and provider-specific."""
import smtplib
import socket

import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult, NotificationError
from services.notifications.journal import DeliveryJournal
from services.notifications.providers import create_provider
from tests.unit.test_email_provider import FakeSMTP, config_data, event
from tests.unit.test_discord_provider import config_data as discord_data
from tests.unit.test_slack_provider import config_data as slack_data
from tests.unit.test_notification_configuration import config_data as ntfy_data


SMTP_REJECTED = "NOTIFICATION_SMTP_REJECTED"


class Clock:
    def __init__(self):
        self.value = 1_800_000_000.0

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No real notification network operation is permitted")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


def reserve(tmp_path, provider="email"):
    clock = Clock()
    factory = {"email": config_data, "discord": discord_data, "slack": slack_data, "ntfy": ntfy_data}[provider]
    config = parse_config(factory(tmp_path))
    journal = DeliveryJournal(config, clock=clock)
    value = event()
    assert journal.enqueue_page([value], expected_cursor="", next_cursor="fixture-cursor") == 1
    claimed, token = journal.claim_next()
    assert claimed.event_key == value.event_key
    return config, clock, journal, value, token


@pytest.mark.parametrize("rejection", [
    smtplib.SMTPRecipientsRefused({"owner@example.test": (550, b"synthetic rejection")}),
    smtplib.SMTPSenderRefused(550, b"synthetic rejection", "notify@example.test"),
    smtplib.SMTPDataError(554, b"synthetic rejection"),
])
def test_actual_definite_email_rejection_can_be_explicitly_retried_after_reopen(tmp_path, monkeypatch, rejection):
    config, clock, journal, value, token = reserve(tmp_path)
    for name, setting in {"instances": [], "login_error": None, "send_result": None,
                          "send_error": rejection, "exit_error": None, "during_send": None}.items():
        monkeypatch.setattr(FakeSMTP, name, setting)
    sender = create_provider(config, smtp_factory=FakeSMTP,
                             environ={"SMTP_SYNTHETIC_PASSWORD": "synthetic-password"})
    result = sender.send(value)
    assert (result.status, result.code) == ("REJECTED", SMTP_REJECTED)
    journal.finish(value.event_key, token, result)
    clock.advance(2)
    reopened = DeliveryJournal(config, clock=clock)
    reopened.retry(value.event_key)
    status = DeliveryJournal(config, clock=clock).status()
    assert status["counts"] == {"PENDING": 1}
    assert status["deliveries"][0]["event_key"] == value.event_key
    assert status["deliveries"][0]["attempts"] == 1
    assert len(FakeSMTP.instances) == 1  # Retrying queued the row; it did not send.


def test_email_rejection_retry_still_honors_due_time_and_three_attempt_limit(tmp_path):
    config, clock, journal, value, token = reserve(tmp_path)
    journal.finish(value.event_key, token, DeliveryResult("REJECTED", SMTP_REJECTED, retry_after=5))
    with pytest.raises(NotificationError, match="^NOTIFICATION_RETRY_NOT_DUE$"):
        journal.retry(value.event_key)
    assert journal.status()["counts"] == {"REJECTED": 1}
    clock.advance(5)
    for expected_attempt in (2, 3):
        journal.retry(value.event_key)
        claimed, token = journal.claim_next()
        assert claimed.event_key == value.event_key
        journal.finish(value.event_key, token, DeliveryResult("REJECTED", SMTP_REJECTED))
        assert journal.status()["deliveries"][0]["attempts"] == expected_attempt
        clock.advance(2)
    with pytest.raises(NotificationError, match="^NOTIFICATION_RETRY_EXHAUSTED$"):
        DeliveryJournal(config, clock=clock).retry(value.event_key)
    assert journal.status()["counts"] == {"REJECTED": 1}


@pytest.mark.parametrize("status,code", [
    ("UNKNOWN", SMTP_REJECTED), ("FAILED", SMTP_REJECTED), ("DELIVERED", SMTP_REJECTED),
    ("UNKNOWN", "NOTIFICATION_SMTP_UNCERTAIN"),
    ("REJECTED", "NOTIFICATION_SMTP_UNCERTAIN"),
    ("REJECTED", "NOTIFICATION_AUTH_UNSUPPORTED"),
])
def test_email_retry_does_not_admit_uncertain_or_other_unsafe_results(tmp_path, status, code):
    _config, clock, journal, value, token = reserve(tmp_path)
    journal.finish(value.event_key, token, DeliveryResult(status, code))
    clock.advance(2)
    before = journal.status()
    with pytest.raises(NotificationError, match="^NOTIFICATION_RETRY_UNSAFE$"):
        journal.retry(value.event_key)
    assert journal.status() == before


@pytest.mark.parametrize("provider", ["discord", "slack", "ntfy"])
def test_smtp_rejection_code_does_not_enable_retry_for_other_providers(tmp_path, provider):
    _config, clock, journal, value, token = reserve(tmp_path, provider)
    journal.finish(value.event_key, token, DeliveryResult("REJECTED", SMTP_REJECTED))
    clock.advance(2)
    before = journal.status()
    with pytest.raises(NotificationError, match="^NOTIFICATION_RETRY_UNSAFE$"):
        journal.retry(value.event_key)
    assert journal.status() == before
