"""Read-only observational summaries over durable, attributed search runs."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import json

from sqlalchemy import select

from packages.persistence import models as m


_SEARCH_ACTIONS = (
    "SEARCH_RUN_COMPLETED", "SEARCH_RUN_FAILED", "SEARCH_RUN_CANCELLED",
)
_LIMITATIONS = [
    "These observational summaries do not establish causal effectiveness.",
    "Match and application outcomes remain unknown until directly attributed to a campaign.",
]


def _bound(value):
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError("CAMPAIGN_ANALYTICS_WINDOW_INVALID") from error
    if (not isinstance(value, datetime) or value.tzinfo is None
            or value.utcoffset() is None):
        raise ValueError("CAMPAIGN_ANALYTICS_WINDOW_INVALID")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def campaign_analytics(store, profile_id, *, start_at=None, end_at=None):
    """Summarize discovery-run evidence without inferring downstream attribution."""
    start_at = _bound(start_at)
    end_at = _bound(end_at)
    if start_at is not None and end_at is not None and start_at > end_at:
        raise ValueError("CAMPAIGN_ANALYTICS_WINDOW_INVALID")
    store.profile(profile_id)

    statement = select(m.audit).where(
        m.audit.c.entity_id == profile_id,
        m.audit.c.action.in_(_SEARCH_ACTIONS),
    )
    if start_at is not None:
        statement = statement.where(m.audit.c.timestamp >= start_at)
    if end_at is not None:
        statement = statement.where(m.audit.c.timestamp <= end_at)
    statement = statement.order_by(m.audit.c.timestamp, m.audit.c.id)
    with store.engine.connect() as connection:
        rows = connection.execute(statement).mappings().all()

    groups = defaultdict(list)
    for row in rows:
        run = row["payload"]
        if not isinstance(run, dict) or run.get("profile_id") != profile_id:
            continue
        campaign_id = run.get("campaign_id")
        snapshot = run.get("campaign_snapshot")
        if (not isinstance(campaign_id, str) or not campaign_id.strip()
                or not isinstance(snapshot, dict) or snapshot.get("id") != campaign_id):
            campaign_id = None
            snapshot = None
        source = run.get("source")
        source = source if isinstance(source, str) and source.strip() else "UNKNOWN"
        groups[(campaign_id, source)].append((row["timestamp"], run, snapshot))

    reports = []
    for (campaign_id, source), events in sorted(
            groups.items(), key=lambda item: (item[0][0] or "", item[0][1])):
        known_counts = [run["new_jobs"] for _, run, _ in events
                        if type(run.get("new_jobs")) is int and run["new_jobs"] >= 0]
        snapshots = {}
        latest_name = None
        by_day = defaultdict(list)
        for timestamp, run, snapshot in events:
            try:
                day = datetime.fromisoformat(
                    timestamp.replace("Z", "+00:00"),
                ).astimezone(timezone.utc).date().isoformat()
            except (AttributeError, TypeError, ValueError):
                day = "UNKNOWN"
            by_day[day].append(run.get("new_jobs"))
            if snapshot is not None:
                encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
                snapshots[encoded] = snapshot
                latest_name = snapshot.get("name") or latest_name

        sample_size = len(events)
        known_new_jobs = sum(known_counts)
        time_series = []
        for day, counts in sorted(by_day.items()):
            known = [count for count in counts
                     if type(count) is int and count >= 0]
            time_series.append({
                "date": day,
                "search_runs": len(counts),
                "runs_with_new_job_counts": len(known),
                "known_new_jobs": sum(known),
                "discovered_jobs": sum(known) if len(known) == len(counts) else None,
            })

        reports.append({
            "campaign_id": campaign_id,
            "campaign_name": latest_name,
            "source": source,
            "sample_sizes": {
                "search_runs": sample_size,
                "runs_with_new_job_counts": len(known_counts),
                "runs_missing_new_job_counts": sample_size - len(known_counts),
            },
            "known_new_jobs": known_new_jobs,
            "discovered_jobs": known_new_jobs if len(known_counts) == sample_size else None,
            "qualified_matches": None,
            "applications": None,
            "responses": None,
            "interviews": None,
            "outcomes": {
                "offers": None,
                "rejections": None,
                "withdrawals": None,
                "unknown": None,
            },
            "configurations": sorted(
                snapshots.values(), key=lambda item: (item.get("updated_at", ""), item["name"]),
            ),
            "time_series": time_series,
            "attribution_coverage": "DISCOVERY_ONLY" if campaign_id else "UNATTRIBUTED",
        })

    return {
        "profile_id": profile_id,
        "window": {"start_at": start_at, "end_at": end_at},
        "campaigns": reports,
        "limitations": list(_LIMITATIONS),
    }


__all__ = ["campaign_analytics"]
