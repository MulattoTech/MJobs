"""Recovered local JSON origin/path guards and retry selection contracts."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cli import ui_e2e

ORIGIN = "http://127.0.0.1:18700"
PATH = "/profiles/fixture/audit-history?limit=2"


def reader():
    return ui_e2e.request_local_json

def response(value=None, *, ok=True, status=200):
    return SimpleNamespace(ok=ok, status=status, json=Mock(return_value=value))

@pytest.mark.parametrize("origin", [
    "https://127.0.0.1:18700", "http://example.invalid:18700",
    "http://user:synthetic@localhost:18700",
    "http://@localhost:18700", ORIGIN + "/prefix",
    ORIGIN + "?next=/settings", ORIGIN + "#fragment",
])
def test_target_must_be_a_bare_http_loopback_origin(origin):
    context, sleep = Mock(), Mock()
    with pytest.raises((RuntimeError, ValueError)):
        reader()(context, "GET", origin, PATH, sleep=sleep)
    context.get.assert_not_called()
    sleep.assert_not_called()

@pytest.mark.parametrize("path", [
    "https://example.invalid/data", "//example.invalid/data", "profiles", "/a\r\nx:y",
])
def test_path_is_an_origin_relative_read(path):
    context, sleep = Mock(), Mock()
    with pytest.raises(ValueError):
        reader()(context, "GET", ORIGIN, path, sleep=sleep)
    context.get.assert_not_called()
    sleep.assert_not_called()

def test_trailing_slash_does_not_change_the_requested_path():
    context, sleep = Mock(), Mock()
    context.get.return_value = response({"ready": True})
    assert reader()(context, "GET", ORIGIN + "/", "/readiness", sleep=sleep) == {"ready": True}
    context.get.assert_called_once_with(ORIGIN + "/readiness", timeout=10000, max_redirects=0)

@pytest.mark.parametrize("origin, eligible", [
    ("http://127.0.0.1:18700", True),
    ("http://localhost:18700/", True),
    ("http://127.0.0.2:18700", True),
    ("http://[::1]:18700", True),
    ("http://demo.example.test:18700", False),
    ("https://localhost:18700", False),
    ("http://localhost:18700/prefix", False),
    ("http://@localhost:18700", False),
    ("http://localhost:99999", False),
])
def test_only_bare_loopback_demo_origins_select_local_read_resilience(origin, eligible):
    assert ui_e2e._local_json_read_origin(origin) is eligible
