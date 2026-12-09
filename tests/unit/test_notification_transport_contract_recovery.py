"""Synthetic regressions for bounded SMTP resolution and address selection."""
from __future__ import annotations

import errno
import io
import socket
import ssl
import subprocess
import threading

import pytest

from services.discovery.sources import http_transport
from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError
from services.notifications.providers.email import (
    _Cancelled, _Deadline, _DeadlineExpired, _DeadlineSMTP_SSL,
)


def _smtp(deadline=None):
    client = object.__new__(_DeadlineSMTP_SSL)
    client._deadline = deadline if deadline is not None else _Deadline(10)
    client.source_address = None
    return client


def _config(tmp_path, host):
    return {
        "version": 1, "enabled": True, "provider": "email",
        "profile_id": "synthetic", "smtp_host": host,
        "smtp_sender": "sender@example.test", "smtp_recipient": "recipient@example.test",
        "smtp_username": "synthetic", "smtp_password_env": "SYNTHETIC_SMTP_PASSWORD",
        "state_path": str(tmp_path / "state.sqlite"),
    }


@pytest.mark.parametrize("host", [
    "fe80::1%1", "::1%1", "2001:db8::1%scope", "fe80::1%eth0",
])
def test_scoped_smtp_addresses_are_rejected_before_transport(tmp_path, host):
    with pytest.raises(NotificationError, match="NOTIFICATION_CONFIG_INVALID"):
        parse_config(_config(tmp_path, host))


@pytest.mark.parametrize(("host", "expected"), [
    ("SMTP.Example.Test", "smtp.example.test"),
    ("192.0.2.1", "192.0.2.1"),
    ("2001:0db8::1", "2001:db8::1"),
    ("::1", "::1"),
])
def test_dns_ipv4_and_unscoped_ipv6_smtp_hosts_remain_accepted(tmp_path, host, expected):
    assert parse_config(_config(tmp_path, host)).smtp_host == expected


def test_smtp_constructor_uses_fixed_identity_without_local_reverse_lookup(monkeypatch):
    def forbidden_lookup(*_args, **_kwargs):
        raise AssertionError("local identity must not cause DNS")

    monkeypatch.setattr(socket, "getfqdn", forbidden_lookup)
    monkeypatch.setattr(_DeadlineSMTP_SSL, "connect", lambda *_args: (220, b"synthetic"))
    client = _DeadlineSMTP_SSL(
        "smtp.example.test", 465, timeout=1, context=ssl.create_default_context(),
        deadline=_Deadline(1),
    )
    assert client.local_hostname == "mjobs.invalid"


@pytest.mark.parametrize("stop_reason", ["deadline", "cancel"])
@pytest.mark.parametrize("requires_kill", [False, True])
def test_smtp_dns_is_owned_bounded_and_reaped(monkeypatch, stop_reason, requires_kill):
    stopped = threading.Event()
    deadline = _Deadline(10, stopped)

    class Resolver:
        def __init__(self):
            self.stdout = io.BytesIO()
            self.returncode = None
            self.terminated = 0
            self.killed = 0
            self.waits = []

        def poll(self):
            if stop_reason == "cancel":
                stopped.set()
            else:
                deadline.ends = 0
            return self.returncode

        def terminate(self):
            self.terminated += 1

        def kill(self):
            self.killed += 1
            self.returncode = -9

        def wait(self, timeout):
            self.waits.append(timeout)
            if requires_kill and self.killed == 0:
                raise subprocess.TimeoutExpired("synthetic resolver", timeout)
            self.returncode = -9 if self.killed else -15
            return self.returncode

    process = Resolver()
    launches = []

    def launch(args, **kwargs):
        launches.append((args, kwargs))
        return process

    def forbidden_unbounded_io(*_args, **_kwargs):
        raise AssertionError("SMTP must use the owned resolver before creating a socket")

    monkeypatch.setattr(http_transport.subprocess, "Popen", launch)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden_unbounded_io)
    monkeypatch.setattr(socket, "socket", forbidden_unbounded_io)
    error = _Cancelled if stop_reason == "cancel" else _DeadlineExpired
    with pytest.raises(error):
        _smtp(deadline)._connect_tcp_socket("smtp.example.test", 465)

    assert len(launches) == 1
    args, options = launches[0]
    assert args[1:3] == ["-I", "-c"]
    assert args[-2:] == ["smtp.example.test", "465"]
    assert set(options["env"]) <= {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP"}
    assert process.terminated == 1
    assert process.killed == int(requires_kill)
    assert process.waits == ([.2, 1] if requires_kill else [.2])
    assert process.stdout.closed


class _Socket:
    def __init__(self, status=0, *, on_connect=None, close_error=False):
        self.status = status
        self.on_connect = on_connect
        self.close_error = close_error
        self.closed = False
        self.targets = []

    def setblocking(self, _value):
        pass

    def settimeout(self, _value):
        pass

    def setsockopt(self, *_args):
        pass

    def connect_ex(self, target):
        self.targets.append(target)
        if self.on_connect is not None:
            self.on_connect()
        return self.status

    def getsockopt(self, *_args):
        return 0

    def close(self):
        self.closed = True
        if self.close_error:
            raise OSError("synthetic disposal error")


@pytest.mark.parametrize(("host", "expected"), [
    ("192.0.2.1", ("192.0.2.1", 465)),
    ("2001:db8::1", ("2001:db8::1", 465, 0, 0)),
])
def test_numeric_smtp_addresses_do_not_start_a_resolver(monkeypatch, host, expected):
    connection = _Socket()

    def forbidden_resolution(*_args, **_kwargs):
        raise AssertionError("numeric SMTP address must not perform DNS")

    monkeypatch.setattr(http_transport.subprocess, "Popen", forbidden_resolution)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden_resolution)
    monkeypatch.setattr(socket, "socket", lambda *_args: connection)
    assert _smtp()._connect_tcp_socket(host, 465) is connection
    assert connection.targets == [expected]
    assert not connection.closed
    connection.close()


@pytest.mark.parametrize("second_immediate", [False, True])
def test_unreachable_first_address_cannot_starve_healthy_second(monkeypatch, second_immediate):
    first = _Socket(errno.EINPROGRESS)
    second = _Socket(0 if second_immediate else errno.EINPROGRESS)
    sockets = iter((first, second))
    addresses = [
        (socket.AF_INET6, socket.SOCK_STREAM, 0, "", ("2001:db8::1", 465, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.2", 465)),
    ]
    deadline = _Deadline(10)
    monkeypatch.setattr(http_transport, "_resolve", lambda *_args: addresses)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args: addresses)
    monkeypatch.setattr(socket, "socket", lambda *_args: next(sockets))

    def select_ready(_readers, writers, _errors, timeout):
        assert 0 < timeout <= 10
        if second in writers:
            return [], [second], []
        deadline.ends = 0
        return [], [], []

    monkeypatch.setattr(http_transport.select, "select", select_ready)
    assert _smtp(deadline)._connect_tcp_socket("smtp.example.test", 465) is second
    assert first.closed
    assert not second.closed
    assert first.targets == [("2001:db8::1", 465, 0, 0)]
    assert second.targets == [("192.0.2.2", 465)]
    second.close()


@pytest.mark.parametrize("close_error", [False, True])
def test_cancellation_after_connection_closes_winner_without_masking_control(monkeypatch, close_error):
    stopped = threading.Event()
    winner = _Socket(on_connect=stopped.set, close_error=close_error)
    addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("192.0.2.1", 465))]
    monkeypatch.setattr(http_transport, "_resolve", lambda *_args: addresses)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args: addresses)
    monkeypatch.setattr(socket, "socket", lambda *_args: winner)
    with pytest.raises(_Cancelled):
        _smtp(_Deadline(10, stopped))._connect_tcp_socket("smtp.example.test", 465)
    assert winner.closed
