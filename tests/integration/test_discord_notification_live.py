"""Owned HTTP wire proof for native Discord ACK; no external webhook is used."""
import json
import logging
import time
import pytest
from services.notifications.configuration import parse_config
from services.notifications.providers.discord import DiscordProvider, _Deadline
from tests.unit.test_discord_provider import config_data, event, acknowledgement
from tests.integration.test_slack_notification_live import HTTPPeer, LoopbackTransport

TOKEN = "synthetic_webhook_token"


def local_provider(tmp_path, transport):
    return DiscordProvider(parse_config(config_data(tmp_path, request_timeout=2)),
        transport=transport, environ={"DISCORD_SYNTHETIC_TOKEN": TOKEN})


def test_real_owned_wire_exact_post_ack_no_environment_proxy_and_no_private_logs(tmp_path, monkeypatch, caplog):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(key, "http://127.0.0.1:1")
    with HTTPPeer(body=json.dumps(acknowledgement()).encode("utf-8"), headers=[("Content-Type", "application/json"),
            ("X-Private-Value", TOKEN)]) as peer, LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
        with caplog.at_level(logging.DEBUG):
            result = local_provider(tmp_path, transport).send(event())
        assert (result.status, result.code, result.message_id) == (
            "DELIVERED", "NOTIFICATION_SERVER_ACCEPTED", "123456789012345678")
        assert peer.connections == len(peer.requests) == 1
        request = peer.requests[0]
        assert request["target"].decode() == "/api/webhooks/12345678901234567/" + TOKEN + "?wait=true"
        assert json.loads(request["body"]) == {"content": event().message, "allowed_mentions": {"parse": []}}
        assert request["headers"][b"accept-encoding"] == b"identity"
        assert b"authorization" not in request["headers"] and b"cookie" not in request["headers"]
        assert TOKEN not in caplog.text + repr(result)
    assert transport.closed and not peer.thread.is_alive()


@pytest.mark.parametrize("kind,code", [
    ("redirect", "NOTIFICATION_ACK_UNCONFIRMED"),
    ("malformed", "NOTIFICATION_ACK_INVALID"),
    ("lost_ack", "NOTIFICATION_TRANSPORT_UNCERTAIN"),
    ("missing", "NOTIFICATION_ACK_UNCONFIRMED"),
])
def test_actual_uncertain_wire_reply_has_one_attempt_and_no_followup(tmp_path, kind, code):
    body = acknowledgement()
    if kind == "malformed":
        body["id"] = TOKEN
    status = 302 if kind == "redirect" else 204 if kind == "missing" else 200
    with HTTPPeer(status=status, body=b"" if status == 204 else json.dumps(body).encode(),
            mode="lost_ack" if kind == "lost_ack" else "normal",
            headers=[("Content-Type", "application/json"), ("Location", "https://example.invalid/")]) as peer, LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
        result = local_provider(tmp_path, transport).send(event())
        assert (result.status, result.code) == ("UNKNOWN", code)
        assert peer.received.is_set() and len(peer.requests) == 1


def test_real_slow_body_cannot_extend_whole_request_deadline_and_owned_socket_closes(tmp_path):
    started = time.monotonic()
    with HTTPPeer(body=json.dumps(acknowledgement()).encode("utf-8"), mode="slow_body",
            headers=[("Content-Type", "application/json")]) as peer, LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
        result = local_provider(tmp_path, transport).send(event())
        assert (result.status, result.code) == ("UNKNOWN", "NOTIFICATION_DELIVERY_TIMEOUT")
        assert time.monotonic() - started < 4.5 and len(peer.requests) == 1
    assert transport.closed and not peer.thread.is_alive()
