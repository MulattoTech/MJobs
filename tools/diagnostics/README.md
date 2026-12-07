# Optional fixture diagnostics

These helpers recover useful diagnostic ideas from the preserved MJobs worktrees.
They install no hooks at import time and are not enabled by ordinary application
or test startup. Their observations are not product acceptance evidence.

## SQLite write observer

Enter `SQLiteWriteObserver(engine)` around a reproduction using explicitly
supplied SQLite engines. Only those engine objects are observed. The snapshot
contains bounded table names, operations, write-attempt counts and timing.

A before-cursor event is an attempted write, including statements that later
fail. A commit event is a notification before the DBAPI commit, so it does not
prove that a transaction committed or held a lock. Raw SQL, parameters, connection
URLs and thread names are excluded. Event callback failures are counted and
cannot replace query return values or exceptions. Context exit disables callbacks
and removes the exact installed listeners; any teardown failure is reported.

## One-target RQ trace

Enter `RQTargetTrace(redis, job_id, queue_name, enabled=True)` only inside a
reproduction with an explicitly owned fixture Redis and queue. The default is
disabled. RQ 2.12 is the currently qualified API family; other versions are refused
until separately qualified.

The trace bounds its metadata events and optionally sends them to a caller-owned
sink. A failing sink cannot change the wrapped method result or exception.
Job arguments, exception messages and Redis connection URLs are never emitted.
Optional state reads touch only the named job key and its queue position.

A failed-status acknowledgment requires the exact HSET command staged by the
target job's `set_status` call to remain in the same pipeline position and return
integer 0 or 1. Discarded/replaced commands and raised pipelines receive no
acknowledgment. No delivery success is inferred. No instance pipeline methods are
replaced, and all class descriptors are restored in the context's finally path.
Only one process-local tracing context may be active.

## Qualification

Unit tests use owned SQLite files and no-network RQ clients. They cover privacy,
scope isolation, sink/observer faults, original exceptions, bounds, body failure,
abandoned/discarded pipelines and descriptor restoration.

`tests/integration/test_rq_target_trace.py` qualifies real RQ/Redis behavior on
Linux with the repository's explicitly admitted disposable `MJOBS_REDIS_URL`.
It creates unique job/queue identities, starts no worker, preserves another job,
and removes only its own fixture records. Windows and missing fixture Redis are
explicit NOT_RUN skips. Hosted Linux qualification remains required before
claiming that integration test passed.

Original unmodified patches and private preservation manifests remain in the
board-drain evidence archive; the helpers do not rewrite that provenance.
