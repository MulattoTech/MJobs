"""Opt-in SQLite write-attempt diagnostics for explicitly supplied engines.

These events do not prove lock ownership or durable commit. SQL values, raw SQL,
connection URLs and thread names never enter the public snapshot. Importing this
module installs no hooks; callers must enter the observer context explicitly.
"""
from collections import deque
import re
import threading
import time

from sqlalchemy import event


class SQLiteWriteObserver:
    _WRITE = re.compile(
        r'^\s*(INSERT(?:\s+OR\s+\w+)?\s+INTO|UPDATE|DELETE\s+FROM|REPLACE\s+INTO)'
        r'\s+["\x60\[]?([A-Za-z_][A-Za-z0-9_]*)', re.IGNORECASE)

    def __init__(self, *engines, max_active=64, max_recent=16):
        if not engines or any(engine.dialect.name != "sqlite" for engine in engines):
            raise ValueError("Explicit SQLite engines are required")
        if not 1 <= max_active <= 256 or not 1 <= max_recent <= 64:
            raise ValueError("Diagnostic bounds are invalid")
        self.engines = tuple(dict.fromkeys(engines))
        self.max_active = max_active
        self._lock = threading.Lock()
        self._active = {}
        self._recent = deque(maxlen=max_recent)
        self._installed = []
        self._enabled = False
        self._used = False
        self._teardown_failures = 0
        self._failures = 0
        self._dropped = 0

    def _safe(self, callback, *args):
        if self._enabled:
            try:
                callback(*args)
            except Exception:
                # Diagnostic implementation/storage failures must not change a query.
                with self._lock:
                    self._failures += 1

    def __enter__(self):
        if self._used:
            raise ValueError("Observer context can only be entered once")
        self._used = True
        self._enabled = True
        for engine in self.engines:
            listeners = {
                "before_cursor_execute": lambda *args: self._safe(self._before, *args),
                "commit": lambda connection: self._safe(
                    self._finish, connection, "COMMIT_NOTIFICATION"),
                "rollback": lambda connection: self._safe(
                    self._finish, connection, "ROLLBACK_NOTIFICATION"),
            }
            try:
                for name, callback in listeners.items():
                    event.listen(engine, name, callback)
                    self._installed.append((engine, name, callback))
            except Exception:
                self._failures += 1
                self.__exit__(None, None, None)
                break
        return self

    def __exit__(self, _kind, _error, _traceback):
        self._enabled = False
        for engine, name, callback in reversed(self._installed):
            try:
                event.remove(engine, name, callback)
            except Exception:
                # Disabled callbacks cannot observe later operations. Report a
                # teardown failure honestly rather than masking a body exception.
                self._failures += 1
                self._teardown_failures += 1
        self._installed.clear()

    def _before(self, connection, _cursor, statement, _parameters, _context, _many):
        match = self._WRITE.match(statement)
        if match is None:
            return
        key = id(connection.connection.driver_connection)
        now = time.monotonic()
        operation = match[1].split()[0].upper()
        table = match[2]
        with self._lock:
            if key not in self._active:
                if len(self._active) >= self.max_active:
                    self._dropped += 1
                    return
                self._active[key] = {
                    "observed_at": now, "operation": operation, "tables": [],
                    "write_attempts": 0, "thread_id": threading.get_ident(),
                }
            record = self._active[key]
            if table not in record["tables"] and len(record["tables"]) < 4:
                record["tables"].append(table)
            record["write_attempts"] += 1

    def _finish(self, connection, notification):
        key = id(connection.connection.driver_connection)
        with self._lock:
            record = self._active.pop(key, None)
            if record is not None:
                self._recent.append(self._public(record, notification))

    @staticmethod
    def _public(record, notification):
        return {
            "notification": notification, "operation": record["operation"],
            "tables": list(record["tables"]), "write_attempts": record["write_attempts"],
            "thread_id": record["thread_id"],
            "elapsed_ms": round((time.monotonic() - record["observed_at"]) * 1000, 3),
        }

    def snapshot(self):
        with self._lock:
            return {
                "enabled": self._enabled,
                "teardown_complete": not self._enabled and not self._teardown_failures,
                "meaning": "Write attempts and transaction notifications; not lock or commit proof",
                "active_attempts": [
                    self._public(record, "WRITE_ATTEMPT") for record in self._active.values()
                ],
                "recent_notifications": [
                    {**record, "tables": list(record["tables"])} for record in self._recent
                ],
                "diagnostic_failures": self._failures, "dropped_attempts": self._dropped,
            }
