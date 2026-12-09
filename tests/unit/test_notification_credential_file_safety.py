"""Credential readers require one bounded plain file with a stable open identity."""
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.notifications import configuration as subject
from services.notifications.contract import NotificationError
from tests.unit.test_notification_configuration import config_data, email_config_data


def selected(tmp_path, kind, path):
    if kind == "token":
        config = subject.parse_config(config_data(tmp_path, token_file=str(path)))
        return lambda: subject.read_token(config, environ={})
    config = subject.parse_config(email_config_data(
        tmp_path, smtp_password_env="", smtp_password_file=str(path),
    ))
    return lambda: subject.read_smtp_password(config, environ={})


def metadata(path, **changes):
    value = path.stat()
    fields = {name: getattr(value, name) for name in
              ("st_mode", "st_nlink", "st_dev", "st_ino", "st_size", "st_uid", "st_mtime_ns", "st_ctime_ns")}
    fields["st_file_attributes"] = getattr(value, "st_file_attributes", 0)
    return SimpleNamespace(**{**fields, **changes})


def private_file(tmp_path, name="credential"):
    path = tmp_path / name
    path.write_bytes(b"synthetic_secret")
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("kind", ["token", "smtp"])
@pytest.mark.parametrize("changes", [
    {"st_mode": stat.S_IFIFO | 0o600}, {"st_mode": stat.S_IFCHR | 0o600},
    {"st_mode": stat.S_IFDIR | 0o700}, {"st_mode": stat.S_IFSOCK | 0o600},
    {"st_mode": stat.S_IFLNK | 0o600}, {"st_nlink": 2},
    {"st_file_attributes": 0x400}, {"st_size": 4097},
])
def test_unsafe_metadata_is_rejected_before_any_open(tmp_path, kind, changes):
    path = private_file(tmp_path)
    read = selected(tmp_path, kind, path)
    unsafe = metadata(path, **changes)
    with (
        patch.object(subject.os, "lstat", return_value=unsafe),
        patch.object(subject.os, "open", side_effect=AssertionError("unsafe os.open")) as raw_open,
        patch.object(Path, "open", side_effect=AssertionError("unsafe Path.open")) as path_open,
        pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"),
    ):
        read()
    assert raw_open.call_count == path_open.call_count == 0


@pytest.mark.parametrize("kind", ["token", "smtp"])
@pytest.mark.parametrize("changes", [
    {"st_mode": stat.S_IFIFO | 0o600}, {"st_nlink": 2},
    {"st_file_attributes": 0x400}, {"st_size": 4097},
])
def test_opened_handle_is_revalidated_and_closed_on_unsafe_metadata(tmp_path, kind, changes):
    path = private_file(tmp_path)
    read = selected(tmp_path, kind, path)
    unsafe = metadata(path, **changes)
    native_open, native_fstat = os.open, os.fstat
    opened = []
    def record_open(*args):
        descriptor = native_open(*args)
        opened.append(descriptor)
        return descriptor
    with (
        patch.object(subject.os, "open", side_effect=record_open),
        patch.object(subject.os, "fstat", return_value=unsafe),
        pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"),
    ):
        read()
    assert len(opened) == 1
    with pytest.raises(OSError):
        native_fstat(opened[0])


@pytest.mark.parametrize("kind", ["token", "smtp"])
def test_replacement_between_lstat_and_open_is_rejected_and_closed(tmp_path, kind):
    path = private_file(tmp_path)
    replacement = private_file(tmp_path, "replacement")
    replacement.write_bytes(b"synthetic_other_secret")
    read = selected(tmp_path, kind, path)
    native_open, native_fstat = os.open, os.fstat
    opened = []
    def replace_at_open(_path, flags):
        descriptor = native_open(replacement, flags)
        opened.append(descriptor)
        return descriptor
    with (
        patch.object(subject.os, "open", side_effect=replace_at_open),
        pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"),
    ):
        read()
    assert len(opened) == 1
    with pytest.raises(OSError):
        native_fstat(opened[0])


@pytest.mark.parametrize("kind", ["token", "smtp"])
@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_real_linked_credential_is_rejected(tmp_path, kind, link_kind):
    original = private_file(tmp_path)
    linked = tmp_path / "linked"
    try:
        if link_kind == "symlink":
            linked.symlink_to(original)
        else:
            os.link(original, linked)
    except OSError as error:
        pytest.skip(f"{link_kind} fixture unavailable: {type(error).__name__}, winerror={getattr(error, 'winerror', None)}")
    read = selected(tmp_path, kind, linked)
    with pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"):
        read()


@pytest.mark.parametrize("kind", ["token", "smtp"])
def test_plain_credentials_and_explicit_rotation_remain_supported(tmp_path, kind):
    path = private_file(tmp_path)
    read = selected(tmp_path, kind, path)
    assert read() == "synthetic_secret"
    replacement = private_file(tmp_path, "replacement")
    replacement.write_bytes(b"synthetic_rotated")
    replacement.replace(path)
    assert read() == "synthetic_rotated"


@pytest.mark.parametrize("kind", ["token", "smtp"])
def test_growth_after_stat_is_caught_by_bounded_read(tmp_path, kind):
    path = private_file(tmp_path)
    trusted = metadata(path)
    path.write_bytes(b"x" * 4097)
    read = selected(tmp_path, kind, path)
    with (
        patch.object(subject.os, "lstat", return_value=trusted),
        patch.object(subject.os, "fstat", return_value=trusted),
        pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"),
    ):
        read()


@pytest.mark.parametrize("kind", ["token", "smtp"])
def test_fstat_failure_closes_descriptor_without_private_error(tmp_path, kind):
    path = private_file(tmp_path)
    read = selected(tmp_path, kind, path)
    native_open, native_fstat = os.open, os.fstat
    opened = []
    def record_open(*args):
        descriptor = native_open(*args)
        opened.append(descriptor)
        return descriptor
    with (
        patch.object(subject.os, "open", side_effect=record_open),
        patch.object(subject.os, "fstat", side_effect=OSError("SYNTHETIC_PRIVATE_PATH")),
        pytest.raises(NotificationError, match="^NOTIFICATION_CREDENTIAL_UNAVAILABLE$"),
    ):
        read()
    assert len(opened) == 1
    with pytest.raises(OSError):
        native_fstat(opened[0])
