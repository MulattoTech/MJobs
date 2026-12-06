"""Runtime readiness must reject missing and stale scheduler/worker heartbeats."""
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from services.runtime_health import (
    SCHEDULER_HEARTBEAT_KEY,
    publish_scheduler_heartbeat,
    read_runtime_health,
    read_worker_health,
)
from workers.operations import QUEUES


class FakeRedis:
    def __init__(self, values=None):
        self.values = values or {}
        self.writes = []

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, *, ex):
        self.writes.append((key, value, ex))
        self.values[key] = value


class RuntimeHealthTests(unittest.TestCase):
    def test_successful_scheduler_tick_heartbeat_has_a_bounded_expiry(self):
        redis = FakeRedis()
        timestamp = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)

        result = publish_scheduler_heartbeat(redis, at=timestamp)

        self.assertEqual(result, '{"timestamp":"2026-10-11T12:00:00+00:00","interval_seconds":30}')
        self.assertEqual(redis.writes, [(SCHEDULER_HEARTBEAT_KEY, result, 90)])

    def test_maximum_configured_scheduler_interval_has_a_bounded_freshness_window(self):
        now = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        redis = FakeRedis()
        publish_scheduler_heartbeat(redis, at=now - timedelta(seconds=600), interval_seconds=300)

        with patch("rq.Worker.all", return_value=[]):
            still_fresh = read_runtime_health(redis, now=now)
        redis.values[SCHEDULER_HEARTBEAT_KEY] = json.dumps({
            "timestamp": (now - timedelta(seconds=631)).isoformat(),
            "interval_seconds": 300,
        })
        with patch("rq.Worker.all", return_value=[]):
            stale = read_runtime_health(redis, now=now)

        self.assertTrue(still_fresh["scheduler"])
        self.assertFalse(stale["scheduler"])

    def test_runtime_readiness_requires_fresh_scheduler_and_every_exact_queue_worker(self):
        now = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        redis = FakeRedis({SCHEDULER_HEARTBEAT_KEY: json.dumps({
            "timestamp": now.isoformat(), "interval_seconds": 30,
        })})
        workers = []
        for queue in sorted(set(QUEUES.values())):
            worker = type("Worker", (), {})()
            worker.get_state = lambda: "idle"
            worker.queue_names = lambda q=queue: [q]
            worker.worker_ttl = 420
            # RQ refreshes an idle worker before blocking for worker_ttl - 15s.
            worker.last_heartbeat = now - timedelta(seconds=405)
            workers.append(worker)

        with patch("rq.Worker.all", return_value=workers):
            result = read_runtime_health(redis, now=now)

        self.assertEqual(result, {
            "scheduler": True,
            "workers": {
                "mjobs-ai": True,
                "mjobs-application": True,
                "mjobs-company-discovery": True,
                "mjobs-discovery": True,
                "mjobs-document": True,
            },
        })

    def test_missing_scheduler_and_company_worker_are_not_ready(self):
        now = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        redis = FakeRedis()
        worker = type("Worker", (), {})()
        worker.get_state = lambda: "idle"
        worker.queue_names = lambda: ["mjobs-application", "mjobs-discovery", "mjobs-document"]
        worker.last_heartbeat = now
        worker.worker_ttl = 420

        with patch("rq.Worker.all", return_value=[worker]):
            result = read_runtime_health(redis, now=now)

        self.assertFalse(result["scheduler"])
        self.assertFalse(result["workers"]["mjobs-company-discovery"])
        self.assertFalse(result['workers']['mjobs-ai'])
        self.assertTrue(result["workers"]["mjobs-application"])

    def test_malformed_expired_and_future_scheduler_heartbeats_are_not_ready(self):
        now = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        workers = []
        for value in ("not-a-timestamp", (now - timedelta(seconds=91)).isoformat(),
                      (now + timedelta(seconds=1)).isoformat()):
            timestamp = value
            if value != "not-a-timestamp":
                timestamp = json.dumps({"timestamp": value, "interval_seconds": 30})
            redis = FakeRedis({SCHEDULER_HEARTBEAT_KEY: timestamp})
            with patch("rq.Worker.all", return_value=workers):
                result = read_runtime_health(redis, now=now)
            self.assertFalse(result["scheduler"], value)

    def test_stale_or_future_worker_heartbeat_never_counts_as_ready(self):
        now = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        redis = FakeRedis({SCHEDULER_HEARTBEAT_KEY: json.dumps({
            "timestamp": now.isoformat(), "interval_seconds": 30,
        })})
        workers = []
        for queue, heartbeat in (
            ("mjobs-application", now - timedelta(seconds=481)),
            ("mjobs-company-discovery", now + timedelta(seconds=1)),
        ):
            worker = type("Worker", (), {})()
            worker.get_state = lambda: "idle"
            worker.queue_names = lambda q=queue: [q]
            worker.last_heartbeat = heartbeat
            worker.worker_ttl = 420
            workers.append(worker)

            with patch("rq.Worker.all", return_value=workers):
                result = read_runtime_health(redis, now=now)

        self.assertFalse(result["workers"]["mjobs-application"])
        self.assertFalse(result["workers"]["mjobs-company-discovery"])

    def test_workers_without_parseable_heartbeat_are_not_ready(self):
        now = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)
        redis = FakeRedis({SCHEDULER_HEARTBEAT_KEY: json.dumps({
            "timestamp": now.isoformat(), "interval_seconds": 30,
        })})
        worker_with_malformed_heartbeat = type("Worker", (), {})()
        worker_with_malformed_heartbeat.get_state = lambda: "idle"
        worker_with_malformed_heartbeat.queue_names = lambda: ["mjobs-company-discovery"]
        worker_with_malformed_heartbeat.last_heartbeat = "not-a-timestamp"
        worker_with_malformed_heartbeat.worker_ttl = 420
        worker_without_heartbeat = type("Worker", (), {})()
        worker_without_heartbeat.get_state = lambda: "idle"
        worker_without_heartbeat.queue_names = lambda: ["mjobs-application"]
        worker_without_heartbeat.worker_ttl = 420
        worker_without_heartbeat.last_heartbeat = None
        worker_with_naive_heartbeat = type("Worker", (), {})()
        worker_with_naive_heartbeat.get_state = lambda: "idle"
        worker_with_naive_heartbeat.queue_names = lambda: ["mjobs-discovery"]
        worker_with_naive_heartbeat.last_heartbeat = datetime(2026, 10, 11, 12, 0)
        worker_with_naive_heartbeat.worker_ttl = 420

        with patch("rq.Worker.all", return_value=[
            worker_with_malformed_heartbeat, worker_without_heartbeat,
            worker_with_naive_heartbeat,
        ]):
            result = read_runtime_health(redis, now=now)

        self.assertFalse(result["workers"]["mjobs-company-discovery"])
        self.assertFalse(result["workers"]["mjobs-application"])
        self.assertFalse(result["workers"]["mjobs-discovery"])


class WorkerHealthTests(unittest.TestCase):
    def test_worker_health_reports_fresh_and_stale_workers_and_bounded_queue_metrics(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
        registry_calls = []
        fetched = []

        class Registry:
            def __init__(self, count, job_ids=()):
                self.value = count
                self.job_ids = list(job_ids)

            def get_job_count(self, *, cleanup=True):
                registry_calls.append(("count", self.value, cleanup))
                return self.value

            def get_job_ids(self, start=0, end=-1, desc=False, cleanup=True):
                registry_calls.append(("ids", start, end, desc, cleanup))
                return self.job_ids[start:end + 1 if end >= 0 else None]

        class QueueRecord:
            def __init__(self, name, *, connection):
                self.name = name
                self.connection = connection
                self.count = 7 if name == "mjobs-ai" else 0
                self.started_job_registry = Registry(2 if name == "mjobs-ai" else 0)
                self.failed_job_registry = Registry(3 if name == "mjobs-ai" else 0)
                job_ids = [f"job-{index}" for index in range(150)] if name == "mjobs-ai" else []
                self.finished_job_registry = Registry(150 if name == "mjobs-ai" else 0, job_ids)

        class Job:
            @staticmethod
            def fetch_many(job_ids, *, connection):
                fetched.append((job_ids, connection))
                return [
                    SimpleNamespace(started_at=now - timedelta(seconds=10), ended_at=now - timedelta(seconds=7)),
                    SimpleNamespace(started_at=now - timedelta(seconds=20), ended_at=now - timedelta(seconds=11)),
                    None,
                    SimpleNamespace(started_at=now + timedelta(seconds=10), ended_at=now + timedelta(seconds=15)),
                    SimpleNamespace(started_at=now - timedelta(seconds=4), ended_at=now - timedelta(seconds=7)),
                ]

        def worker(name, queues, heartbeat, state="busy"):
            return SimpleNamespace(
                name=name,
                queue_names=lambda: queues,
                get_state=lambda: state,
                last_heartbeat=heartbeat,
                worker_ttl=420,
            )

        workers = [
            worker("fresh-worker", ["mjobs-ai", "unconfigured-private-queue"], now - timedelta(seconds=30)),
            worker("stale-worker", ["mjobs-document"], now - timedelta(seconds=500)),
        ]
        connection = object()
        with patch("services.runtime_health._worker_health_dependencies",
                   return_value=(QueueRecord, SimpleNamespace(all=lambda *, connection: workers), Job, 420)):
            result = read_worker_health(connection, now=now)

        self.assertEqual(result["observed_at"], now.isoformat())
        self.assertEqual(result["workers"], [
            {"name": "fresh-worker", "queues": ["mjobs-ai"], "state": "busy",
             "heartbeat": (now - timedelta(seconds=30)).isoformat(), "stale": False},
            {"name": "stale-worker", "queues": ["mjobs-document"], "state": "busy",
             "heartbeat": (now - timedelta(seconds=500)).isoformat(), "stale": True},
        ])
        by_name = {item["name"]: item for item in result["queues"]}
        self.assertEqual(by_name["mjobs-ai"], {
            "name": "mjobs-ai", "worker_heartbeat": (now - timedelta(seconds=30)).isoformat(),
            "active_workers": 1, "stale_workers": 0, "running_tasks": 2,
            "queue_depth": 7, "failed_tasks": 3, "average_duration_seconds": 6.0,
        })
        self.assertEqual(by_name["mjobs-document"]["stale_workers"], 1)
        self.assertEqual(by_name["mjobs-document"]["worker_heartbeat"],
                         (now - timedelta(seconds=500)).isoformat())
        self.assertEqual(len(fetched), 1)
        self.assertEqual(len(fetched[0][0]), 100)
        self.assertEqual(fetched[0][1], connection)
        self.assertIn(("ids", 0, 99, True, False), registry_calls)
        self.assertTrue(all(call[-1] is False for call in registry_calls))

    def test_worker_health_marks_missing_or_malformed_heartbeats_stale(self):
        now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)

        class Registry:
            def get_job_count(self, *, cleanup=True):
                return 0

            def get_job_ids(self, start=0, end=-1, desc=False, cleanup=True):
                return []

        class QueueRecord:
            count = 0
            started_job_registry = failed_job_registry = finished_job_registry = Registry()

            def __init__(self, name, *, connection):
                self.name = name

        workers = [
            SimpleNamespace(name="missing", queue_names=lambda: ["mjobs-ai"], get_state=lambda: "idle",
                            worker_ttl=420),
            SimpleNamespace(name="malformed", queue_names=lambda: ["mjobs-document"], get_state=lambda: "idle",
                            last_heartbeat="not-a-timestamp", worker_ttl=420),
        ]
        with patch("services.runtime_health._worker_health_dependencies",
                   return_value=(QueueRecord, SimpleNamespace(all=lambda *, connection: workers), object, 420)):
            result = read_worker_health(object(), now=now)

        self.assertTrue(all(worker["stale"] for worker in result["workers"]))
        self.assertIsNone(result["workers"][0]["heartbeat"])
        self.assertIsNone(result["workers"][1]["heartbeat"])


if __name__ == "__main__":
    unittest.main()
