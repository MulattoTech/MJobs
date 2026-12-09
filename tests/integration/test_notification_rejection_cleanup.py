"""Confirmed webhook rejections retain durable pauses through cleanup failures."""

import httpx
import pytest

from services.notifications.configuration import parse_config
from services.notifications.events import event_from_row
from services.notifications.journal import DeliveryJournal
from services.notifications.providers import discord, slack


@pytest.mark.parametrize("provider,status,expected_code", [
    ("discord", 401, "NOTIFICATION_AUTH_REJECTED"),
    ("discord", 403, "NOTIFICATION_AUTH_REJECTED"),
    ("discord", 404, "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 400, "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 401, "NOTIFICATION_AUTH_REJECTED"),
    ("slack", 403, "NOTIFICATION_DESTINATION_REJECTED"),
    ("slack", 404, "NOTIFICATION_DESTINATION_REJECTED"),
])
@pytest.mark.parametrize("close_site,error_type", [
    (None, None),
    ("response", OSError),
    ("transport", OSError),
    ("response", httpx.ConnectError),
    ("transport", httpx.ConnectError),
    ("response", httpx.ReadTimeout),
    ("transport", httpx.ReadTimeout),
], ids=["clean", "response-oserror", "transport-oserror",
        "response-connect-error", "transport-connect-error",
        "response-timeout", "transport-timeout"])
def test_confirmed_rejection_keeps_pause_after_cleanup_and_journal_reopen(
        tmp_path, monkeypatch, provider, status, expected_code, close_site, error_type):
    config_data = {
        "version": 1, "enabled": True, "provider": provider,
        "profile_id": "synthetic-rejection-cleanup",
        "state_path": str(tmp_path / "delivery.sqlite"),
        "token_env": "SYNTHETIC_REJECTION_TOKEN",
    }
    if provider == "discord":
        config_data["webhook_id"] = "123456789012345678"
    else:
        config_data.update(slack_team_id="T1", slack_service_id="B1")
    config = parse_config(config_data)
    now = [1_800_000_000.0]
    journal = DeliveryJournal(config, clock=lambda: now[0])
    events = [event_from_row({
        "id": identifier, "kind": "DISCOVER", "state": "COMPLETED",
        "attempt_count": 1, "updated_at": "2026-12-09T00:00:00+00:00",
    }) for identifier in ("synthetic-first", "synthetic-second")]
    journal.enqueue_page(events, expected_cursor="", next_cursor="synthetic")
    claimed, reservation = journal.claim_next()
    calls = {"requests": 0, "response_closes": 0, "transport_closes": 0}

    class Body(httpx.SyncByteStream):
        def __iter__(self):
            raise AssertionError("A confirmed rejection must not read a response body")
            yield b""

        def close(self):
            calls["response_closes"] += 1
            if close_site == "response":
                raise error_type("SYNTHETIC_PRIVATE_CLEANUP_DETAIL")

    class Transport(httpx.BaseTransport):
        def handle_request(self, request):
            calls["requests"] += 1
            return httpx.Response(status, stream=Body())

        def close(self):
            calls["transport_closes"] += 1
            if close_site == "transport":
                raise error_type("SYNTHETIC_PRIVATE_CLEANUP_DETAIL")

    module = discord if provider == "discord" else slack
    provider_class = module.DiscordProvider if provider == "discord" else module.SlackProvider
    transport = Transport()
    # Keep self.transport=None to exercise owned default-transport classification.
    # This replacement is entirely inert: no socket, DNS or provider call occurs.
    monkeypatch.setattr(module, "SourceTransport", lambda deadline: transport)
    result = provider_class(config, environ={
        "SYNTHETIC_REJECTION_TOKEN": "synthetic_secret",
    }).send(claimed)
    assert (result.status, result.code) == ("REJECTED", expected_code)
    assert calls == {"requests": 1, "response_closes": 1, "transport_closes": 1}
    assert "SYNTHETIC_PRIVATE_CLEANUP_DETAIL" not in repr(result)

    journal.finish(claimed.event_key, reservation, result)
    now[0] += 120
    reopened = DeliveryJournal(config, clock=lambda: now[0])
    state = reopened.status()
    assert state["destination_paused"] is True
    assert state["pause_code"] == expected_code
    assert state["pause_event_key"] == claimed.event_key
    assert reopened.claim_next() is None
    assert calls["requests"] == 1
