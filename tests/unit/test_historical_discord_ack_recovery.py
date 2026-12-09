"""Recovered Discord acknowledgment checks using an in-memory HTTP transport."""
import json

import httpx
import pytest

from services.notifications.configuration import NotificationConfig
from services.notifications.contract import NotificationEvent
from services.notifications.events import message_for
from services.notifications.providers import discord

WEBHOOK_ID = "123456789012345678"
MESSAGE_ID = "234567890123456789"
MESSAGE = message_for("DISCOVER", "COMPLETED")
EVENT = NotificationEvent("synthetic-event", "synthetic-operation", "DISCOVER",
                          "COMPLETED", "2026-12-08T00:00:00+00:00", 1, MESSAGE)


def acknowledgement(**changes):
    return {
        "id": MESSAGE_ID, "webhook_id": WEBHOOK_ID, "content": MESSAGE,
        "tts": False, "mention_everyone": False, "mentions": [],
        "mention_roles": [], "attachments": [], "embeds": [], **changes,
    }


def deliver(*, payload=None, content=None, status=200, headers=None):
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "POST"
        assert request.url.host == "discord.com"
        assert request.url.params["wait"] == "true"
        assert json.loads(request.content) == {
            "content": MESSAGE, "allowed_mentions": {"parse": []},
        }
        kwargs = {"content": content} if content is not None else {
            "json": acknowledgement() if payload is None else payload,
        }
        return httpx.Response(status, headers=headers, **kwargs)

    config = NotificationConfig(
        enabled=True, provider="discord", profile_id="synthetic-profile",
        webhook_id=WEBHOOK_ID, token_env="HSR_SYNTHETIC_TOKEN", request_timeout=2,
    )
    result = discord.DiscordProvider(
        config, transport=httpx.MockTransport(handle),
        environ={"HSR_SYNTHETIC_TOKEN": "synthetic-not-a-real-credential"},
    ).send(EVENT)
    assert len(requests) == 1
    return result


@pytest.mark.parametrize("message_id", [MESSAGE_ID, "18446744073709551615"])
def test_matching_native_ack_preserves_confirmed_message_id(message_id):
    result = deliver(payload=acknowledgement(id=message_id))
    assert result.status == "DELIVERED"
    assert result.message_id == message_id


@pytest.mark.parametrize("changes", [
    {"id": "00000000000000001"},
    {"id": "18446744073709551616"},
    {"id": "99999999999999999999"},
    {"id": True}, {"id": 1}, {"id": None},
    {"webhook_id": "987654321098765432"},
    {"webhook_id": None},
    {"content": "A different generic message"},
    {"content": None},
    {"tts": True}, {"tts": 0},
    {"mention_everyone": True}, {"mention_everyone": 0},
    {"mentions": [{"id": "345678901234567890"}]},
    {"mentions": None}, {"mention_roles": ["345678901234567890"]},
    {"attachments": [{}]}, {"embeds": [{}]},
    {"mention_channels": [{}]}, {"components": [{}]},
    {"components": None},
])
def test_unmatched_or_side_effecting_ack_never_claims_delivery(changes):
    result = deliver(payload=acknowledgement(**changes))
    assert result.status == "UNKNOWN"
    assert result.code == "NOTIFICATION_ACK_INVALID"
    assert result.message_id is None


@pytest.mark.parametrize("field", [
    "id", "webhook_id", "content", "tts", "mention_everyone",
    "mentions", "mention_roles", "attachments", "embeds",
])
def test_missing_required_native_ack_fields_are_not_proof(field):
    payload = acknowledgement()
    del payload[field]
    result = deliver(payload=payload)
    assert result.status == "UNKNOWN"
    assert result.message_id is None


def test_empty_success_reply_cannot_confirm_wait_true_message():
    result = deliver(status=204, content=b"")
    assert result.status == "UNKNOWN"
    assert result.code == "NOTIFICATION_ACK_UNCONFIRMED"
    assert result.message_id is None


@pytest.mark.parametrize("extra", [
    '"id":"99999999999999999999",',
    '"content":"a mismatched prior value",',
    '"untrusted":NaN,',
])
def test_ambiguous_or_nonfinite_json_cannot_be_acknowledgment(extra):
    raw = ("{" + extra + json.dumps(acknowledgement())[1:]).encode()
    result = deliver(content=raw, headers={"Content-Type": "application/json"})
    assert result.status == "UNKNOWN"
    assert result.code == "NOTIFICATION_ACK_INVALID"


def test_excessively_nested_json_is_a_sanitized_unknown_result():
    raw = b"[" * 3000 + b"0" + b"]" * 3000
    result = deliver(content=raw, headers={"Content-Type": "application/json"})
    assert result.status == "UNKNOWN"
    assert result.code == "NOTIFICATION_ACK_INVALID"


def test_decoding_cannot_outlive_the_total_request_deadline(monkeypatch):
    class Deadline:
        expired = False

        def __call__(self):
            if self.expired:
                raise discord._DeadlineExpired()

    deadline = Deadline()
    original_loads = json.loads

    def decode(value, **kwargs):
        result = original_loads(value, **kwargs)
        # Request verification is performed by MockTransport; only the response
        # acknowledgment JSON marks the synthetic deadline as elapsed.
        if isinstance(result, dict) and "webhook_id" in result:
            deadline.expired = True
        return result

    monkeypatch.setattr(discord, "_Deadline", lambda _seconds: deadline)
    monkeypatch.setattr(discord.json, "loads", decode)
    result = deliver()
    assert result.status == "UNKNOWN"
    assert result.code == "NOTIFICATION_DELIVERY_TIMEOUT"
    assert result.message_id is None


def test_oversized_declared_ack_is_rejected_without_body_consumption():
    result = deliver(headers={
        "Content-Type": "application/json", "Content-Length": "65537",
    })
    assert result.status == "UNKNOWN"
    assert result.code == "NOTIFICATION_ACK_TOO_LARGE"
