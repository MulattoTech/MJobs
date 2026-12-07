"""Linux hosted qualification against the admitted disposable CI Redis only."""
import inspect
import os
import sys
from uuid import uuid4

import pytest
from redis import Redis
from redis.client import Pipeline
from rq import Queue
from rq.job import Job

from tests.integration.rq_workhorse_fixture import admit_redis
from tools.diagnostics.rq_target_trace import RQTargetTrace


@pytest.mark.skipif(sys.platform != "linux", reason="NOT_RUN: Linux RQ qualification required")
@pytest.mark.skipif(not os.environ.get("MJOBS_REDIS_URL"),
                    reason="NOT_RUN: explicit disposable CI Redis absent")
def test_real_rq_trace_records_target_ack_without_changing_other_job_or_queue():
    connection = Redis.from_url(admit_redis(os.environ["MJOBS_REDIS_URL"]),
                                socket_connect_timeout=2, socket_timeout=2)
    suffix = uuid4().hex
    queue = Queue("mjobs-test-trace-" + suffix, connection=connection)
    other_queue = Queue("mjobs-test-other-" + suffix, connection=connection)
    target = Job.create("builtins.sum", args=([1, 2],), id="trace-" + suffix,
                        origin=queue.name, connection=connection)
    other = Job.create("builtins.sum", args=([3, 4],), id="other-" + suffix,
                       origin=other_queue.name, connection=connection)
    hooks = [(owner, name, inspect.getattr_static(owner, name))
             for owner, name in ((Job, "fetch"), (Job, "get_status"), (Job, "delete"),
                                 (Job, "set_status"), (Queue, "enqueue_job"), (Pipeline, "execute"))]
    admitted = False
    try:
        assert not connection.exists(target.key, other.key, queue.key, other_queue.key)
        admitted = True
        other_queue.enqueue_job(other)
        before_other = connection.hgetall(other.key)
        before_other_queue = connection.lrange(other_queue.key, 0, -1)
        with RQTargetTrace(connection, target.id, queue.name, enabled=True) as observer:
            assert queue.enqueue_job(target) is target
            fetched = Job.fetch(target.id, connection=connection)
            assert fetched.get_status() == "queued"
            with connection.pipeline() as pipeline:
                fetched.set_status("failed", pipeline)
                assert connection.hget(target.key, "status") == b"queued"
                replies = pipeline.execute()
                assert len(replies) == 1 and type(replies[0]) is int
            assert connection.hget(target.key, "status") == b"failed"
            assert connection.hgetall(other.key) == before_other
            assert connection.lrange(other_queue.key, 0, -1) == before_other_queue
            events = observer.snapshot()["events"]
            assert sum(event["action"] == "FAILED_STATUS_HSET_ACK" for event in events) == 1
            assert any(event["action"] == "FETCH_RETURNED" for event in events)
            assert not observer.snapshot()["diagnostic_failures"]
        assert all(inspect.getattr_static(owner, name) is before for owner, name, before in hooks)
    finally:
        # Only these uniquely allocated fixture job IDs and queues are removed.
        # No worker is started and no shared database/registry flush is permitted.
        try:
            if admitted:
                for current in (target, other):
                    current.delete()
                for current in (queue, other_queue):
                    assert not current.get_job_ids(), "Unexpected fixture queue member; preserve it"
                    current.delete(delete_jobs=False)
        finally:
            connection.close()
