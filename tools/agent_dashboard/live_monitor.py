"""Non-invasive telemetry for a live MJobs checkout.

This monitor NEVER creates an AgentSupervisor, task, branch, worktree, lock,
GitHub mutation, agent process, or background model call. Subprocesses are
short read-only Git/GPU queries. Coordination and session records are read
directly without initialization or model/runtime calls.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any

from .observability import windows_gpu_snapshot


LANES = ("codex", "antigravity", "ollama")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _run(args: list[str], *, cwd: Path, timeout: float = 5) -> str:
    try:
        result = subprocess.run(
            args, cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=NO_WINDOW,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _parse_json(text: str) -> dict[str, Any]:
    try:
        result = json.loads(text)
        return result if isinstance(result, dict) else {}
    except (ValueError, TypeError):
        return {}


def _compact_path(path: Path | str) -> str:
    return str(path).replace("\\", "/").lower().rstrip("/")


def _commit_classification(paths: list[str]) -> str:
    if not paths:
        return "OTHER"
    has_product = has_tests = has_ops = has_docs = False
    for path in paths:
        p = path.replace("\\", "/").lower()
        if (p.startswith(("tests/", "test-tmp/"))
                or re.search(r"(\.test\.|_test\.|\.spec\.)", p)
                or p.startswith("tools/verification/")):
            has_tests = True
        elif p.startswith(("apps/", "services/", "packages/", "workers/", "migrations/", "cli/")):
            has_product = True
        elif p.startswith(("tools/", "infra/", "bootstrap-tools/")):
            has_ops = True
        elif p.startswith(("docs/", "planning/", "prompts/", ".agents/")) or p.endswith((".md", ".json", ".jsonl")):
            has_docs = True
        else:
            has_ops = True
    if has_product:
        return "PRODUCT"
    if has_ops:
        return "OPERATIONS"
    if has_tests:
        return "TEST"
    if has_docs:
        return "BOOKKEEPING"
    return "OTHER"


def _recent_commits(log: str) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in log.splitlines():
        if line.startswith("__MJ__"):
            if current:
                current["category"] = _commit_classification(current.pop("paths"))
                records.append(current)
            cells = line[6:].split("\x1f", 2)
            if len(cells) != 3:
                current = None
                continue
            current = {"sha": cells[0][:12], "timestamp": cells[1],
                       "subject": cells[2][:180], "paths": []}
        elif current and line and not line.startswith(" "):
            current["paths"].append(line.strip())
    if current:
        current["category"] = _commit_classification(current.pop("paths"))
        records.append(current)
    return records[:30]


def _tail_event(path: Path, marker: bytes, *, cap: int = 800_000) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            length = handle.seek(0, os.SEEK_END)
            start = max(0, length - cap)
            handle.seek(start, os.SEEK_SET)
            # Pin this read to the measured extent even if the live file grows.
            tail = handle.read(min(cap, length - start)).splitlines()
        for raw in reversed(tail):
            if marker not in raw:
                continue
            try:
                obj = json.loads(raw)
                if _mapping(obj).get("type") == "event_msg" and _mapping(obj.get("payload")).get("type") == "token_count":
                    return obj
            except (TypeError, ValueError):
                continue
    except (OSError, PermissionError):
        return {}
    return {}


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any, limit: int = 180) -> str | None:
    return value[:limit] if isinstance(value, str) else None


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _read_json_file(path: Path, cap: int = 262_144) -> dict[str, Any]:
    try:
        with path.open("rb") as stream:
            data = stream.read(cap + 1)
        return _parse_json(data.decode("utf8")) if len(data) <= cap else {}
    except (OSError, UnicodeError):
        return {}


def _read_session_identity(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            raw = handle.readline(65_537)
            if len(raw) > 65_536:
                return {}
            first = _parse_json(raw.decode("utf-8", "replace"))
            if first.get("type") != "session_meta":
                return {}
            pay = _mapping(first.get("payload"))
            source = _mapping(pay.get("source"))
            subagent = _mapping(source.get("subagent"))
            model = effort = "unknown"
            for _ in range(100):
                raw = handle.readline(65_537)
                if not raw or len(raw) > 65_536:
                    break
                ctx = _parse_json(raw.decode("utf-8", "replace"))
                if ctx.get("type") == "turn_context":
                    context = _mapping(ctx.get("payload"))
                    model = _text(context.get("model")) or model
                    effort = _text(context.get("effort"), 60) or effort
                    break
        return {
            "role": "child" if subagent else "root",
            "id": _text(pay.get("id")) or "",
            "cwd": _text(pay.get("cwd"), 8192) or "",
            "model": model,
            "effort": effort,
            "started_at": _text(first.get("timestamp"), 60),
            "parent_id": _mapping(subagent.get("thread_spawn")).get("parent_thread_id"),
        }
    except (OSError, UnicodeError, TypeError, ValueError):
        return {}


def _time_age(timestamp: str | None) -> float | None:
    if not isinstance(timestamp, str) or not timestamp:
        return None
    try:
        started = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        return max(0.0, (datetime.now(timezone.utc) - started).total_seconds())
    except (ValueError, TypeError):
        return None


class LiveWorkspaceMonitor:
    """No writes, threads that spawn work, process control, or GitHub actions."""

    def __init__(self, root: Path, *, session_root: Path | None = None):
        self.root = root.resolve()
        self.session_root = (session_root if session_root is not None else Path.home() / ".codex" / "sessions").resolve()
        if not (self.root / "AGENTS.md").is_file():
            raise ValueError(f"Not an MJobs repository root: {self.root}")
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.RLock()
        self._known_sessions: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}

    def _cached(self, key: str, ttl: float, fn):
        now = time.monotonic()
        with self._lock:
            present = self._cache.get(key)
            if present is not None and now - present[0] < ttl:
                return present[1]
        value = fn()
        with self._lock:
            self._cache[key] = (time.monotonic(), value)
        return value

    def _git(self, *args: str) -> str:
        return _run(["git", "--no-optional-locks", "-C", str(self.root), *args], cwd=self.root, timeout=8)

    def _git_state(self) -> dict[str, Any]:
        head = self._git("rev-parse", "HEAD")
        origin = self._git("rev-parse", "origin/main")
        ahead = self._git("rev-list", "--count", "origin/main..HEAD")
        behind = self._git("rev-list", "--count", "HEAD..origin/main")
        lines = self._git("status", "--porcelain=v1", "--untracked-files=normal").splitlines()
        trees = self._git("worktree", "list", "--porcelain")
        worktrees = [line.split(" ", 1)[1] for line in trees.splitlines() if line.startswith("worktree ")]
        commits = _recent_commits(self._git("log", "-30", "--format=__MJ__%H%x1f%cI%x1f%s", "--name-only"))
        return {
            "branch": self._git("branch", "--show-current"),
            "head": head,
            "origin_main": origin,
            "ahead": int(ahead) if ahead.isdecimal() else None,
            "behind": int(behind) if behind.isdecimal() else None,
            "dirty": lines[:40],
            "dirty_count": len(lines),
            "worktrees": worktrees[:30],
            "worktree_count": len(worktrees),
            "commits": commits,
            "categories": dict(Counter(c["category"] for c in commits)),
        }

    def _coordination(self) -> dict[str, Any]:
        common = self._git("rev-parse", "--git-common-dir")
        if not common:
            return {"claims": {}, "lock": None}
        common_path = Path(common)
        if not common_path.is_absolute():
            common_path = (self.root / common_path).resolve()
        bus_path = common_path / "mjobs-coordination"
        bus = _read_json_file(bus_path / "claims.json")
        raw_claims = _mapping(bus.get("claims"))
        # Metadata only. Claim prompts, arbitrary extra fields and raw session text
        # are never part of this observer response.
        claims = {
            str(key)[:100]: {field: value[field] for field in
                            ("lane", "issue", "status", "branch", "head")
                            if field in value and isinstance(value[field], (str, int, type(None)))}
            for key, value in list(raw_claims.items())[:100] if isinstance(value, dict)
        }
        owner = _read_json_file(bus_path / "integration.lock" / "owner.json")
        lock = {key: owner[key] for key in
                ("lane", "pid", "acquired_at", "main_sha", "status")
                if key in owner and isinstance(owner[key], (str, int, type(None)))}
        return {"claims": claims, "lock": lock or None}

    def _codex_sessions(self) -> dict[str, Any]:
        home = self.session_root
        now = datetime.now()
        files: list[Path] = []
        for day in range(3):
            date = now - timedelta(days=day)
            folder = home / f"{date.year:04d}" / f"{date.month:02d}" / f"{date.day:02d}"
            if folder.exists():
                files.extend(folder.glob("*.jsonl"))
        # Look back a few more days for a long-running root still receiving events.
        if not files:
            for folder in sorted(home.glob("*/*/*"), reverse=True)[:6]:
                if folder.is_dir():
                    files.extend(folder.glob("*.jsonl"))
        target = _compact_path(self.root)
        roots: list[tuple[Path, dict[str, Any], int]] = []
        children = 0
        for f in files[-700:]:
            try:
                if not f.resolve().is_relative_to(home):
                    continue
                stat = f.stat()
                signature = (stat.st_size, stat.st_mtime_ns)
                key = str(f)
                cached = self._known_sessions.get(key)
                if cached is not None and cached[0] == signature:
                    identity = cached[1]
                else:
                    identity = _read_session_identity(f)
                    self._known_sessions[key] = (signature, identity)
                cwd = _compact_path(identity.get("cwd") or "")
                if cwd != target and not cwd.startswith(target + "/.worktrees/"):
                    continue
                if identity.get("role") == "child":
                    children += 1
                elif identity.get("role") == "root":
                    roots.append((f, identity, stat.st_mtime_ns))
            except (OSError, TypeError):
                continue
        valid_keys = {str(path) for path in files[-700:]}
        self._known_sessions = {key: value for key, value in self._known_sessions.items() if key in valid_keys}
        if not roots:
            return {"available": False, "model": None, "recent_activity": False,
                    "child_session_records": children, "message": "No indexed Codex root session in recent dates"}
        # Last modified time is only a discovery hint; actual activity comes from token event timestamps.
        roots.sort(key=lambda r: r[2], reverse=True)
        selected: list[dict[str, Any]] = []
        for f, identity, _ in roots[:5]:
            token = _tail_event(f, b'"token_count"')
            payload = _mapping(token.get("payload"))
            info = _mapping(payload.get("info"))
            totals = _mapping(info.get("total_token_usage"))
            rate = _mapping(payload.get("rate_limits"))
            primary = _mapping(rate.get("primary"))
            used = primary.get("used_percent")
            if isinstance(used, bool) or not isinstance(used, (int, float)) or not 0 <= used <= 100:
                used = None
            window = primary.get("window_minutes")
            if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
                window = None
            age = _time_age(token.get("timestamp"))
            selected.append({
                "id": identity.get("id"),
                "model": identity.get("model"),
                "effort": identity.get("effort"),
                "started_at": identity.get("started_at"),
                "last_token_at": _text(token.get("timestamp"), 60),
                "last_token_age_seconds": round(age) if age is not None else None,
                "recent_activity": age is not None and age <= 180,
                "total_tokens": _count(totals.get("total_tokens")),
                "cached_input_tokens": _count(totals.get("cached_input_tokens")),
                "output_tokens": _count(totals.get("output_tokens")),
                "recorded_used_percent": used,
                "window_minutes": window,
                "weekly_used_percent": used if window == 10080 else None,
                "source_file": f.name,
            })
        latest = min(selected, key=lambda obj: obj.get("last_token_age_seconds") if obj.get("last_token_age_seconds") is not None else float("inf"))
        return {
            "available": True,
            **latest,
            "root_session_count": len(roots),
            "child_session_records": children,
            "message": "Recent activity = token event within 3 minutes, not proof of a live operating-system PID.",
        }

    def snapshot(self) -> dict[str, Any]:
        git = self._cached("git", 7.0, self._git_state)
        coord = self._cached("coordination", 8.0, self._coordination)
        codex = self._cached("sessions", 11.0, self._codex_sessions)
        gpu = self._cached("gpu", 25.0, windows_gpu_snapshot)
        monitored = bool(codex.get("recent_activity"))
        used = codex.get("recorded_used_percent")
        valid_used = isinstance(used, (int, float)) and not isinstance(used, bool) and 0 <= used <= 100
        codex_lane = {
            "config": {"model": codex.get("model") or "unknown",
                       "reasoning": codex.get("effort") or "unknown", "runner": "codex",
                       "auto_continue": False, "launch_mode": "headless"},
            "runtime": {"pid": None, "status": "RECENT_ACTIVITY" if monitored else "NOT_SUPERVISED",
                        "workspace": str(self.root), "last_reason": "Observed from Codex rollout files, not launched by this dashboard."},
            "activity": {"state": "RECENT" if monitored else "UNVERIFIED",
                         "last_activity_seconds": codex.get("last_token_age_seconds"),
                         "observed_gpu_percent": None, "process_tree": [], "session_id": codex.get("id"),
                         "visibility_note": codex.get("message")},
            "usage": {"available": valid_used,
                      "remaining_percent": 100 - used if valid_used else None,
                      "used_percent": used if valid_used else None,
                      "window_minutes": codex.get("window_minutes"),
                      "message": "Last recorded account percentage (may be stale)."},
            "command": [], "log_tail": "",
        }
        other = lambda runner: {
            "config": {"runner": runner, "model": "not inspected", "reasoning": None,
                       "auto_continue": False, "launch_mode": "headless"},
            "runtime": {"pid": None, "status": "NOT_SUPERVISED", "last_reason": "Monitor-only view; no agent process managed."},
            "activity": {"state": "UNVERIFIED", "last_activity_seconds": None,
                         "observed_gpu_percent": None, "process_tree": []},
            "usage": {"available": False, "message": "Unmanaged agent usage is not verified here."},
            "command": [], "log_tail": "",
        }
        return {
            "time": _utc_now(),
            "monitor_only": True,
            "monitor": {"root": str(self.root), "codex": codex, "recent_commits": git["commits"],
                        "categories": git["categories"], "git_ahead": git["ahead"],
                        "git_behind": git["behind"],
                        "safety": "Read-only. Does not start or stop AI agents."},
            "lanes": {"codex": codex_lane, "antigravity": other("agy"),
                      "ollama": other("opencode")},
            "git": git, "coordination": coord,
            "system": {"gpu": gpu, "local_ai": {"available": False, "models": [],
                                               "message": "Local inference not queried in monitor-only mode."}},
        }
