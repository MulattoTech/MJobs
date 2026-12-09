"""Recovered private notification boundaries adapted to fixed official origins."""
from dataclasses import replace
from pathlib import Path
import socket

import pytest

from services.notifications.configuration import parse_config
from services.notifications.contract import NotificationError


def discord_data(tmp_path, **changes):
    return {
        "version": 1, "enabled": True, "provider": "discord", "profile_id": "fixture",
        "webhook_id": "123456789012345678", "token_env": "DISCORD_TOKEN",
        "state_path": str(tmp_path / "discord.sqlite3"), **changes,
    }


def forbidden(*args, **kwargs):
    raise AssertionError("Configuration accessed a credential or network")


@pytest.mark.parametrize("field,value", [
    ("server_url", "https://discord.com"),
    ("server_url", "http://127.0.0.1:8123"),
    ("server_url", "https://discord.com/api/webhooks/123/PRIVATE_TOKEN"),
    ("allow_loopback_http", False), ("allow_loopback_http", True),
])
def test_fixed_official_discord_origin_cannot_be_overridden(tmp_path, field, value):
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_CONFIG_INVALID$"):
        parse_config(discord_data(tmp_path, **{field: value}))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("webhook", ["10000000000000000", "18446744073709551615"])
def test_canonical_uint64_bounds_preserve_current_native_id_length(tmp_path, webhook):
    assert parse_config(discord_data(tmp_path, webhook_id=webhook)).webhook_id == webhook


@pytest.mark.parametrize("webhook", [
    "", "0", "1", "9999999999999999", "00000000000000000", "012345678901234567",
    "18446744073709551616", "99999999999999999999", "9" * 21,
    "-123456789012345678", "+123456789012345678", "12345678901234567.0",
    "12345678901234567e1", " 123456789012345678", "123456789012345678\n",
    "١٢٣٤٥٦٧٨٩٠١٢٣٤٥٦٧٨", 123456789012345678, True, None, [],
])
def test_noncanonical_or_out_of_range_webhook_ids_are_rejected(tmp_path, webhook):
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_CONFIG_INVALID$"):
        parse_config(discord_data(tmp_path, webhook_id=webhook))


@pytest.mark.parametrize("changes", [
    {"token_env": ""}, {"token_env": None}, {"token_file": 1}, {"token_env": True},
    {"token_env": "TOKEN", "token_file": "/private/token"},
    {"token_env": "BAD\nNAME"}, {"token_env": "A" * 129},
    {"token_env": "", "token_file": "relative.token"},
    {"profile_id": ""}, {"profile_id": "x" * 129}, {"state_path": "relative.db"},
    {"poll_seconds": True}, {"poll_seconds": 1}, {"poll_seconds": 301},
    {"batch_size": 0}, {"batch_size": 201}, {"request_timeout": 1}, {"request_timeout": 31},
    {"webhook_token": "INLINE_SECRET"}, {"token": "INLINE_SECRET"},
])
def test_reference_and_common_bounds_fail_with_stable_diagnostics(tmp_path, changes):
    with pytest.raises(NotificationError) as error:
        parse_config(discord_data(tmp_path, **changes))
    assert str(error.value) == "NOTIFICATION_CONFIG_INVALID"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("control", ["\x00", "\x01", "\t", "\n", "\r", "\x1f", "\x7f", "\x85", "\x9f"])
@pytest.mark.parametrize("field", ["token_file", "state_path", "smtp_password_file"])
def test_private_path_controls_are_rejected_before_reading(tmp_path, control, field, monkeypatch):
    monkeypatch.setattr(Path, "open", forbidden)
    raw = discord_data(tmp_path)
    path = str(tmp_path / ("private" + control + ".value"))
    if field == "smtp_password_file":
        raw = {
            "version": 1, "enabled": True, "provider": "email", "profile_id": "fixture",
            "smtp_host": "smtp.example.test", "smtp_sender": "sender@example.test",
            "smtp_recipient": "recipient@example.test", "smtp_username": "synthetic",
            "smtp_password_file": path, "state_path": str(tmp_path / "email.sqlite3"),
        }
    else:
        raw[field] = path
        if field == "token_file":
            raw["token_env"] = ""
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_CONFIG_INVALID$"):
        parse_config(raw)


def test_unicode_secret_reference_and_environment_boundary_are_pure(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    secret = str(tmp_path / "private-凭据.token")
    assert parse_config(discord_data(tmp_path, token_env="", token_file=secret)).token_file == secret
    assert parse_config(discord_data(tmp_path, token_env="T" * 128)).token_env == "T" * 128
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("foreign", [
    "topic", "slack_team_id", "slack_service_id", "smtp_host", "smtp_sender",
    "smtp_recipient", "smtp_username", "smtp_password_env", "smtp_password_file",
])
def test_foreign_provider_fields_are_rejected_even_when_empty(tmp_path, foreign):
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_CONFIG_INVALID$"):
        parse_config(discord_data(tmp_path, **{foreign: ""}))


def test_native_identity_binding_excludes_credential_rotation(tmp_path):
    original = parse_config(discord_data(tmp_path))
    rotated = parse_config(discord_data(tmp_path, token_env="ROTATED_TOKEN"))
    moved_file = parse_config(discord_data(tmp_path, token_env="", token_file=str(tmp_path / "elsewhere.token")))
    assert original.binding == rotated.binding == moved_file.binding
    assert original.binding != replace(original, webhook_id="123456789012345679").binding
    assert original.binding != replace(original, profile_id="another").binding


def test_disabled_config_does_not_resolve_credentials_or_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    config = parse_config(discord_data(tmp_path, enabled=False, webhook_id="invalid", token_env=""))
    assert not config.enabled
    assert not list(tmp_path.iterdir())
