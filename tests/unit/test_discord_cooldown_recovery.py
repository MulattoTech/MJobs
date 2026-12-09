"""Historical Discord cooldown/auth outcomes adapted to current native ACK transport."""
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import json

import httpx
import pytest

from services.notifications.providers import discord
from tests.unit.test_discord_provider import event, provider


def send(tmp_path, body=b"{}", headers=None):
    seen = []
    response = httpx.Response(429, content=body, headers={
        "Content-Type": "application/json", **(headers or {}),
    })
    result = provider(tmp_path, lambda request: seen.append(request) or response).send(event())
    assert len(seen) == 1
    assert "SYNTHETIC_PRIVATE" not in repr(result)
    return result


@pytest.mark.parametrize("body,headers,seconds", [
    (b'{"retry_after": 128.01}', {}, 129),
    (b'{}', {"X-RateLimit-Reset-After": "400.25"}, 401),
    (b'{"retry_after": 740.1}', {"Retry-After": "60", "X-RateLimit-Reset-After": "200"}, 741),
    (b'{"retry_after": 1}', {"Retry-After": "17.5", "X-RateLimit-Reset-After": "2"}, 18),
    (b'{"retry_after": 0}', {}, 1),
    (b'{"retry_after": 0.000001}', {}, 1),
    (b'{}', {}, 60),
    (b'{"retry_after": 31536000}', {}, 31536000),
    (b'{"retry_after": 1}', {"Retry-After": "31536000"}, 31536000),
])
def test_longest_valid_cooldown_is_never_shortened(tmp_path, body, headers, seconds):
    result = send(tmp_path, body, headers)
    assert result.status == "REJECTED" and result.code == "NOTIFICATION_RATE_LIMITED"
    assert result.retry_after == seconds


@pytest.mark.parametrize("body", [
    b'{"retry_after": true}', b'{"retry_after": "17"}', b'{"retry_after": -1}',
    b'{"retry_after": null}', b'{"retry_after": 31536001}',
    b'{"retry_after": 31536000.01}', b'{"retry_after": 1e100000}',
    b'{"retry_after": NaN}', b'{"retry_after": Infinity}', b'{"retry_after": -Infinity}',
    b'{"retry_after": 4, "retry_after": 500}', b'[]', b'null', b'false',
    b'SYNTHETIC_PRIVATE', b'{"retry_after": "\xff"}',
])
def test_unreadable_or_unsupported_body_never_selects_earlier_fallback(tmp_path, body):
    result = send(tmp_path, body, {"Retry-After": "1"})
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
    assert result.retry_after == 0


@pytest.mark.parametrize("name", ["Retry-After", "X-RateLimit-Reset-After"])
@pytest.mark.parametrize("value", ["-1", "NaN", "Infinity", "1e4", "31536001", "1, 50", "x" * 129])
def test_malformed_header_cannot_be_masked_by_shorter_valid_body(tmp_path, name, value):
    result = send(tmp_path, b'{"retry_after":1}', {name: value})
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
    assert result.retry_after == 0


def test_supported_http_date_hint_is_preserved(tmp_path):
    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=120), usegmt=True)
    result = send(tmp_path, b'{"retry_after":1}', {"Retry-After": future})
    assert result.code == "NOTIFICATION_RATE_LIMITED"
    assert 118 <= result.retry_after <= 120


class ForbiddenStream(httpx.SyncByteStream):
    def __iter__(self):
        raise AssertionError("Unsupported or oversized rate response must not be read")
    def close(self):
        pass


@pytest.mark.parametrize("headers", [
    {"Content-Type": "text/html"},
    {"Content-Type": "application/json", "Content-Encoding": "gzip"},
    {"Content-Type": "application/json", "Content-Length": "65537"},
])
def test_admission_bounds_reject_before_reading_rate_body(tmp_path, headers):
    result = provider(tmp_path, lambda _request: httpx.Response(
        429, headers=headers, stream=ForbiddenStream())).send(event())
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"


def test_stream_byte_limit_prevents_earlier_retry(tmp_path):
    result = send(tmp_path, b'{"padding":"' + b"x" * 65536 + b'","retry_after":1000}')
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"


def test_confirmed_429_with_expired_body_read_stops_instead_of_default_retry(tmp_path, monkeypatch):
    class Deadline:
        def __init__(self, _seconds):
            self.calls = 0
        def __call__(self):
            self.calls += 1
            if self.calls > 1:
                raise discord._DeadlineExpired()
    monkeypatch.setattr(discord, "_Deadline", Deadline)
    result = send(tmp_path, b'{"retry_after":1000}', {"Retry-After": "1"})
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"


@pytest.mark.parametrize("status", [401, 403])
def test_auth_rejection_uses_existing_explicit_credential_recovery_code(tmp_path, status):
    result = provider(tmp_path, lambda _request: httpx.Response(
        status, stream=ForbiddenStream())).send(event())
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_AUTH_REJECTED"
    assert result.retry_after == 0


def test_missing_destination_remains_permanent_rejection(tmp_path):
    result = provider(tmp_path, lambda _request: httpx.Response(
        404, stream=ForbiddenStream())).send(event())
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_DESTINATION_REJECTED"


def test_decoder_recursion_failure_never_selects_shorter_retry(tmp_path, monkeypatch):
    def exhausted_decoder(*_args, **_kwargs):
        raise RecursionError("SYNTHETIC_PRIVATE")
    monkeypatch.setattr(discord.json, "loads", exhausted_decoder)
    result = send(tmp_path, b'{"retry_after":1000}', {"Retry-After": "1"})
    assert result.status == "REJECTED"
    assert result.code == "NOTIFICATION_RATE_LIMIT_UNSUPPORTED"
