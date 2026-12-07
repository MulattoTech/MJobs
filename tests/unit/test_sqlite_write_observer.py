"""Owned SQLite checks for transparent, bounded, opt-in diagnostics."""
import json

import pytest
from sqlalchemy import create_engine, event, text

from tools.diagnostics.sqlite_write_observer import SQLiteWriteObserver


def test_attempts_and_notifications_preserve_queries_and_hide_values(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'owned.db').as_posix()}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE sample (value TEXT)")
        with SQLiteWriteObserver(engine) as observer:
            with engine.begin() as connection:
                assert connection.execute(text("INSERT INTO sample VALUES (:value)"),
                                          {"value": "SYNTHETIC_PRIVATE_VALUE"}).rowcount == 1
                state = observer.snapshot()
                assert state["active_attempts"][0]["notification"] == "WRITE_ATTEMPT"
                assert state["active_attempts"][0]["tables"] == ["sample"]
                assert "SYNTHETIC_PRIVATE_VALUE" not in json.dumps(state)
            assert observer.snapshot()["recent_notifications"][0]["notification"] == "COMMIT_NOTIFICATION"
        assert not observer.snapshot()["enabled"]
        with engine.connect() as connection:
            assert connection.exec_driver_sql("SELECT value FROM sample").scalar_one() == "SYNTHETIC_PRIVATE_VALUE"
    finally:
        engine.dispose()


def test_scoped_engine_and_exception_teardown_remove_exact_listeners(tmp_path):
    engines = [create_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
               for name in ("owned.db", "other.db")]
    for engine in engines:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE sample (value INTEGER)")
    original = RuntimeError("synthetic body failure")
    observer = SQLiteWriteObserver(engines[0])
    installed = []
    try:
        with pytest.raises(RuntimeError) as caught:
            with observer:
                installed = list(observer._installed)
                with engines[1].begin() as connection:
                    connection.exec_driver_sql("INSERT INTO sample VALUES (1)")
                assert observer.snapshot()["active_attempts"] == []
                assert observer.snapshot()["recent_notifications"] == []
                with engines[0].begin() as connection:
                    connection.exec_driver_sql("INSERT INTO sample VALUES (2)")
                    raise original
        assert caught.value is original
        assert observer.snapshot()["recent_notifications"][0]["notification"] == "ROLLBACK_NOTIFICATION"
        assert all(not event.contains(*listener) for listener in installed)
    finally:
        for engine in engines:
            engine.dispose()


def test_observer_failure_cannot_change_sql_result_or_exception(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'failure.db').as_posix()}")
    def broken(*_args):
        raise TypeError("synthetic observer implementation failure")
    try:
        with SQLiteWriteObserver(engine) as observer:
            monkeypatch.setattr(observer, "_before", broken)
            with engine.begin() as connection:
                assert connection.exec_driver_sql("SELECT 7").scalar_one() == 7
                with pytest.raises(Exception) as caught:
                    connection.exec_driver_sql("SELECT missing_column")
                assert "missing_column" in str(caught.value)
            assert observer.snapshot()["diagnostic_failures"] >= 2
            assert "synthetic observer" not in json.dumps(observer.snapshot())
    finally:
        engine.dispose()


def test_recent_history_is_bounded(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'bounds.db').as_posix()}")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE sample (value INTEGER)")
        with SQLiteWriteObserver(engine, max_recent=2) as observer:
            for number in range(7):
                with engine.begin() as connection:
                    connection.execute(text("INSERT INTO sample VALUES (:n)"), {"n": number})
            assert len(observer.snapshot()["recent_notifications"]) == 2
            assert observer.snapshot()["active_attempts"] == []
    finally:
        engine.dispose()
