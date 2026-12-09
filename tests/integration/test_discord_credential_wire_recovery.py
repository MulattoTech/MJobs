"""Owned wire binds opaque synthetic Discord credentials to one encoded segment."""
import json
import logging

import pytest

from services.notifications.configuration import parse_config
from services.notifications.providers.discord import DiscordProvider, _Deadline
from tests.integration.test_slack_notification_live import HTTPPeer, LoopbackTransport
from tests.unit.test_discord_provider import acknowledgement, config_data, event

SECRET = "fixture/+?#%\u96ea"
ENCODED = "fixture%2F%2B%3F%23%25%E9%9B%AA"


@pytest.mark.parametrize("from_file", [False, True], ids=["synthetic-environment", "private-file-one-crlf"])
def test_actual_wire_opaque_credential_is_encoded_once_on_fixed_discord_route(
        tmp_path, caplog, from_file):
    changes = {}
    environment = {"DISCORD_SYNTHETIC_TOKEN": SECRET}
    if from_file:
        credential = tmp_path / "owned-synthetic-discord-credential"
        credential.write_bytes((SECRET + "\r\n").encode("utf-8"))
        credential.chmod(0o600)
        changes = {"token_env": "", "token_file": str(credential)}
        environment = {}
    config = parse_config(config_data(tmp_path, request_timeout=2, **changes))
    with HTTPPeer(body=json.dumps(acknowledgement()).encode("utf-8"),
            headers=[("Content-Type", "application/json")]) as peer:
        with LoopbackTransport(peer.port, "discord.com", _Deadline) as transport:
            with caplog.at_level(logging.DEBUG):
                result = DiscordProvider(config, environ=environment, transport=transport).send(event())
            assert (result.status, result.code, result.message_id) == (
                "DELIVERED", "NOTIFICATION_SERVER_ACCEPTED", "123456789012345678")
            assert peer.connections == len(peer.requests) == transport.requests == 1
            request = peer.requests[0]
            assert request["target"] == (
                "/api/webhooks/" + config.webhook_id + "/" + ENCODED + "?wait=true"
            ).encode("ascii")
            assert request["headers"][b"host"] == b"discord.com"
            assert request["headers"][b"accept-encoding"] == b"identity"
            assert json.loads(request["body"]) == {
                "content": event().message, "allowed_mentions": {"parse": []},
            }
            assert b"authorization" not in request["headers"] and b"cookie" not in request["headers"]
            assert SECRET not in caplog.text + repr(result)
            assert ENCODED not in caplog.text + repr(result)
            assert "/api/webhooks/" not in caplog.text
        assert transport.closed
    assert not peer.thread.is_alive() and peer.server.fileno() == -1
