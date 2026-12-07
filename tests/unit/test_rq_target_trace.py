"""No-network qualification of opt-in RQ hook scope, transparency and teardown."""
import inspect

import pytest
from redis import Redis
from redis.client import Pipeline
from rq import Queue
from rq.job import Job
from redis.exceptions import ResponseError

from tools.diagnostics.rq_target_trace import RQTargetTrace


@pytest.fixture
def client():
    value = Redis(host="127.0.0.1", port=1, socket_connect_timeout=.05, socket_timeout=.05)
    yield value
    value.close()


def job(client, identifier="mjobs-diag-target", queue="mjobs-test-trace"):
    return Job.create("builtins.sum", args=([1],), id=identifier, origin=queue, connection=client)


def trace(client, **kwargs):
    return RQTargetTrace(client, "mjobs-diag-target", "mjobs-test-trace",
                         enabled=True, sample_state=False, **kwargs)


def descriptors():
    return [inspect.getattr_static(owner, name)
            for owner, name in ((Job, "fetch"), (Job, "get_status"), (Job, "delete"),
                                (Job, "set_status"), (Queue, "enqueue_job"), (Pipeline, "execute"))]


def test_default_disabled_context_installs_no_hooks(client):
    before = descriptors()
    with RQTargetTrace(client, "target", "owned-queue") as observer:
        assert descriptors() == before
        assert observer.snapshot()["events"] == []
    assert descriptors() == before


def test_original_result_exception_and_teardown_survive_broken_sink(client, monkeypatch):
    target = job(client)
    result = object()
    failure = RuntimeError("SYNTHETIC_ORIGINAL_FAILURE")
    monkeypatch.setattr(Job, "get_status", lambda *args, **kwargs: result)
    def fail(*args, **kwargs):
        raise failure
    monkeypatch.setattr(Job, "delete", fail)
    def broken_sink(event):
        raise TypeError("SYNTHETIC_PRIVATE_STORAGE_ERROR")
    before = descriptors()
    with pytest.raises(RuntimeError) as caught:
        with trace(client, sink=broken_sink) as observer:
            assert target.get_status() is result
            target.delete()
    assert caught.value is failure
    assert observer.snapshot()["diagnostic_failures"] >= 3
    assert descriptors() == before
    assert "SYNTHETIC_PRIVATE_STORAGE_ERROR" not in repr(observer.snapshot())


def test_foreign_jobs_queues_and_connections_are_excluded(client, monkeypatch):
    monkeypatch.setattr(Job, "get_status", lambda *args, **kwargs: "queued")
    other = Redis(host="127.0.0.1", port=1)
    try:
        with trace(client) as observer:
            for value in (job(client, "other-id"), job(client, queue="other-queue"), job(other)):
                assert value.get_status() == "queued"
            assert observer.snapshot()["events"] == []
            assert job(client).get_status() == "queued"
            assert [event["action"] for event in observer.snapshot()["events"]] == [
                "GET_STATUS_BEGIN", "GET_STATUS_RETURNED"]
    finally:
        other.close()


@pytest.mark.parametrize("reply,ack", [(0, True), (1, True), (False, False),
                                      (2, False), (ResponseError("synthetic"), False)])
def test_only_exact_staged_target_hset_receives_ack(client, monkeypatch, reply, ack):
    replies = [reply]
    def execute(pipeline, *args, **kwargs):
        pipeline.reset()
        return replies
    monkeypatch.setattr(Pipeline, "execute", execute)
    target = job(client)
    before = descriptors()
    with client.pipeline() as pipeline:
        with trace(client) as observer:
            assert target.set_status("failed", pipeline=pipeline) is None
            assert not any(event["action"] == "FAILED_STATUS_HSET_ACK"
                           for event in observer.snapshot()["events"])
            assert pipeline.execute() is replies
            acknowledgments = [event for event in observer.snapshot()["events"]
                               if event["action"] == "FAILED_STATUS_HSET_ACK"]
            assert bool(acknowledgments) is ack
        assert "execute" not in vars(pipeline)
    assert descriptors() == before


def test_failed_or_discarded_pipeline_has_no_ack_and_no_instance_hook(client, monkeypatch):
    failure = RuntimeError("synthetic pipeline failure")
    def fail(*args, **kwargs):
        raise failure
    monkeypatch.setattr(Pipeline, "execute", fail)
    target = job(client)
    with client.pipeline() as pipeline:
        with trace(client) as observer:
            target.set_status("failed", pipeline)
            with pytest.raises(RuntimeError) as caught:
                pipeline.execute()
            assert caught.value is failure
            assert not any(event["action"] == "FAILED_STATUS_HSET_ACK"
                           for event in observer.snapshot()["events"])
        assert "execute" not in vars(pipeline)
    monkeypatch.setattr(Pipeline, "execute", lambda *args, **kwargs: [1])
    before = descriptors()
    with client.pipeline() as pipeline:
        with trace(client) as observer:
            target.set_status("failed", pipeline)
            pipeline.reset()
            assert pipeline.execute() == [1]
            assert not any(event["action"] == "FAILED_STATUS_HSET_ACK"
                           for event in observer.snapshot()["events"])
        assert "execute" not in vars(pipeline)
    assert descriptors() == before


def test_abandoned_pipeline_and_body_failure_restore_hooks(client):
    before = descriptors()
    failure = ValueError("synthetic body error")
    with client.pipeline() as pipeline:
        with pytest.raises(ValueError) as caught:
            with trace(client):
                job(client).set_status("failed", pipeline)
                raise failure
        assert caught.value is failure
        assert "execute" not in vars(pipeline)
    assert descriptors() == before
    with trace(client):
        pass
    assert descriptors() == before


def test_events_are_bounded_and_hook_faults_are_transparent(client, monkeypatch):
    monkeypatch.setattr(Job, "get_status", lambda *args, **kwargs: "queued")
    with trace(client, limit=3) as observer:
        for _ in range(10):
            assert job(client).get_status() == "queued"
        assert len(observer.snapshot()["events"]) == 3
        assert observer.snapshot()["dropped_events"] == 17
        def broken(*args, **kwargs):
            raise OSError("synthetic")
        monkeypatch.setattr(observer, "_record", broken)
        assert job(client).get_status() == "queued"
        assert observer.snapshot()["diagnostic_failures"] == 2
