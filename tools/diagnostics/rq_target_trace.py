"""Explicit, process-local diagnostic tracing of one owned RQ 2.12 fixture job.

No hooks are installed on import or with enabled=False. Events contain only
allowlisted status metadata; never job arguments, SQL values or Redis URLs.
The trace observes methods and acknowledged HSET replies, not delivery success.
"""
from collections import deque
from contextlib import ExitStack
from functools import wraps
from importlib.metadata import version
import inspect
import re
import threading
import time
from weakref import WeakKeyDictionary

from redis.client import Pipeline
from rq import Queue
from rq.job import Job

_CONTEXT_LOCK = threading.Lock()
_STATUSES = {"queued", "started", "failed", "finished", "deferred", "scheduled", "stopped", "canceled"}


class RQTargetTrace:
    def __init__(self, connection, job_id, queue_name, *, enabled=False,
                 limit=160, sink=None, sample_state=True):
        if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}", value)
                   for value in (job_id, queue_name)):
            raise ValueError("Exact bounded job and queue identities are required")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Trace limit must be between 1 and 1000")
        self.connection, self.job_id, self.queue_name = connection, job_id, queue_name
        self.enabled, self.sample_state = enabled is True, sample_state is True
        self.limit, self.sink = limit, sink
        self._events = deque(maxlen=limit)
        self._tracked_pipelines = WeakKeyDictionary()
        self._lock = threading.Lock()
        self._active = False
        self._used = False
        self._stack = None
        self._failures = 0
        self._dropped = 0

    def _same_connection(self, connection):
        return connection is not None and connection.connection_pool is self.connection.connection_pool

    def _target_job(self, job):
        try:
            return (job.id == self.job_id and job.origin == self.queue_name
                    and self._same_connection(job.connection))
        except Exception:
            return False

    def _record(self, action, **fields):
        if not self._active:
            return
        try:
            with self._lock:
                if len(self._events) >= self.limit:
                    self._dropped += 1
                    return
                event = {"action": action, "job_id": self.job_id,
                         "thread_id": threading.get_ident(), "time_ns": time.time_ns(), **fields}
                self._events.append(event)
            if self.sink is not None:
                self.sink(dict(event))
        except Exception:
            # Broken storage or serialization cannot change the original call.
            self._failures += 1

    def _snapshot(self):
        if not self.sample_state:
            return {}
        try:
            key = Job.key_for(self.job_id)
            with self.connection.pipeline(transaction=False) as pipe:
                pipe.hmget(key, ("status", "timeout"))
                pipe.pttl(key)
                pipe.lpos(Queue(self.queue_name, connection=self.connection).key, self.job_id)
                values, ttl, position = pipe.execute()
            status, timeout = values
            status = status.decode("ascii") if isinstance(status, bytes) else status
            return {"status": status if status in _STATUSES else None,
                    "timeout_seconds": int(timeout) if timeout is not None else None,
                    "job_ttl_ms": ttl, "queue_position": position}
        except Exception as error:
            return {"snapshot_error_type": type(error).__name__}

    def _safe_record(self, action, *, sample=False, **fields):
        try:
            if sample:
                fields["redis"] = self._snapshot()
            self._record(action, **fields)
        except Exception:
            self._failures += 1

    def _wrap_job(self, original, action):
        @wraps(original)
        def call(job, *args, **kwargs):
            target = self._target_job(job)
            if target:
                self._safe_record(action + "_BEGIN", sample=action == "SET_STATUS")
            try:
                result = original(job, *args, **kwargs)
            except BaseException as error:
                if target:
                    self._safe_record(action + "_RAISED", error_type=type(error).__name__)
                raise
            if target:
                if action == "SET_STATUS":
                    self._track_failed_status(job, args, kwargs)
                pipeline = kwargs.get("pipeline")
                self._safe_record(action + "_RETURNED",
                                  effect="method_returned",
                                  explicit_pipeline=pipeline is not None)
            return result
        return call

    def _track_failed_status(self, job, args, kwargs):
        try:
            status = args[0] if args else kwargs.get("status")
            pipeline = kwargs.get("pipeline", args[1] if len(args) > 1 else None)
            if status != "failed" or not isinstance(pipeline, Pipeline) or not self._same_connection(pipeline):
                return
            if not pipeline.command_stack:
                return
            index = len(pipeline.command_stack) - 1
            entry = pipeline.command_stack[index]
            command, _options = entry
            if command != ("HSET", job.key, "status", status):
                return
            with self._lock:
                if pipeline not in self._tracked_pipelines and len(self._tracked_pipelines) >= self.limit:
                    self._dropped += 1
                    return
                tracked = self._tracked_pipelines.setdefault(pipeline, [])
                if len(tracked) < 16:
                    tracked.append((index, entry))
        except Exception:
            self._failures += 1

    def _pipeline_writes(self, pipeline):
        try:
            with self._lock:
                tracked = self._tracked_pipelines.pop(pipeline, [])
            return [index for index, entry in tracked
                    if len(pipeline.command_stack) > index
                    and pipeline.command_stack[index] is entry]
        except Exception:
            self._failures += 1
            return []

    def __enter__(self):
        if self._used:
            raise ValueError("A trace context can only be entered once")
        self._used = True
        if not self.enabled:
            return self
        if not version("rq").startswith("2.12."):
            raise ValueError("This diagnostic requires separately qualified RQ 2.12")
        if not _CONTEXT_LOCK.acquire(blocking=False):
            raise ValueError("Another process-local RQ trace is active")
        stack = ExitStack()
        self._stack = stack
        try:
            from unittest.mock import patch
            self._active = True
            descriptor = inspect.getattr_static(Job, "fetch")
            @classmethod
            def fetch(cls, id, connection=None, serializer=None):
                try:
                    target = id == self.job_id and self._same_connection(connection)
                except Exception:
                    target = False
                if target:
                    self._safe_record("FETCH_BEGIN", sample=True)
                try:
                    result = descriptor.__func__(cls, id, connection=connection, serializer=serializer)
                except BaseException as error:
                    if target:
                        self._safe_record("FETCH_RAISED", error_type=type(error).__name__)
                    raise
                if target:
                    self._safe_record("FETCH_RETURNED")
                return result
            stack.enter_context(patch.object(Job, "fetch", fetch))
            for name, action in (("get_status", "GET_STATUS"), ("delete", "DELETE"), ("set_status", "SET_STATUS")):
                stack.enter_context(patch.object(Job, name, self._wrap_job(getattr(Job, name), action)))
            enqueue = Queue.enqueue_job
            @wraps(enqueue)
            def enqueue_job(queue, job, *args, **kwargs):
                try:
                    target = queue.name == self.queue_name and self._same_connection(queue.connection) and job.id == self.job_id
                except Exception:
                    target = False
                if target:
                    self._safe_record("ENQUEUE_BEGIN")
                try:
                    result = enqueue(queue, job, *args, **kwargs)
                except BaseException as error:
                    if target:
                        self._safe_record("ENQUEUE_RAISED", error_type=type(error).__name__)
                    raise
                if target:
                    self._safe_record("ENQUEUE_RETURNED", effect="method_returned")
                return result
            stack.enter_context(patch.object(Queue, "enqueue_job", enqueue_job))
            execute = Pipeline.execute
            @wraps(execute)
            def pipeline_execute(pipeline, *args, **kwargs):
                selected = self._pipeline_writes(pipeline)
                try:
                    replies = execute(pipeline, *args, **kwargs)
                except BaseException as error:
                    if selected:
                        self._safe_record("PIPELINE_RAISED", error_type=type(error).__name__)
                    raise
                for index in selected:
                    if (type(replies) is list and len(replies) > index
                            and type(replies[index]) is int and replies[index] in (0, 1)):
                        self._safe_record("FAILED_STATUS_HSET_ACK", reply=replies[index])
                return replies
            stack.enter_context(patch.object(Pipeline, "execute", pipeline_execute))
        except BaseException:
            self._active = False
            try:
                stack.close()
            finally:
                _CONTEXT_LOCK.release()
            raise
        return self

    def __exit__(self, kind, error, traceback):
        self._active = False
        if self._stack is not None:
            try:
                self._stack.__exit__(kind, error, traceback)
            finally:
                self._stack = None
                self._tracked_pipelines.clear()
                _CONTEXT_LOCK.release()

    def snapshot(self):
        with self._lock:
            return {"enabled": self._active, "events": [dict(event) for event in self._events],
                    "diagnostic_failures": self._failures, "dropped_events": self._dropped,
                    "meaning": "Method observations and exact failed-status HSET acknowledgments; not delivery proof"}
