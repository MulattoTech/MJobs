"""Recovered historical credential/SMTP parsing contracts, using synthetic data only."""
from dataclasses import replace
import logging

import httpx
import pytest

from services.notifications import configuration
from services.notifications.contract import NotificationError
from services.notifications.providers import discord
from tests.unit.test_discord_provider import config_data, event
from tests.unit.test_notification_configuration import email_config_data


def native_ack(config):
    return {
        "id": "234567890123456789", "webhook_id": config.webhook_id,
        "content": event().message, "tts": False, "mention_everyone": False,
        "mentions": [], "mention_roles": [], "attachments": [], "embeds": [],
    }


def private_file(tmp_path, raw):
    path = tmp_path / "synthetic-credential"
    path.write_bytes(raw)
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("secret,encoded", [
    ("fixture/+?#%\u96ea", "fixture%2F%2B%3F%23%25%E9%9B%AA"),
    ("%2F", "%252F"),
    ("..safe/../id?", "..safe%2F..%2Fid%3F"),
    ("a\\b", "a%5Cb"),
    ("a:b@c", "a%3Ab%40c"),
])
def test_discord_opaque_utf8_token_is_one_exact_encoded_path_segment(
        tmp_path, caplog, secret, encoded):
    config = configuration.parse_config(config_data(tmp_path))
    requests = []

    def receive(request):
        requests.append(request)
        assert request.url.scheme == "https"
        assert request.url.host == "discord.com"
        assert request.url.port is None
        assert request.url.raw_path == (
            "/api/webhooks/" + config.webhook_id + "/" + encoded + "?wait=true"
        ).encode("ascii")
        assert request.headers["accept-encoding"] == "identity"
        logging.getLogger("httpx").info("synthetic request %s", request.url)
        logging.getLogger("httpcore.http11").debug("synthetic secret %r", secret)
        return httpx.Response(200, json=native_ack(config))

    with caplog.at_level(logging.DEBUG):
        result = discord.DiscordProvider(
            config, environ={"DISCORD_SYNTHETIC_TOKEN": secret},
            transport=httpx.MockTransport(receive),
        ).send(event())
    assert result.status == "DELIVERED"
    assert len(requests) == 1
    assert secret not in caplog.text and encoded not in caplog.text
    assert "/api/webhooks/" not in caplog.text
    assert secret not in repr(result) and encoded not in repr(result)


@pytest.mark.parametrize("secret", ["a" * 4096, "\u96ea" * 1365 + "a", "\U0001f600" * 1024])
def test_discord_environment_credential_limit_counts_utf8_bytes(tmp_path, secret):
    config = configuration.parse_config(config_data(tmp_path))
    assert len(secret.encode("utf-8")) == 4096
    assert configuration.read_token(
        config, environ={"DISCORD_SYNTHETIC_TOKEN": secret},
    ) == secret


@pytest.mark.parametrize("secret", [
    "", "x" * 4097, "\u96ea" * 1366, "\U0001f600" * 1024 + "x",
    "\ud800", b"bytes-not-text", 7, None, ".", "..",
] + ["left" + chr(value) + "right" for value in [*range(33), 127]])
def test_discord_invalid_environment_secret_never_constructs_transport(tmp_path, monkeypatch, secret):
    config = configuration.parse_config(config_data(tmp_path))
    calls = []

    def forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        pytest.fail("Invalid credential reached HTTP client construction")

    monkeypatch.setattr(discord.httpx, "Client", forbidden)
    result = discord.DiscordProvider(
        config, environ={"DISCORD_SYNTHETIC_TOKEN": secret},
    ).send(event())
    assert (result.status, result.code) == ("REJECTED", "NOTIFICATION_CREDENTIAL_UNAVAILABLE")
    assert calls == []


@pytest.mark.parametrize("raw,expected", [
    (b"plain-token", "plain-token"),
    (b"plain-token\n", "plain-token"),
    (b"plain-token\r\n", "plain-token"),
    ("opaque/+\u96ea".encode("utf-8"), "opaque/+\u96ea"),
    ("opaque/+\u96ea\n".encode("utf-8"), "opaque/+\u96ea"),
    ("opaque/+\u96ea\r\n".encode("utf-8"), "opaque/+\u96ea"),
    (("\u96ea" * 1365 + "a").encode("utf-8"), "\u96ea" * 1365 + "a"),
])
def test_discord_private_file_removes_only_one_optional_terminal_newline(tmp_path, raw, expected):
    path = private_file(tmp_path, raw)
    config = configuration.parse_config(config_data(tmp_path, token_env="", token_file=str(path)))
    assert configuration.read_token(config) == expected


@pytest.mark.parametrize("raw", [
    b"", b"\xff", b"token\n\n", b"token\r\n\r\n", b"token\n\r\n",
    b"token\r", b" token", b"token ", b"\ttoken", b"token\t",
    b"\vtoken", b"token\f", b"token\nother", b"token\x00",
    b".", b"..", b"t" * 4096 + b"\n", "\u96ea".encode("utf-8") * 1366,
])
def test_discord_private_file_rejects_extra_newline_controls_and_oversize(tmp_path, raw):
    path = private_file(tmp_path, raw)
    config = configuration.parse_config(config_data(tmp_path, token_env="", token_file=str(path)))
    with pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"):
        configuration.read_token(config)


@pytest.mark.parametrize("secret", [".", "..", "a/b?c#d%", "\u96ea"])
def test_discord_revalidates_reader_result_before_fixed_route_construction(tmp_path, monkeypatch, secret):
    config = configuration.parse_config(config_data(tmp_path))
    monkeypatch.setattr(discord, "read_token", lambda *_args, **_kwargs: secret)
    requests = []

    def receive(request):
        requests.append(request)
        return httpx.Response(200, json=native_ack(config))

    result = discord.DiscordProvider(config, transport=httpx.MockTransport(receive)).send(event())
    assert result.status == ("REJECTED" if secret in {".", ".."} else "DELIVERED")
    assert len(requests) == (0 if secret in {".", ".."} else 1)


@pytest.mark.parametrize("provider", ["ntfy", "slack"])
def test_other_providers_keep_existing_ascii_token_and_file_normalization(tmp_path, provider):
    config = configuration.NotificationConfig(
        enabled=True, provider=provider, token_env="SYNTHETIC_TOKEN",
    )
    for secret in ("opaque/\u96ea", "white space", "x" * 4097):
        with pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"):
            configuration.read_token(config, environ={"SYNTHETIC_TOKEN": secret})
    assert configuration.read_token(config, environ={"SYNTHETIC_TOKEN": "plain-token"}) == "plain-token"
    path = private_file(tmp_path, b" \tplain-token\r\n\n")
    assert configuration.read_token(replace(config, token_env="", token_file=str(path))) == "plain-token"


def test_discord_binding_never_includes_secret_location_or_value(tmp_path):
    first = configuration.parse_config(config_data(tmp_path))
    second = configuration.parse_config(config_data(tmp_path, token_env="ROTATED_SYNTHETIC_TOKEN"))
    third = configuration.parse_config(config_data(
        tmp_path, token_env="", token_file=str(tmp_path / "unopened-credential"),
    ))
    assert first.binding == second.binding == third.binding
    assert configuration.read_token(first, environ={"DISCORD_SYNTHETIC_TOKEN": "opaque/\u96ea"}) == "opaque/\u96ea"
    assert configuration.read_token(second, environ={"ROTATED_SYNTHETIC_TOKEN": "new+token"}) == "new+token"
    assert first.binding == second.binding
    assert not (tmp_path / "unopened-credential").exists()
    assert replace(first, webhook_id="12345678901234568").binding != first.binding


@pytest.mark.parametrize("value", ["SMTP.Example.TEST", "smtp.example.test", "SMTP.EXAMPLE.TEST"])
def test_smtp_host_canonicalization_preserves_current_binding(tmp_path, value):
    config = configuration.parse_config(email_config_data(tmp_path, smtp_host=value))
    canonical = configuration.parse_config(email_config_data(tmp_path, smtp_host="smtp.example.test"))
    assert config.smtp_host == "smtp.example.test"
    assert config.binding == canonical.binding
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("value", [
    "SMTP.Example.TEST.", "smtp.example.test.", "", ".", "smtp.example.test..", "smtp..example.test", " smtp.example.test.",
    "smtp.example.test.\n", "smtp.example.test./path", "smtp.example.test.:465",
    "smtp://smtp.example.test.", "smtp.example.test.%", "fe80::1%owned-zone",
    "smtp.ex\u00e4mple.test.", "a" * 64 + ".example.test.",
])
def test_smtp_host_rejects_ambiguous_aliases_and_controls(tmp_path, value):
    with pytest.raises(NotificationError, match="^NOTIFICATION_CONFIG_INVALID$"):
        configuration.parse_config(email_config_data(tmp_path, smtp_host=value))
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("field", ["smtp_sender", "smtp_recipient"])
@pytest.mark.parametrize("value", [
    "owner@example.test.", "owner@example..test", "owner@.example.test",
    "owner@example.test.\n", "Display <owner@example.test>", "one@example.test,two@example.test",
])
def test_smtp_mailboxes_do_not_inherit_host_trailing_dot_relaxation(tmp_path, field, value):
    with pytest.raises(NotificationError, match="^NOTIFICATION_CONFIG_INVALID$"):
        configuration.parse_config(email_config_data(tmp_path, **{field: value}))


@pytest.mark.parametrize("length,accepted", [(255, True), (320, True), (321, False)])
def test_smtp_username_retains_historical_actual_adapter_boundary(tmp_path, length, accepted):
    data = email_config_data(tmp_path, smtp_username="u" * length)
    if accepted:
        assert configuration.parse_config(data).smtp_username == "u" * length
    else:
        with pytest.raises(NotificationError, match="^NOTIFICATION_CONFIG_INVALID$"):
            configuration.parse_config(data)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("suffix", [b"", b"\n", b"\r\n"])
def test_smtp_password_preserves_printable_leading_and_trailing_spaces(tmp_path, suffix):
    path = private_file(tmp_path, b" leading and trailing ! " + suffix)
    config = configuration.parse_config(email_config_data(
        tmp_path, smtp_password_env="", smtp_password_file=str(path),
    ))
    assert configuration.read_smtp_password(config) == " leading and trailing ! "
