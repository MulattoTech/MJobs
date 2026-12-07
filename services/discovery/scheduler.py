"""Durable source scheduler; it enqueues work and performs no network I/O."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
import time

from sqlalchemy import select
from redis import Redis
from redis.exceptions import RedisError

from packages.domain.automation import SavedSearchRule
from packages.domain.operation_mode import operation_mode_from_env
from packages.persistence import models as m
from packages.persistence.store import Store
from services.runtime_health import publish_scheduler_heartbeat
from workers.dispatch import enqueue_operation


ACTIVE_STATES = {"QUEUED", "RUNNING"}
RETENTION_INTERVAL_ENV = "MJOBS_TRANSIENT_RETENTION_INTERVAL_SECONDS"
DEFAULT_RETENTION_INTERVAL_SECONDS = 86400


def _parse_timestamp(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _jitter(source_id, maximum):
    if maximum <= 0:
        return 0
    digest = hashlib.sha256(source_id.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % (maximum + 1)


def source_due_at(source):
    if not source["last_attempt"]:
        return datetime.min.replace(tzinfo=timezone.utc)
    due = _parse_timestamp(source["last_attempt"]) + timedelta(seconds=source["poll_interval"])
    backoff = _parse_timestamp(source["backoff_until"])
    if backoff and backoff > due:
        due = backoff
    return due + timedelta(seconds=_jitter(source["id"], source["jitter_seconds"]))


def _scheduler_criteria(search_profile):
    criteria = search_profile.get("criteria")
    scheduler = criteria.get("scheduler") if isinstance(criteria, dict) else None
    try:
        rule = SavedSearchRule.from_mapping(scheduler)
    except ValueError:
        # Admission, portable settings and execution share the same authority.
        # Legacy/malformed persisted JSON must not bypass the API validator.
        return None
    return rule if rule.enabled else None


def _has_saved_search_scheduler(search_profile):
    criteria = search_profile.get("criteria")
    return isinstance(criteria, dict) and "scheduler" in criteria


def _bound_source_error(store, source):
    from services.company_discovery.ats_enrollment import bound_company_source
    from services.company_discovery.public_client import PublicFetchError
    from services.discovery.sources.errors import SourceError
    try:
        with store.engine.connect() as connection:
            bound_company_source(store, connection, source)
    except (SourceError, PublicFetchError) as failure:
        return str(failure)
    return None


def schedule_due_search_profiles(store, at=None):
    """Enqueue due saved-search discovery, honoring cadence and optional local windows.

    Windows gate eligible ticks; they do not promise an exact once-per-day run.
    """
    at = at or datetime.now(timezone.utc)
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("Scheduler time must be timezone-aware")
    at = at.astimezone(timezone.utc)

    # A deleted saved search is durably tombstoned before its operations are
    # cancelled. Retry cancellation receipts after scheduler process restarts.
    from services.discovery.search_profiles import resume_pending_search_profile_deletions
    resume_pending_search_profile_deletions(store)

    scheduled = []
    skipped = []
    with store.engine.begin() as connection:
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        # Share the profile fence with settings replacement and ordinary saved
        # search edits. Newly created profiles wait until the next tick.
        profile_ids = list(connection.execute(select(m.profiles.c.id).order_by(
            m.profiles.c.id).with_for_update()).scalars())
        sources = [dict(row) for row in connection.execute(
            select(m.job_sources).where(m.job_sources.c.enabled.is_(True))).mappings()]
        source_by_id = {row["id"]: row for row in sources}
        profiles = [dict(row) for row in connection.execute(
            select(m.search_profiles).where(m.search_profiles.c.enabled.is_(True),
                                           m.search_profiles.c.profile_id.in_(profile_ids))).mappings()]
        receipts = [dict(row) for row in connection.execute(select(m.audit).where(
            m.audit.c.action == "SEARCH_PROFILE_SCHEDULE_ENQUEUED")).mappings()]
        active = list(connection.execute(select(m.operations).where(
            m.operations.c.state.in_(ACTIVE_STATES))).mappings())

        last_enqueued = {}
        for receipt in receipts:
            payload = receipt["payload"]
            if not isinstance(payload, dict) or not isinstance(payload.get("source_id"), str):
                continue
            key = (receipt["entity_id"], payload["source_id"])
            stamp = _parse_timestamp(payload.get("scheduled_for"))
            if stamp and (key not in last_enqueued or stamp > last_enqueued[key]):
                last_enqueued[key] = stamp

        active_sources = {
            row["params"].get("source_id")
            for row in active
            if isinstance(row["params"], dict) and row["params"].get("source_id")
        }
        candidates = []
        for search_profile in profiles:
            rule = _scheduler_criteria(search_profile)
            # Missing, disabled, or malformed scheduler settings cannot create work.
            if rule is None:
                continue
            source_ids = search_profile["source_ids"] or list(source_by_id)
            for source_id in source_ids:
                source = source_by_id.get(source_id)
                if source is None:
                    skipped.append({"source_id": source_id,
                                    "search_profile_id": search_profile["id"],
                                    "reason": "SOURCE_DISABLED_OR_UNKNOWN"})
                    continue
                if reason := _bound_source_error(store, source):
                    skipped.append({'source_id': source_id, 'search_profile_id': search_profile['id'],
                                    'reason': reason})
                    continue
                previous = last_enqueued.get((search_profile["id"], source_id))
                due_at = (previous + timedelta(seconds=rule.interval_seconds)
                          if previous else datetime.min.replace(tzinfo=timezone.utc))
                if due_at > at:
                    skipped.append({"source_id": source_id,
                                    "search_profile_id": search_profile["id"],
                                    "reason": "PROFILE_NOT_DUE", "due_at": due_at.isoformat()})
                    continue
                source_minimum = source_due_at(source)
                if source_minimum > at:
                    skipped.append({"source_id": source_id,
                                    "search_profile_id": search_profile["id"],
                                    "reason": "SOURCE_NOT_DUE", "due_at": source_minimum.isoformat()})
                    continue
                if rule.window is not None and not rule.window.includes(at):
                    skipped.append({"source_id": source_id,
                                    "search_profile_id": search_profile["id"],
                                    "reason": "OUTSIDE_SCHEDULE_WINDOW"})
                    continue
                candidates.append((due_at, search_profile["id"], source_id, search_profile))

        # Preserve source poll_interval as a lower bound and avoid overlapping
        # provider operations. Oldest overdue saved searches get the next slot.
        candidates.sort(key=lambda row: (row[0], row[1], row[2]))
        scheduled_sources = set(active_sources)
        for _, search_id, source_id, search_profile in candidates:
            if source_id in scheduled_sources:
                skipped.append({"source_id": source_id, "search_profile_id": search_id,
                                "reason": "ACTIVE_OPERATION"})
                continue
            scheduled_for = at.isoformat()
            params = {
                "source_id": source_id,
                "profile_ids": [search_profile["profile_id"]],
                "search_profile_id": search_id,
                "scheduled_for": scheduled_for,
                "scheduler": "saved-search-v1",
            }
            operation_id = enqueue_operation(
                store, "DISCOVER", search_profile["profile_id"], params,
                connection=connection,
                task_key=(f"collect:{source_id}:saved-search:{search_id}:"
                          f"{scheduled_for}"),
            )
            store._audit(connection, search_id, "SEARCH_PROFILE_SCHEDULE_ENQUEUED", {
                "profile_id": search_profile["profile_id"],
                "source_id": source_id,
                "scheduled_for": scheduled_for,
            })
            scheduled.append({"source_id": source_id, "search_profile_id": search_id,
                              "operation_id": operation_id, "scheduled_for": scheduled_for})
            scheduled_sources.add(source_id)
            last_enqueued[(search_id, source_id)] = at
    return {"scheduled": scheduled, "skipped": skipped, "checked_at": at.isoformat()}


def schedule_due_sources(store, at=None):
    at = at or datetime.now(timezone.utc)
    if at.tzinfo is None:
        raise ValueError("Scheduler time must be timezone-aware")
    with store.engine.connect() as connection:
        sources = [dict(row) for row in connection.execute(
            select(m.job_sources).where(m.job_sources.c.enabled.is_(True))).mappings()]
        profiles = [dict(row) for row in connection.execute(
            select(m.search_profiles).where(m.search_profiles.c.enabled.is_(True))).mappings()]
        active = list(connection.execute(select(m.operations).where(
            m.operations.c.state.in_(ACTIVE_STATES))).mappings())
    active_sources = {
        row["params"].get("source_id")
        for row in active
        if isinstance(row["params"], dict) and row["params"].get("source_id")
    }
    scheduled = []
    skipped = []
    for source in sources:
        if reason := _bound_source_error(store, source):
            skipped.append({'source_id': source['id'], 'reason': reason})
            continue
        eligible = [
            row for row in profiles
            if not row["source_ids"] or source["id"] in row["source_ids"]
        ]
        # Saved searches with their own cadence are scheduled independently below.
        profile_ids = sorted({row["profile_id"] for row in eligible
                              if not _has_saved_search_scheduler(row)})
        if not profile_ids:
            skipped.append({"source_id": source["id"], "reason": "NO_SEARCH_PROFILE"})
            continue
        due_at = source_due_at(source)
        if source["id"] in active_sources:
            skipped.append({"source_id": source["id"], "reason": "ACTIVE_OPERATION"})
            continue
        if due_at > at:
            skipped.append({"source_id": source["id"], "reason": "NOT_DUE", "due_at": due_at.isoformat()})
            continue
        schedule_key = "initial" if not source["last_attempt"] else due_at.isoformat()
        params = {
            "source_id": source["id"], "profile_ids": profile_ids,
            "scheduled_for": schedule_key, "scheduler": "source-policy-v1",
        }
        operation_id = enqueue_operation(
            store, "DISCOVER", profile_ids[0], params,
            task_key=f"collect:{source['id']}:{schedule_key}",
        )
        scheduled.append({
            "source_id": source["id"], "operation_id": operation_id,
            "profile_ids": profile_ids, "scheduled_for": schedule_key,
        })
    saved_searches = schedule_due_search_profiles(store, at)
    from services.company_discovery.monitoring import schedule_company_sources
    from services.company_discovery.fixture_monitoring import schedule_fixture_sources
    return {"scheduled": scheduled, "skipped": skipped, "checked_at": at.isoformat(),
            "saved_searches": saved_searches,
            "company_sources": schedule_company_sources(store, at),
            "fixture_company_sources": schedule_fixture_sources(store, os.environ.get("MJOBS_MOCK_ORIGIN", ""), at)}


def run_transient_retention_if_configured(environ=None, *, runner=None, store=None):
    """Run only the operator-configured managed-root retention policy.

    The policy parser and worker keep preview mode as the default. File removal
    requires the explicit ``prune_enabled`` and ``dry_run`` configuration gates.
    """
    import logging
    from workers.transient_retention import CONFIG_ENV, run_with_config

    environment = os.environ if environ is None else environ
    raw_config = environment.get(CONFIG_ENV)
    if not isinstance(raw_config, str) or not raw_config.strip():
        return None
    execute = run_with_config if runner is None else runner
    try:
        summary = execute(raw_config, **({"store": store} if store is not None else {}))
    except Exception as error:
        logging.warning("Transient retention tick failed: %s", type(error).__name__)
        return None
    if isinstance(summary, dict):
        logging.info("Transient retention status=%s dry_run=%s removed_count=%s removed_bytes=%s error_codes=%s",
                     summary.get("status"), summary.get("dry_run"),
                     summary.get("removed_count"), summary.get("removed_bytes"),
                     summary.get("errors", []))
    return summary


def scheduler_tick(store, redis_connection, at=None, interval_seconds=30):
    """Run one complete scheduler pass and refresh health only on success."""
    result = schedule_due_sources(store, at)
    publish_scheduler_heartbeat(redis_connection, at=at,
                                interval_seconds=interval_seconds)
    return result


def run_forever():
    mode = operation_mode_from_env()
    interval = int(os.environ.get("MJOBS_SCHEDULER_TICK_SECONDS", "30"))
    if not 5 <= interval <= 300:
        raise ValueError("MJOBS_SCHEDULER_TICK_SECONDS must be 5 through 300")
    retention_interval = int(os.environ.get(RETENTION_INTERVAL_ENV,
                                            str(DEFAULT_RETENTION_INTERVAL_SECONDS)))
    if not 300 <= retention_interval <= 2592000:
        raise ValueError(f"{RETENTION_INTERVAL_ENV} must be 300 through 2592000")
    store = Store(os.environ["MJOBS_DATABASE_URL"])
    redis = None
    next_retention_at = 0.0
    try:
        store.bind_workspace_mode(mode)
        redis = Redis.from_url(os.environ["MJOBS_REDIS_URL"],
                               socket_connect_timeout=2, socket_timeout=2)
        while True:
            try:
                scheduler_tick(store, redis, interval_seconds=interval)
            except Exception:
                # Dependency errors can contain secrets in messages or tracebacks.
                logging.error("SCHEDULER_TICK_FAILED: retrying without losing durable state")
            current = time.monotonic()
            if current >= next_retention_at:
                run_transient_retention_if_configured(store=store)
                next_retention_at = current + retention_interval
            time.sleep(interval)
    finally:
        try:
            if redis is not None:
                redis.close()
        except RedisError:
            # A disconnected cleanup must not replace the scheduler's outcome.
            logging.warning("Scheduler Redis connection cleanup failed")
        finally:
            store.engine.dispose()


if __name__ == "__main__":
    run_forever()
