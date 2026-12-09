"""A validated SMTP acceptance survives cleanup; unconfirmed sends never do."""
import smtplib
import threading
from types import SimpleNamespace

import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult, NotificationError
from services.notifications.journal import DeliveryJournal
from services.notifications.providers.email import EmailProvider, _Cancelled, _DeadlineExpired
from services.notifications.providers import email as email_module
from tests.unit.test_email_provider import config_data, event


class SMTPFixture:
    def __init__(self, *, acknowledgement=None, exit_error=None, send_error=None,
                 login_error=None, suppress=False, during_send=None):
        self.acknowledgement = acknowledgement
        self.exit_error = exit_error
        self.send_error = send_error
        self.login_error = login_error
        self.suppress = suppress
        self.during_send = during_send
        self.entered = False
        self.closed = False
        self.send_calls = 0

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *_args):
        self.closed = True
        if self.exit_error is not None:
            raise self.exit_error
        return self.suppress

    def login(self, _username, _password):
        if self.login_error is not None:
            raise self.login_error
        return 235, b"synthetic authentication accepted"

    def send_message(self, _message, **_kwargs):
        self.send_calls += 1
        if self.during_send is not None:
            self.during_send()
        if self.send_error is not None:
            raise self.send_error
        return self.acknowledgement


def provider(tmp_path, smtp, *, stopped=None):
    config = parse_config(config_data(tmp_path))
    return EmailProvider(config, smtp_factory=lambda *_a, **_kw: smtp,
                         environ={"SMTP_SYNTHETIC_PASSWORD": "synthetic-password"},
                         cancellation_event=stopped)


def assert_no_journal_replay(tmp_path, result):
    config = parse_config(config_data(tmp_path))
    journal = DeliveryJournal(config, clock=lambda: 1_800_000_000.0)
    value = event()
    _, cursor = journal.scan_position()
    journal.enqueue_page([value], expected_cursor=cursor, next_cursor="synthetic")
    claimed, token = journal.claim_next()
    journal.finish(claimed.event_key, token, result)
    reopened = DeliveryJournal(config, clock=lambda: 1_800_000_100.0)
    assert reopened.status()["counts"] == {result.status: 1}
    with pytest.raises(NotificationError, match="NOTIFICATION_RETRY_UNSAFE"):
        reopened.retry(value.event_key)
    assert reopened.claim_next() is None


@pytest.mark.parametrize("error", [
    None, smtplib.SMTPServerDisconnected("synthetic cleanup"), TimeoutError("synthetic cleanup"),
    _Cancelled(), _DeadlineExpired(), smtplib.SMTPDataError(554, b"synthetic cleanup"),
    smtplib.SMTPAuthenticationError(535, b"synthetic cleanup"), RuntimeError("synthetic cleanup"),
], ids=["clean", "disconnect", "timeout", "cancel", "deadline", "data-error", "auth-error", "generic-error"])
def test_validated_acceptance_survives_cleanup_and_cannot_be_replayed(tmp_path, error):
    smtp = SMTPFixture(acknowledgement={}, exit_error=error)
    result = provider(tmp_path, smtp).send(event())
    assert result == DeliveryResult("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
    assert smtp.closed and smtp.send_calls == 1
    assert_no_journal_replay(tmp_path, result)
    assert smtp.send_calls == 1


def test_cancel_before_connect_still_constructs_no_smtp_session(tmp_path):
    stopped = threading.Event()
    stopped.set()
    smtp = SMTPFixture(acknowledgement={})
    result = provider(tmp_path, smtp, stopped=stopped).send(event())
    assert result == DeliveryResult("REJECTED", "NOTIFICATION_CANCELLED")
    assert not smtp.entered and smtp.send_calls == 0


def test_cancel_during_submit_stays_unknown_before_acceptance_validation(tmp_path):
    stopped = threading.Event()
    smtp = SMTPFixture(acknowledgement={}, during_send=stopped.set)
    result = provider(tmp_path, smtp, stopped=stopped).send(event())
    assert result == DeliveryResult("UNKNOWN", "NOTIFICATION_CANCELLED_UNCERTAIN")
    assert smtp.closed and smtp.send_calls == 1
    assert_no_journal_replay(tmp_path, result)


def test_deadline_immediately_after_send_stays_unknown_before_acceptance_validation(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(email_module, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def deadline_reached():
        clock[0] = 110.0

    smtp = SMTPFixture(acknowledgement={}, during_send=deadline_reached)
    result = provider(tmp_path, smtp).send(event())
    assert result == DeliveryResult("UNKNOWN", "NOTIFICATION_DELIVERY_TIMEOUT")
    assert smtp.closed and smtp.send_calls == 1
    assert_no_journal_replay(tmp_path, result)


@pytest.mark.parametrize("acknowledgement", [None, False, "unconfirmed"])
@pytest.mark.parametrize("cleanup_error", [
    None, smtplib.SMTPServerDisconnected(), smtplib.SMTPDataError(554, b"synthetic cleanup"),
    smtplib.SMTPAuthenticationError(535, b"synthetic cleanup"),
], ids=["clean", "disconnect", "data-error", "auth-error"])
def test_unconfirmed_result_cannot_become_delivered_through_cleanup(
        tmp_path, acknowledgement, cleanup_error):
    smtp = SMTPFixture(acknowledgement=acknowledgement, exit_error=cleanup_error)
    result = provider(tmp_path, smtp).send(event())
    assert result.status == "UNKNOWN"
    assert smtp.closed and smtp.send_calls == 1
    assert_no_journal_replay(tmp_path, result)


@pytest.mark.parametrize("error", [TimeoutError(), smtplib.SMTPServerDisconnected(), _Cancelled(),
                                  _DeadlineExpired()],
                         ids=["timeout", "disconnect", "cancel", "deadline"])
@pytest.mark.parametrize("suppresses", [False, True])
def test_context_suppression_cannot_create_acceptance_for_a_failed_send(tmp_path, error, suppresses):
    smtp = SMTPFixture(send_error=error, suppress=suppresses)
    result = provider(tmp_path, smtp).send(event())
    assert result.status == "UNKNOWN"
    assert smtp.closed and smtp.send_calls == 1
    assert_no_journal_replay(tmp_path, result)


@pytest.mark.parametrize("suppresses", [False, True])
def test_context_suppression_cannot_create_acceptance_before_submission(tmp_path, suppresses):
    smtp = SMTPFixture(login_error=smtplib.SMTPAuthenticationError(535, b"synthetic refusal"),
                       suppress=suppresses)
    result = provider(tmp_path, smtp).send(event())
    assert result == DeliveryResult("REJECTED", "NOTIFICATION_AUTH_REJECTED")
    assert smtp.closed and smtp.send_calls == 0


@pytest.mark.parametrize("cleanup_error", [
    smtplib.SMTPDataError(554, b"synthetic cleanup"),
    smtplib.SMTPAuthenticationError(535, b"synthetic cleanup"),
])
def test_cleanup_exception_cannot_replace_uncertain_send_with_retryable_rejection(tmp_path, cleanup_error):
    smtp = SMTPFixture(send_error=TimeoutError("synthetic uncertain send"), exit_error=cleanup_error)
    result = provider(tmp_path, smtp).send(event())
    assert result.status == "UNKNOWN"
    assert smtp.closed and smtp.send_calls == 1
    assert_no_journal_replay(tmp_path, result)
