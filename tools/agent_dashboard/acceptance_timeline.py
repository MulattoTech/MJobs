"""Read-only timeline adapter for validated captures and attributed legacy baselines.

Current acceptance always comes from ProgressHistory. Imported aggregates stay
in the separate archive and cannot act as a current canonical capture.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .acceptance_history import AcceptanceHistory, comparison
from .progress_history import ProgressHistory


def _metric(value: dict[str, Any]) -> dict[str, Any]:
    return {**value, "accepted_percent": round(100 * value["pass"] / value["total"], 1) if value["total"] else 0}


def canonical_capture(record: dict[str, Any]) -> dict[str, Any]:
    data = record["data"]
    return {
        "id": record["id"] * 2,
        "observed_at": record["at"],
        "provenance": "canonical_published" if data["source"] == "PUBLISHED_CANONICAL_MATRICES" else "canonical_local",
        "capture_kind": "manual" if record["reason"] == "manual" else "automatic",
        "source_revision": data.get("source_revision"),
        "original": _metric(data["original"]), "reference": _metric(data["reference"]),
        "areas": [{"name": name, **_metric(value)} for name, value in data["areas"].items()],
        "priorities": [{"name": name, **_metric(value)} for name, value in data["priorities"].items()],
        "requirements": {key: value["status"] for key, value in data["requirements"].items()},
        "reference_statuses": {key: value["status"] for key, value in data["references"].items()},
        "reference_titles": {},
        "release_readiness": data["release_readiness"], "milestone": data.get("milestone"),
    }


class AcceptanceTimeline:
    def __init__(self, current: ProgressHistory, archive: AcceptanceHistory):
        self.current = current
        self.archive = archive

    def canonical(self, snapshot_id: int) -> dict[str, Any]:
        return canonical_capture(self.current.detail(snapshot_id))

    def get(self, capture_id: int) -> dict[str, Any] | None:
        if type(capture_id) is not int or capture_id < 1:
            raise ValueError("Capture ID must be positive")
        if capture_id % 2 == 0:
            try:
                return self.canonical(capture_id // 2)
            except KeyError:
                return None
        if capture_id == 1:
            return None
        point = self.archive.get(capture_id // 2)
        return {**point, "id": capture_id} if point else None

    def list(self, limit: int = 200) -> dict[str, Any]:
        if not 1 <= limit <= 500:
            raise ValueError("Invalid timeline limit")
        points = [self.canonical(point["id"]) for point in self.current.timeline(limit=limit)["points"]]
        points.extend({**point, "id": point["id"] * 2 + 1} for point in self.archive.list(limit=limit)["captures"])
        def order(point):
            stamp = datetime.fromisoformat(point["observed_at"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            return stamp.timestamp(), point["id"]
        points.sort(key=order)
        summaries = [{key: value for key, value in point.items()
                      if key not in {"requirements", "reference_statuses", "reference_titles"}} for point in points[-limit:]]
        return {"captures": summaries, "total_returned": len(summaries), "limit": limit,
                "note": "Canonical captures and separately attributed aggregates; imported baselines never change current acceptance."}

    def compare(self, baseline_id: int, current_id: int) -> dict[str, Any]:
        if type(current_id) is not int or current_id < 2 or current_id % 2:
            raise ValueError("Current comparison requires a canonical capture")
        current = self.get(current_id)
        baseline = self.get(baseline_id)
        if baseline is None or current is None:
            raise KeyError("Historical checkpoint not found")
        return comparison(baseline, current)
