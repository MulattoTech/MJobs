"""Credential references reject nonlocal/device selectors before filesystem access."""
from pathlib import Path

import pytest

from services.notifications import configuration
from services.notifications.contract import NotificationError


def config_data(tmp_path, provider, *, filename=None, environment=None):
    data = {"version": 1, "enabled": True, "provider": provider,
            "profile_id": "fixture", "state_path": str(tmp_path / "journal.sqlite3")}
    if provider == "ntfy":
        data.update(server_url="https://notifications.example.invalid", topic="synthetic")
    elif provider == "discord":
        data.update(webhook_id="12345678901234567")
    elif provider == "slack":
        data.update(slack_team_id="T0123456789", slack_service_id="B0123456789")
    else:
        data.update(smtp_host="smtp.example.invalid", smtp_sender="sender@example.invalid",
                    smtp_recipient="recipient@example.invalid", smtp_username="synthetic-user")
    prefix = "smtp_password" if provider == "email" else "token"
    if filename is not None:
        data[prefix + "_file"] = filename
    if environment is not None:
        data[prefix + "_env"] = environment
    return data


def parse_without_filesystem(monkeypatch, data):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Credential selector parsing must not inspect the filesystem")
    with monkeypatch.context() as guards:
        guards.setattr(configuration.os, "lstat", forbidden)
        guards.setattr(configuration.os, "stat", forbidden)
        guards.setattr(configuration.os, "open", forbidden)
        guards.setattr(Path, "open", forbidden)
        return configuration.parse_config(data)


@pytest.mark.parametrize("provider", ["ntfy", "discord", "slack", "email"])
@pytest.mark.parametrize("filename", [
    "//server/share/credential.txt", r"\\server\share\credential.txt",
    r"\\?\C:\private\credential.txt", r"\\.\NUL", "//?/C:/private/credential.txt",
    r"C:\NUL", r"C:\private\COM1.txt", r"C:\private\LPT9.log",
    r"C:\private\credential.txt:alternate", r"C:\private\credential.txt::$DATA",
    r"C:\private\CON", r"C:\private\AUX.txt", "C:/private/NUL",
])
def test_credential_selector_rejects_remote_device_and_stream_forms_without_reads(
        tmp_path, monkeypatch, provider, filename):
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_CONFIG_INVALID$") as captured:
        parse_without_filesystem(monkeypatch, config_data(tmp_path, provider, filename=filename))
    assert filename not in str(captured.value)


@pytest.mark.parametrize("provider", ["ntfy", "discord", "slack", "email"])
@pytest.mark.parametrize("control", [chr(value) for value in range(128, 160)])
def test_credential_selector_rejects_c1_controls_without_reads(tmp_path, monkeypatch, provider, control):
    filename = str(tmp_path / ("synthetic" + control + ".secret"))
    with pytest.raises(NotificationError, match=r"^NOTIFICATION_CONFIG_INVALID$"):
        parse_without_filesystem(monkeypatch, config_data(tmp_path, provider, filename=filename))


@pytest.mark.parametrize("provider", ["ntfy", "discord", "slack", "email"])
@pytest.mark.parametrize("kind", ["unicode", "maximum"])
def test_local_unicode_and_maximum_length_references_stay_pure(tmp_path, monkeypatch, provider, kind):
    filename = str(tmp_path / "synthetic-東京-ąccent.secret")
    if kind == "maximum":
        prefix = str(tmp_path / "synthetic-")
        filename = prefix + "x" * (4096 - len(prefix))
    data = config_data(tmp_path, provider, filename=filename)
    result = parse_without_filesystem(monkeypatch, data)
    assert getattr(result, "smtp_password_file" if provider == "email" else "token_file") == filename
    assert result.state_path == data["state_path"]


@pytest.mark.parametrize("provider", ["ntfy", "discord", "slack", "email"])
def test_explicit_environment_selector_is_unchanged_and_pure(tmp_path, monkeypatch, provider):
    environment = "S" * 128
    result = parse_without_filesystem(monkeypatch, config_data(tmp_path, provider, environment=environment))
    assert getattr(result, "smtp_password_env" if provider == "email" else "token_env") == environment


@pytest.mark.parametrize("provider", ["ntfy", "discord", "slack", "email"])
def test_disabled_configuration_does_not_validate_or_access_credential_selectors(tmp_path, monkeypatch, provider):
    data = config_data(tmp_path, provider, filename="//server/share/synthetic.secret")
    data["enabled"] = False
    result = parse_without_filesystem(monkeypatch, data)
    assert result.enabled is False
