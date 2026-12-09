"""Observe MJobs in a separately installed Orchestrator desktop profile."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3

import httpx

from .published_acceptance import CANONICAL_ORIGIN


PROFILE_SETTINGS = Path("MJobs/MissionControl/orchestrator-profile.json")
GROUPS = {
    "working": {"Working", "Fixing CI failures", "Addressing comments"},
    "reviewing": {"Reviewing", "Retrying review"},
    "awaiting_review": {"Awaiting review", "Review scheduled"},
    "needs_attention": {"Blocked", "Needs input", "Interrupted", "CI failing", "Merge conflicts",
                        "Review failed", "Waiting on base PR", "Changes requested"},
    "idle": {"Idle"},
    "finished": {"Exited", "Terminated", "Merged", "Closed without merge"},
}
STATUS_GROUP = {label: group for group, labels in GROUPS.items() for label in labels}


def _small_json(path: Path) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(4097)
    if len(raw) > 4096:
        raise ValueError("Profile record too large")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Profile record must be an object")
    return result


def _get(client: httpx.Client, path: str, **query: str | int) -> dict:
    with client.stream("GET", path, params=query) as response:
        response.raise_for_status()
        raw = bytearray()
        for chunk in response.iter_bytes():
            raw.extend(chunk)
            if len(raw) > 4_000_000:
                raise ValueError("Orchestrator response too large")
    result = json.loads(raw)
    if not isinstance(result, dict):
        raise ValueError("Invalid Orchestrator response")
    return result


def _project_ids(database: Path) -> set[str]:
    # The native project-list summary omits Git origin. Read only IDs and origins
    # so a different project with the same display name cannot be counted.
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        conn.execute("PRAGMA query_only=ON")
        rows = conn.execute("SELECT id, repo_origin_url FROM projects WHERE archived_at IS NULL OR archived_at = ''")
        return {project_id for project_id, origin in rows
                if isinstance(project_id, str) and isinstance(origin, str) and CANONICAL_ORIGIN.fullmatch(origin)}


def _session_counts(client: httpx.Client, projects: set[str]) -> tuple[dict, bool]:
    counts = Counter({name: 0 for name in (*GROUPS, "other")})
    session_ids: set[str] = set()
    complete = True
    for project in sorted(projects):
        cursor = ""
        for _ in range(5):
            page = _get(client, "/api/v1/sessions", project=project, limit=100, cursor=cursor)
            sessions = page["sessions"]
            if not isinstance(sessions, list):
                raise ValueError("Invalid session page")
            for session in sessions:
                if not isinstance(session, dict) or session.get("projectId") != project:
                    raise ValueError("Session project identity does not match")
                sid = session["id"]
                if not isinstance(sid, str) or not sid:
                    raise ValueError("Invalid session identity")
                if sid in session_ids:
                    complete = False
                    continue
                session_ids.add(sid)
                status = session.get("displayStatus") if session.get("statusReadiness") == "ready" else None
                counts[STATUS_GROUP.get(status, "other")] += 1
            next_cursor = page.get("nextCursor")
            if not next_cursor:
                break
            if not isinstance(next_cursor, str) or len(next_cursor) > 2048 or next_cursor == cursor:
                raise ValueError("Invalid session pagination")
            cursor = next_cursor
        else:
            complete = False
    return dict(counts), complete


def read_orchestrator_profile(settings: Path | None = None, *,
                              transport: httpx.BaseTransport | None = None) -> dict:
    if settings is None:
        local = os.environ.get("LOCALAPPDATA")
        settings = Path(local) / PROFILE_SETTINGS if local else None
    if settings is None or not settings.is_file():
        return {"state": "not_linked"}
    observed = datetime.now(timezone.utc).isoformat()
    details: dict = {"observed_at": observed}
    try:
        config = _small_json(settings)
        root = Path(config["root"])
        port = config["port"]
        version = config["version"]
        if (config.get("schema_version") != 1 or not root.is_absolute() or root.resolve(strict=True) != root
                or type(port) is not int or not 1024 <= port <= 65535
                or not isinstance(version, str) or not re.fullmatch(r"[0-9.]+-nightly\.[0-9]{12}", version)):
            raise ValueError("Invalid profile settings")
        details["version"] = version
        data = root / "profile" / "data"
        daemon = root / "app" / "resources" / "daemon" / "ao.exe"
        database = data / "ao.db"
        runfile = root / "profile" / "running.json"
        if any(path.resolve() != path for path in (data, daemon, database, runfile)):
            raise ValueError("Profile paths must belong to their isolated installation")
        if not runfile.is_file():
            return {**details, "state": "closed"}
        run = _small_json(runfile)
        pid = run["pid"]
        if type(pid) is not int or pid <= 0 or run.get("port") != port or run.get("owner") != "app":
            raise ValueError("Invalid Orchestrator run identity")
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=2, trust_env=False,
                          follow_redirects=False, transport=transport) as client:
            try:
                health = _get(client, "/healthz")
            except httpx.ConnectError:
                return {**details, "state": "closed"}
            if (health.get("status") != "ok" or health.get("service") != "agent-orchestrator-daemon"
                    or health.get("pid") != pid or Path(health["workingDirectory"]).resolve() != data
                    or Path(health["executablePath"]).resolve() != daemon):
                raise ValueError("The listening daemon does not match the isolated profile")
            projects = _project_ids(database)
            counts, complete = _session_counts(client, projects)
            return {**details, "state": "observing" if projects else "unconfigured", "project_count": len(projects),
                    "session_count": sum(counts.values()), "counts": counts, "complete": complete}
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, sqlite3.Error, httpx.HTTPError):
        return {**details, "state": "unavailable"}
