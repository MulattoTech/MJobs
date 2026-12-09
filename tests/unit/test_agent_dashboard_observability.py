from __future__ import annotations

import io
import json
import sqlite3
import subprocess
import time
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from tools.agent_dashboard.observability import antigravity_usage_snapshot, codex_usage_snapshot, opencode_usage_snapshot, read_codex_rate_limits
from tools.agent_dashboard.server import create_app
from tools.agent_dashboard.supervisor import AgentSupervisor


DIAGNOSTIC = "SYNTHETIC_PRIVATE_TELEMETRY C:/private/config Traceback"
CODEX_ERROR = "Codex usage is unavailable. Try refreshing again."
OPENCODE_ERROR = "OpenCode usage is unavailable. Try refreshing again."


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
@pytest.mark.parametrize("tokens", [0, 12])
def test_antigravity_transcript_diagnostics_are_safe_through_http_and_recover(tmp_path, error, tokens):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    home = tmp_path / "synthetic-home"
    transcript = home / ".gemini/antigravity-cli/brain/synthetic-conversation/.system_generated/logs/transcript_full.jsonl"
    transcript.parent.mkdir(parents=True)
    records = [
        {"type": "USER_INPUT", "content": "worktree=" + tmp_path.as_posix()},
        {"type": "PLANNER_RESPONSE", "input_tokens": tokens, "output_tokens": 3},
    ]
    transcript.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    real_open = Path.open
    reads = []

    def fail_summary(path, *args, **kwargs):
        if path == transcript:
            reads.append(path)
            if len(reads) >= 2:
                raise error(DIAGNOSTIC)
        return real_open(path, *args, **kwargs)

    with patch.object(Path, "home", return_value=home), patch.object(Path, "open", fail_summary):
        unavailable = antigravity_usage_snapshot(tmp_path, configured_model="synthetic-model")
    assert len(reads) == 2
    current = unavailable["current_conversation"]
    assert current["available"] is False
    assert current["conversation_id"] == "synthetic-conversation"
    with patch.object(AgentSupervisor, "_monitor_loop", return_value=None):
        app = create_app(tmp_path)
    supervisor = app.state.supervisor
    supervisor.runtime["lanes"]["antigravity"]["workspace"] = str(tmp_path)
    model = supervisor.config["lanes"]["antigravity"]["model"]
    key = f"antigravity_stats:{tmp_path}:None:{model}"
    supervisor._telemetry_cache.update({
        "codex_usage": (time.monotonic(), {"available": False}),
        "processes": (time.monotonic(), []),
        "gpu": (time.monotonic(), {"available": False}),
        "ollama_ps": (time.monotonic(), {"available": False}),
        key: (time.monotonic(), unavailable),
    })
    with TestClient(app) as client, patch.object(supervisor, "start") as start:
        response = client.get("/api/state")
        assert response.status_code == 200
        assert DIAGNOSTIC not in response.text
        current = response.json()["lanes"]["antigravity"]["usage"]["telemetry"]["current_conversation"]
        assert current["available"] is False
        assert "refresh" in current["error"].lower()
        with patch.object(Path, "home", return_value=home):
            supervisor._refresh_telemetry_async(
                key, lambda: antigravity_usage_snapshot(tmp_path, configured_model="synthetic-model"))
        response = client.get("/api/state")
        current = response.json()["lanes"]["antigravity"]["usage"]["telemetry"]["current_conversation"]
        assert current["available"] is True
        assert current["conversation_id"] == "synthetic-conversation"
        assert "error" not in current
        assert current["input_tokens"] == tokens
        assert current["output_tokens"] == 3
        start.assert_not_called()


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_codex_rollout_read_diagnostics_are_safe_through_http_and_recover(tmp_path, error):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    home = tmp_path / "synthetic-home"
    rollout = home / ".codex/sessions/rollout-fixture.jsonl"
    rollout.parent.mkdir(parents=True)
    session_id = "synthetic-session"
    records = [
        {"type": "session_meta", "payload": {"id": session_id, "cwd": str(tmp_path)}},
        {"type": "turn_context", "payload": {"cwd": str(tmp_path), "model": "synthetic-model"}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 12, "output_tokens": 3, "total_tokens": 15},
        }}},
    ]
    rollout.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    real_open = Path.open
    reads = []

    def fail_summary(path, *args, **kwargs):
        if path == rollout:
            reads.append(path)
            if len(reads) >= 2:
                raise error(DIAGNOSTIC)
        return real_open(path, *args, **kwargs)

    with patch.object(Path, "home", return_value=home), patch.object(Path, "open", fail_summary):
        unavailable = codex_usage_snapshot(tmp_path, configured_model="synthetic-model")
    assert len(reads) == 2
    summary = unavailable["current_session"]
    assert summary["available"] is False
    assert summary["session_id"] == session_id
    assert summary["model"] == "synthetic-model"
    with patch.object(AgentSupervisor, "_monitor_loop", return_value=None):
        app = create_app(tmp_path)
    supervisor = app.state.supervisor
    supervisor.runtime["lanes"]["codex"]["workspace"] = str(tmp_path)
    model = supervisor.config["lanes"]["codex"]["model"]
    key = f"codex_stats:{tmp_path}:None:{model}"
    supervisor._telemetry_cache.update({
        "codex_usage": (time.monotonic(), {"available": False}),
        "processes": (time.monotonic(), []),
        "gpu": (time.monotonic(), {"available": False}),
        "ollama_ps": (time.monotonic(), {"available": False}),
        key: (time.monotonic(), unavailable),
    })
    with TestClient(app) as client, patch.object(supervisor, "start") as start:
        response = client.get("/api/state")
        assert response.status_code == 200
        assert DIAGNOSTIC not in response.text
        current = response.json()["lanes"]["codex"]["usage"]["telemetry"]["current_session"]
        assert current["error"] == CODEX_ERROR
        with patch.object(Path, "home", return_value=home):
            supervisor._refresh_telemetry_async(
                key, lambda: codex_usage_snapshot(tmp_path, configured_model="synthetic-model"))
        response = client.get("/api/state")
        current = response.json()["lanes"]["codex"]["usage"]["telemetry"]["current_session"]
        assert current["available"] is True
        assert current["session_id"] == session_id
        assert "error" not in current
        assert current["session"]["input_tokens"] == 12
        start.assert_not_called()


def codex_process(result):
    messages = [{"id": 1, "result": {}}, {"id": 2, **result}]
    return SimpleNamespace(
        stdin=io.StringIO(),
        stdout=io.StringIO("".join(json.dumps(x) + "\n" for x in messages)),
        stderr=io.StringIO(), terminate=Mock(), wait=Mock(), kill=Mock(),
    )


@pytest.mark.parametrize("error", [OSError, PermissionError, FileNotFoundError])
def test_codex_start_failure_returns_safe_unavailable_http_state(tmp_path, error):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    exe = tmp_path / "synthetic-codex.exe"
    exe.write_text("synthetic fixture", encoding="utf-8")
    with patch.object(AgentSupervisor, "_monitor_loop", return_value=None):
        app = create_app(tmp_path)
    supervisor = app.state.supervisor
    supervisor._telemetry_cache.update({
        "processes": (time.monotonic(), []),
        "gpu": (time.monotonic(), {"available": False}),
        "ollama_ps": (time.monotonic(), {"available": False, "models": []}),
    })
    launch = Mock(side_effect=error(DIAGNOSTIC))
    with patch("tools.agent_dashboard.observability._native_codex_exe", return_value=exe), \
         patch("tools.agent_dashboard.observability.subprocess",
               SimpleNamespace(Popen=launch, PIPE=subprocess.PIPE)), TestClient(app) as client:
        response = client.get("/api/state")
    assert response.status_code == 200
    assert DIAGNOSTIC not in response.text
    assert response.json()["lanes"]["codex"]["usage"] == {"available": False, "error": CODEX_ERROR}
    launch.assert_called_once()


@pytest.mark.parametrize("result", [
    {"result": {"rateLimits": {"primary": {"usedPercent": DIAGNOSTIC}}}},
    {"error": {"message": DIAGNOSTIC, "data": {"trace": DIAGNOSTIC}}},
    {"result": {"rateLimits": {"secondary": {"usedPercent": DIAGNOSTIC}}}},
])
def test_codex_diagnostics_are_safe_through_http_and_recover(tmp_path, result):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    exe = tmp_path / "synthetic-codex.exe"
    exe.write_text("synthetic fixture", encoding="utf-8")
    failed = codex_process(result)
    healthy = codex_process({"result": {"rateLimits": {
        "primary": {"usedPercent": 0, "windowDurationMins": 300},
        "secondary": {"usedPercent": 25}, "planType": "synthetic",
    }}})
    launch = Mock(side_effect=[failed, healthy])
    with patch("tools.agent_dashboard.observability._native_codex_exe", return_value=exe), \
         patch("tools.agent_dashboard.observability.subprocess",
               SimpleNamespace(Popen=launch, PIPE=subprocess.PIPE, run=subprocess.run)):
        unavailable = read_codex_rate_limits(timeout=1)
        assert unavailable == {"available": False, "error": CODEX_ERROR}
        with patch.object(AgentSupervisor, "_monitor_loop", return_value=None):
            app = create_app(tmp_path)
        supervisor = app.state.supervisor
        supervisor._telemetry_cache.update({
            "codex_usage": (time.monotonic(), unavailable),
            "processes": (time.monotonic(), []),
            "gpu": (time.monotonic(), {"available": False}),
            "ollama_ps": (time.monotonic(), {"available": False, "models": []}),
        })
        with TestClient(app) as client, patch.object(supervisor, "start") as start:
            response = client.get("/api/state")
            assert response.status_code == 200
            assert DIAGNOSTIC not in response.text
            assert response.json()["lanes"]["codex"]["usage"] == unavailable
            # Use the actual refresh/cache path; zero usage must be available.
            supervisor._refresh_telemetry_async("codex_usage", read_codex_rate_limits)
            response = client.get("/api/state")
            usage = response.json()["lanes"]["codex"]["usage"]
            assert usage["available"] is True
            assert usage["used_percent"] == 0
            assert usage["remaining_percent"] == 100
            assert usage["secondary_remaining_percent"] == 75
            assert "error" not in usage
            start.assert_not_called()
        assert launch.call_count == 2
    failed.terminate.assert_called_once()
    healthy.terminate.assert_called_once()
    assert failed.stdout.closed and healthy.stdout.closed


@pytest.mark.parametrize("selected_provider", ["ollama", "fixture-provider", None])
def test_opencode_model_totals_use_observed_provider_without_cross_provider_mixing(tmp_path, selected_provider):
    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    now = int(time.time() * 1000)
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE session (id TEXT, title TEXT, time_created INT, time_updated INT, directory TEXT);
            CREATE TABLE message (session_id TEXT, time_created INT, data TEXT);
            CREATE TABLE part (session_id TEXT, data TEXT);
        """)
        for sid, directory, updated in (
            ("current", tmp_path.as_posix(), now),
            ("history", (tmp_path / "other-fixture").as_posix(), now - 100),
            ("old", (tmp_path / "older-fixture").as_posix(), now - 100_000_000),
        ):
            con.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)",
                        (sid, "synthetic", updated - 2000, updated, directory))

        def add(sid, provider, model, tokens, created):
            payload = {"role": "assistant", "modelID": model,
                       "tokens": {"input": tokens, "output": 1},
                       "time": {"created": created, "completed": created + 1}}
            if provider is not None:
                payload["providerID"] = provider
            con.execute("INSERT INTO message VALUES (?, ?, ?)",
                        (sid, created, json.dumps(payload)))

        add("current", selected_provider, "same-model", 12, now - 10)
        add("history", "ollama", "same-model", 100, now - 100)
        add("history", "fixture-provider", "same-model", 200, now - 100)
        add("history", "fixture-provider", "different-model", 800, now - 100)
        add("old", "fixture-provider", "same-model", 30, now - 100_000_000)

    with patch("tools.agent_dashboard.observability.Path.home", return_value=tmp_path):
        result = opencode_usage_snapshot(tmp_path)

    assert result["available"] is True
    assert result["current_session"]["input_tokens"] == 12
    assert result["current_session"]["provider_id"] == selected_provider
    assert result["worktree"]["input_tokens"] == 12
    expected = {"ollama": (112, 112, 2, 2),
                "fixture-provider": (242, 212, 3, 2),
                None: (0, 0, 0, 0)}[selected_provider]
    assert result["model_all_time"]["input_tokens"] == expected[0]
    assert result["model_24h"]["input_tokens"] == expected[1]
    assert result["model_all_time"]["session_count"] == expected[2]
    assert result["model_24h"]["session_count"] == expected[3]


@pytest.mark.parametrize("reverse_insert", [False, True])
@pytest.mark.parametrize("provider,model", [
    (None, "model-b"), ("provider-b", None), (None, None),
    ("", "model-b"), ("provider-b", ""), ("provider-b", "model-b"),
])
def test_opencode_latest_identity_is_one_observation_in_timestamp_order(
        tmp_path, reverse_insert, provider, model):
    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    now = int(time.time() * 1000)
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE session (id TEXT, title TEXT, time_created INT, time_updated INT, directory TEXT);
            CREATE TABLE message (session_id TEXT, time_created INT, data TEXT);
            CREATE TABLE part (session_id TEXT, data TEXT);
        """)
        for sid, directory, updated in (
            ("current", tmp_path.as_posix(), now),
            ("history", (tmp_path / "other").as_posix(), now - 100),
            ("old", (tmp_path / "older").as_posix(), now - 100_000_000),
        ):
            con.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)",
                        (sid, "synthetic", updated - 2000, updated, directory))

        def add(sid, observed_provider, observed_model, tokens, created, role="assistant"):
            payload = {"role": role, "tokens": {"input": tokens, "output": 1},
                       "time": {"created": created, "completed": created + 1}}
            if observed_provider is not None:
                payload["providerID"] = observed_provider
            if observed_model is not None:
                payload["modelID"] = observed_model
            con.execute("INSERT INTO message VALUES (?, ?, ?)",
                        (sid, created, json.dumps(payload)))

        observations = [
            ("current", "provider-a", "model-a", 10, now - 20),
            ("current", provider, model, 20, now - 10),
        ]
        for observation in reversed(observations) if reverse_insert else observations:
            add(*observation)
        # Each possible mixed/stale pair has unrelated history, so an incorrect
        # identity cannot accidentally pass with a zero model total.
        for historical_provider, historical_model, tokens in (
            ("provider-b", "model-b", 100), ("provider-a", "model-b", 200),
            ("provider-b", "model-a", 300), ("provider-a", "model-a", 400),
        ):
            add("history", historical_provider, historical_model, tokens, now - 100)
        add("old", "provider-b", "model-b", 30, now - 100_000_000)
        add("current", "unrelated", "user-model", 900, now, role="user")

    with patch("tools.agent_dashboard.observability.Path.home", return_value=tmp_path):
        result = opencode_usage_snapshot(tmp_path)

    assert result["available"] is True
    current = result["current_session"]
    assert (current["provider_id"], current["model_id"]) == (provider or None, model or None)
    assert current["input_tokens"] == result["worktree"]["input_tokens"] == 30
    complete = bool(provider and model)
    assert result["model_all_time"]["input_tokens"] == (150 if complete else 0)
    assert result["model_24h"]["input_tokens"] == (120 if complete else 0)
    assert result["model_all_time"]["session_count"] == (3 if complete else 0)
    assert result["model_24h"]["session_count"] == (2 if complete else 0)


@pytest.mark.parametrize("reverse_insert", [False, True])
@pytest.mark.parametrize("conflicting", [False, True])
def test_opencode_tied_observation_identity_is_conservative_and_order_independent(
        tmp_path, reverse_insert, conflicting):
    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    now = int(time.time() * 1000)
    first = ("provider-a", "model-a")
    second = ("provider-b", "model-b") if conflicting else first
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE session (id TEXT, title TEXT, time_created INT, time_updated INT, directory TEXT);
            CREATE TABLE message (session_id TEXT, time_created INT, data TEXT);
            CREATE TABLE part (session_id TEXT, data TEXT);
        """)
        con.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)",
                    ("current", "synthetic", now - 2000, now, tmp_path.as_posix()))
        rows = [("current", *first, 10), ("current", *second, 20)]
        for sid, provider, model, tokens in reversed(rows) if reverse_insert else rows:
            con.execute("INSERT INTO message VALUES (?, ?, ?)", (sid, now - 10,
                        json.dumps({"role": "assistant", "providerID": provider,
                                    "modelID": model, "tokens": {"input": tokens}})))
        con.execute("INSERT INTO message VALUES (?, ?, ?)", ("history", now - 100,
                    json.dumps({"role": "assistant", "providerID": first[0],
                                "modelID": first[1], "tokens": {"input": 100}})))

    with patch("tools.agent_dashboard.observability.Path.home", return_value=tmp_path):
        result = opencode_usage_snapshot(tmp_path)

    assert result["available"] is True
    current = result["current_session"]
    assert (current["provider_id"], current["model_id"]) == ((None, None) if conflicting else first)
    assert current["input_tokens"] == result["worktree"]["input_tokens"] == 30
    for period in ("model_all_time", "model_24h"):
        assert result[period]["input_tokens"] == (0 if conflicting else 130)
        assert result[period]["session_count"] == (0 if conflicting else 2)


def test_opencode_database_diagnostics_are_safe_and_recover(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    db = tmp_path / ".local/share/opencode/opencode.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE session (id TEXT, title TEXT, time_created INT, time_updated INT, directory TEXT);
            CREATE TABLE message (session_id TEXT, time_created INT, data TEXT);
            CREATE TABLE part (session_id TEXT, data TEXT);
        """)
        con.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)",
                    ("s1", "fixture", 1000, 2000, tmp_path.as_posix()))
        con.execute("INSERT INTO message VALUES (?, ?, ?)", ("s1", 1000,
                    json.dumps({"role": "assistant", "tokens": {"input": DIAGNOSTIC}})))
    with patch("tools.agent_dashboard.observability.Path.home", return_value=tmp_path):
        unavailable = opencode_usage_snapshot(tmp_path)
        assert unavailable == {"available": False, "error": OPENCODE_ERROR}
    with patch.object(AgentSupervisor, "_monitor_loop", return_value=None):
        app = create_app(tmp_path)
    supervisor = app.state.supervisor
    supervisor.runtime["lanes"]["ollama"]["workspace"] = str(tmp_path)
    supervisor._telemetry_cache.update({
        "codex_usage": (time.monotonic(), {"available": False}),
        "processes": (time.monotonic(), []),
        "gpu": (time.monotonic(), {"available": False}),
        "ollama_ps": (time.monotonic(), {"available": False, "models": []}),
        f"opencode_usage:{tmp_path}": (time.monotonic(), unavailable),
    })
    with TestClient(app) as client:
        response = client.get("/api/state")
        assert response.status_code == 200
        assert DIAGNOSTIC not in response.text
        assert response.json()["lanes"]["ollama"]["usage"]["error"] == OPENCODE_ERROR
    with patch("tools.agent_dashboard.observability.Path.home", return_value=tmp_path):
        with sqlite3.connect(db) as con:
            con.execute("DELETE FROM message")
        recovered = opencode_usage_snapshot(tmp_path)
    assert recovered["available"] is True
    assert recovered["session_count"] == 1
    assert recovered["current_session"]["input_tokens"] == 0
    assert "error" not in recovered
