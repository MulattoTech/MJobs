"""Bounded SMTP-over-verified-TLS notification contract tests."""
from email import policy
from email.message import EmailMessage
from dataclasses import replace
import errno
import smtplib
import socket
import ssl
import threading
import time

import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import DeliveryResult, NotificationError
from services.notifications.events import event_from_row
from services.notifications.providers.email import (
    EmailProvider, _Cancelled, _Deadline, _DeadlineExpired, _DeadlineSMTP_SSL,
)


def config_data(tmp_path, **changes):
    return {
        "version": 1, "enabled": True, "provider": "email", "profile_id": "fixture",
        "smtp_host": "smtp.example.test", "smtp_sender": "notify@example.test",
        "smtp_recipient": "owner@example.test", "smtp_username": "mjobs-app",
        "smtp_password_env": "SMTP_SYNTHETIC_PASSWORD",
        "state_path": str(tmp_path / "email.db"), **changes,
    }


def event(**changes):
    return event_from_row({
        "id": "private-operation-id", "kind": "APPLICATION_DRY_RUN", "state": "COMPLETED",
        "updated_at": "2026-11-13T01:00:00+00:00", "attempt_count": 1, **changes,
    })


class FakeSMTP:
    instances = []
    login_error = None
    send_result = None
    send_error = None
    exit_error = None
    during_send = None

    def __init__(self, host, port, *, timeout, context, deadline):
        self.host, self.port, self.timeout = host, port, timeout
        self.context, self.deadline = context, deadline
        self.login_args = None
        self.send_args = None
        type(self).instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        if type(self).exit_error:
            raise type(self).exit_error
        return False

    def login(self, username, password):
        self.login_args = (username, password)
        if type(self).login_error:
            raise type(self).login_error
        return 235, b"authenticated"

    def send_message(self, message, *, from_addr, to_addrs):
        self.send_args = (message, from_addr, to_addrs)
        if type(self).during_send:
            type(self).during_send()
        if type(self).send_error:
            raise type(self).send_error
        return type(self).send_result or {}


def make_provider(tmp_path, *, config_changes=None, environ=None, stopped=None):
    FakeSMTP.instances = []
    FakeSMTP.login_error = None
    FakeSMTP.send_result = None
    FakeSMTP.send_error = None
    FakeSMTP.exit_error = None
    FakeSMTP.during_send = None
    config = parse_config(config_data(tmp_path, **(config_changes or {})))
    return EmailProvider(config, smtp_factory=FakeSMTP,
                         environ=(environ if environ is not None else {
                             "SMTP_SYNTHETIC_PASSWORD": "synthetic-password-42",
                         }), cancellation_event=stopped)


def test_sends_one_generic_message_to_exact_recipient_over_verified_implicit_tls(tmp_path):
    result = make_provider(tmp_path).send(event())
    smtp = FakeSMTP.instances[0]
    assert result == DeliveryResult("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")
    assert (smtp.host, smtp.port) == ("smtp.example.test", 465)
    assert 0 < smtp.timeout <= 10
    assert smtp.context.verify_mode == ssl.CERT_REQUIRED
    assert smtp.context.check_hostname is True
    assert smtp.login_args == ("mjobs-app", "synthetic-password-42")
    message, sender, recipients = smtp.send_args
    assert isinstance(message, EmailMessage)
    assert message.policy == policy.SMTP
    assert message["From"] == "notify@example.test"
    assert message["To"] == "owner@example.test"
    assert message["Subject"] == "MJobs activity"
    assert message.get_content() == "Application dry-run completed. Open MJobs for details.\n"
    assert sender == "notify@example.test"
    assert recipients == ["owner@example.test"]
    raw = message.as_bytes()
    assert b"private-operation-id" not in raw
    assert b"PRIVATE" not in raw


def test_capabilities_name_only_the_supported_smtp_surface():
    capabilities = EmailProvider.capabilities()
    assert capabilities.provider == "email"
    assert "smtp_ssl_implicit_tls_port_465" in capabilities.authentication
    assert "smtp_auth_username_password" in capabilities.authentication
    assert "verified_tls_hostname" in capabilities.guarantees
    assert "smtp_server_acceptance_only" in capabilities.guarantees
    assert "inbox_delivery_receipt" in capabilities.unsupported
    assert "multiple_recipients" in capabilities.unsupported
    assert "exactly_once_delivery" in capabilities.unsupported


def test_provider_rejects_invalid_event_or_missing_password_without_connecting(tmp_path):
    provider = make_provider(tmp_path, environ={})
    assert provider.send(replace(event(), message="private user content")).status == "FAILED"
    assert provider.send(event()).code == "NOTIFICATION_CREDENTIAL_UNAVAILABLE"
    assert FakeSMTP.instances == []


def test_auth_and_exact_recipient_rejections_are_sanitized_and_not_unknown(tmp_path):
    provider = make_provider(tmp_path)
    FakeSMTP.login_error = smtplib.SMTPAuthenticationError(535, b"secret diagnostic")
    result = provider.send(event())
    assert result == DeliveryResult("REJECTED", "NOTIFICATION_AUTH_REJECTED")
    assert "secret diagnostic" not in result.code

    provider = make_provider(tmp_path)
    FakeSMTP.login_error = None
    FakeSMTP.send_result = {"owner@example.test": (550, b"private recipient detail")}
    result = provider.send(event())
    assert result == DeliveryResult("REJECTED", "NOTIFICATION_RECIPIENT_REJECTED")
    assert "private recipient detail" not in result.code


@pytest.mark.parametrize("error", [ConnectionRefusedError("private host"), ssl.SSLCertVerificationError("private cert")])
def test_connection_or_tls_rejection_happens_before_delivery(tmp_path, error):
    class FailingFactory:
        def __init__(self, *_args, **_kwargs):
            raise error

    config = parse_config(config_data(tmp_path))
    result = EmailProvider(config, smtp_factory=FailingFactory,
                           environ={"SMTP_SYNTHETIC_PASSWORD": "synthetic-password-42"}).send(event())
    assert result.status == "REJECTED"
    assert result.code in {"NOTIFICATION_NOT_CONNECTED", "NOTIFICATION_TLS_REJECTED"}
    assert "private" not in result.code


@pytest.mark.parametrize("error", [TimeoutError("read timeout"), smtplib.SMTPServerDisconnected("closed")])
def test_uncertain_failure_during_message_submission_is_not_retryable(tmp_path, error):
    provider = make_provider(tmp_path)
    FakeSMTP.send_error = error
    result = provider.send(event())
    assert result.status == "UNKNOWN"
    assert result.code in {"NOTIFICATION_DELIVERY_TIMEOUT", "NOTIFICATION_SMTP_UNCERTAIN"}


def test_cleanup_failure_preserves_validated_acceptance_acknowledgement(tmp_path):
    provider = make_provider(tmp_path)
    FakeSMTP.exit_error = smtplib.SMTPServerDisconnected("close failed")
    result = provider.send(event())
    assert result == DeliveryResult("DELIVERED", "NOTIFICATION_SMTP_ACCEPTED")


def test_cancellation_before_connection_and_during_submit_have_distinct_outcomes(tmp_path):
    stopped = threading.Event()
    stopped.set()
    result = make_provider(tmp_path, stopped=stopped).send(event())
    assert result == DeliveryResult("REJECTED", "NOTIFICATION_CANCELLED")
    assert FakeSMTP.instances == []

    stopped.clear()
    provider = make_provider(tmp_path, stopped=stopped)
    FakeSMTP.during_send = stopped.set
    result = provider.send(event())
    assert result == DeliveryResult("UNKNOWN", "NOTIFICATION_CANCELLED_UNCERTAIN")


def test_refused_or_unsupported_auth_is_sanitized(tmp_path):
    provider = make_provider(tmp_path)
    FakeSMTP.login_error = smtplib.SMTPNotSupportedError("private AUTH detail")
    result = provider.send(event())
    assert result == DeliveryResult("REJECTED", "NOTIFICATION_AUTH_UNSUPPORTED")


def test_non_email_configuration_cannot_construct_email_provider(tmp_path):
    config = parse_config({
        "version": 1, "enabled": True, "provider": "ntfy", "profile_id": "fixture",
        "server_url": "https://notifications.example.test", "topic": "topic",
        "state_path": str(tmp_path / "ntfy.db"),
    })
    with pytest.raises(NotificationError, match="NOTIFICATION_PROVIDER_DISABLED"):
        EmailProvider(config)


def test_drip_fed_multiline_smtp_reply_cannot_extend_total_deadline():
    class DripSocket:
        def __init__(self):
            self.data = bytearray(b"250-" + b"x" * 24 + b"\r\n250 ok\r\n")
            self.timeout = None
            self.closed = False

        def settimeout(self, timeout):
            self.timeout = timeout

        def recv(self, size):
            time.sleep(.003)
            return bytes([self.data.pop(0)]) if self.data else b""

        def makefile(self, _mode):
            return self

        def readline(self, limit):
            line = bytearray()
            while len(line) < limit:
                byte = self.recv(1)
                if not byte:
                    break
                line.extend(byte)
                if byte == b"\n":
                    break
            return bytes(line)

        def close(self):
            self.closed = True

    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = _Deadline(.025)
    smtp.sock = DripSocket()
    smtp.file = None
    smtp.debuglevel = 0
    with pytest.raises(_DeadlineExpired):
        smtp.getreply()
    assert smtp.sock is None


def test_multiline_smtp_reply_keeps_standard_response_shape():
    class ReplySocket:
        def __init__(self):
            self.data = bytearray(b"250-first line\r\n250 second line\r\n")
            self.closed = False

        def settimeout(self, _timeout):
            pass

        def recv(self, _size):
            return bytes([self.data.pop(0)]) if self.data else b""

        def close(self):
            self.closed = True

    sock = ReplySocket()
    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = _Deadline(1)
    smtp.sock = sock
    smtp.file = None
    smtp.debuglevel = 0
    assert smtp.getreply() == (250, b"first line\nsecond line")
    assert not sock.closed


def test_cancellation_during_multiline_reply_closes_socket():
    stopped = threading.Event()

    class CancelDuringReplySocket:
        def __init__(self):
            self.data = bytearray(b"250-" + b"x" * 32 + b"\r\n250 ok\r\n")
            self.closed = False
            self.read_count = 0

        def settimeout(self, _timeout):
            pass

        def recv(self, _size):
            self.read_count += 1
            if self.read_count == 12:
                stopped.set()
            return bytes([self.data.pop(0)]) if self.data else b""

        def close(self):
            self.closed = True

    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = _Deadline(1, stopped)
    smtp.sock = CancelDuringReplySocket()
    smtp.file = None
    smtp.debuglevel = 0
    with pytest.raises(_Cancelled):
        smtp.getreply()
    assert smtp.sock is None


@pytest.mark.parametrize("want_error,want_read,want_write", [
    (ssl.SSLWantReadError, True, False),
    (ssl.SSLWantWriteError, False, True),
])
def test_tls_handshake_waits_remain_inside_total_deadline(
        monkeypatch, want_error, want_read, want_write):
    class HandshakeSocket:
        def __init__(self):
            self.closed = False

        def setblocking(self, _value):
            pass

        def settimeout(self, _value):
            pass

        def do_handshake(self):
            raise want_error(2, "synthetic handshake wait")

        def close(self):
            self.closed = True

    class Context:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        def wrap_socket(self, *_args, **_kwargs):
            return self.wrapped

    wrapped = HandshakeSocket()
    raw = HandshakeSocket()
    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = _Deadline(.025)
    smtp.context = Context(wrapped)
    smtp._host = "smtp.example.test"
    waits = []

    def slow_select(readers, writers, _errors, timeout):
        waits.append((bool(readers), bool(writers)))
        time.sleep(timeout)
        return [], [], []

    monkeypatch.setattr(smtp, "_connect_tcp_socket", lambda *_args: raw)
    monkeypatch.setattr("services.notifications.providers.email.select.select", slow_select)
    with pytest.raises(_DeadlineExpired):
        smtp._get_socket("smtp.example.test", 465, 10)
    assert wrapped.closed
    assert waits and waits[0] == (want_read, want_write)


def test_cancellation_interrupts_tls_handshake_poll_and_closes_socket(monkeypatch):
    stopped = threading.Event()

    class HandshakeSocket:
        def __init__(self):
            self.closed = False

        def setblocking(self, _value):
            pass

        def settimeout(self, _value):
            pass

        def do_handshake(self):
            raise ssl.SSLWantReadError(2, "synthetic handshake wait")

        def close(self):
            self.closed = True

    class Context:
        def __init__(self, wrapped):
            self.wrapped = wrapped

        def wrap_socket(self, *_args, **_kwargs):
            return self.wrapped

    wrapped = HandshakeSocket()
    raw = HandshakeSocket()
    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = _Deadline(1, stopped)
    smtp.context = Context(wrapped)
    smtp._host = "smtp.example.test"

    def cancel_select(*_args):
        stopped.set()
        return [], [], []

    monkeypatch.setattr(smtp, "_connect_tcp_socket", lambda *_args: raw)
    monkeypatch.setattr("services.notifications.providers.email.select.select", cancel_select)
    with pytest.raises(_Cancelled):
        smtp._get_socket("smtp.example.test", 465, 10)
    assert wrapped.closed


def test_multiple_address_connect_fallback_uses_only_remaining_deadline(monkeypatch):
    class FakeDeadline:
        def __init__(self):
            self.now = 0.0
            self.ends = 1.0
            self.cancellation_event = None

        def remaining_seconds(self):
            remaining = self.ends - self.now
            if remaining <= 0:
                raise _DeadlineExpired()
            return remaining

    class FakeSocket:
        def __init__(self, refusal=False):
            self.refusal = refusal
            self.closed = False
            self.timeout_history = []

        def settimeout(self, timeout):
            self.timeout_history.append(timeout)

        def setblocking(self, _blocking):
            pass

        def setsockopt(self, *_args):
            pass

        def do_handshake(self):
            pass

        def connect(self, _address):
            if self.refusal:
                deadline.now += .75
                raise OSError(errno.ECONNREFUSED, "synthetic refusal")

        def connect_ex(self, _address):
            return errno.EINPROGRESS

        def getsockopt(self, _level, _option):
            return errno.ECONNREFUSED if self.refusal else 0

        def close(self):
            self.closed = True

    class TLSContext:
        def wrap_socket(self, raw_socket, **_kwargs):
            return raw_socket

    deadline = FakeDeadline()
    first, second = FakeSocket(refusal=True), FakeSocket()
    sockets = iter((first, second))
    waits = []

    monkeypatch.setattr("services.discovery.sources.http_transport._resolve", lambda *_args: [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 465)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.2", 465)),
    ])
    monkeypatch.setattr(socket, "socket", lambda *_args: next(sockets))

    def select_ready(_readers, writers, _errors, timeout):
        sock = writers[0]
        waits.append((sock, timeout))
        if sock is first:
            deadline.now += .75
        return [], [sock], []

    monkeypatch.setattr("services.notifications.providers.email.select.select", select_ready)
    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = deadline
    smtp.context = TLSContext()
    smtp._host = "smtp.example.test"
    smtp.source_address = None
    smtp.debuglevel = 0

    connected = smtp._get_socket("smtp.example.test", 465, 1.0)

    assert connected is second
    assert first.closed
    assert not second.closed
    assert second.timeout_history[0] == pytest.approx(.25)
    assert any(sock is second and 0 < timeout <= .25 for sock, timeout in waits)


@pytest.mark.parametrize("stop_reason", ["deadline", "cancel"])
def test_address_iteration_stops_and_closes_socket_on_deadline_or_cancel(
        monkeypatch, stop_reason):
    stopped = threading.Event()

    class FakeDeadline:
        def __init__(self):
            self.now = 0.0
            self.ends = 1.0
            self.cancellation_event = stopped if stop_reason == "cancel" else None

        def remaining_seconds(self):
            if self.cancellation_event is not None and self.cancellation_event.is_set():
                raise _Cancelled()
            remaining = self.ends - self.now
            if remaining <= 0:
                raise _DeadlineExpired()
            return remaining

    class FakeSocket:
        def __init__(self):
            self.closed = False

        def settimeout(self, _timeout):
            pass

        def setblocking(self, _blocking):
            pass

        def setsockopt(self, *_args):
            pass

        def connect(self, _address):
            if stop_reason == "cancel":
                stopped.set()
            else:
                deadline.now = deadline.ends
            raise OSError(errno.ECONNREFUSED, "synthetic refusal")

        def connect_ex(self, _address):
            return errno.EINPROGRESS

        def getsockopt(self, _level, _option):
            return errno.ECONNREFUSED

        def close(self):
            self.closed = True

    class TLSContext:
        def wrap_socket(self, raw_socket, **_kwargs):
            return raw_socket

    deadline = FakeDeadline()
    created = []

    def make_socket(*_args):
        sock = FakeSocket()
        created.append(sock)
        return sock

    monkeypatch.setattr("services.discovery.sources.http_transport._resolve", lambda *_args: [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 465)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.2", 465)),
    ])
    monkeypatch.setattr(socket, "socket", make_socket)

    def stop_wait(*_args):
        if stop_reason == "cancel":
            stopped.set()
        else:
            deadline.now = deadline.ends
        return [], [], []

    monkeypatch.setattr("services.notifications.providers.email.select.select", stop_wait)
    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = deadline
    smtp.context = TLSContext()
    smtp._host = "smtp.example.test"
    smtp.source_address = None
    smtp.debuglevel = 0

    expected = _Cancelled if stop_reason == "cancel" else _DeadlineExpired
    with pytest.raises(expected):
        smtp._get_socket("smtp.example.test", 465, 1.0)

    assert len(created) == 2
    assert all(sock.closed for sock in created)


def test_bounded_tcp_connect_succeeds_and_closes_on_loopback_only():
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(2)
    accepted = []
    accept_thread = threading.Thread(
        target=lambda: accepted.append(listener.accept()[0]), daemon=True,
    )
    accept_thread.start()

    smtp = object.__new__(_DeadlineSMTP_SSL)
    smtp._deadline = _Deadline(1)
    smtp.source_address = None
    try:
        connected = smtp._connect_tcp_socket("127.0.0.1", listener.getsockname()[1])
        connected.close()
        accept_thread.join(timeout=2)
        assert not accept_thread.is_alive()
        assert len(accepted) == 1
        assert connected.fileno() == -1
    finally:
        listener.close()
        for peer in accepted:
            peer.close()
