"""Read-only, profile-scoped company milestones for advisor summaries."""
from datetime import date, datetime, timezone

from sqlalchemy import select

from packages.persistence import models as m
from services.tracking.applications import list_application_tracking


MILESTONE_STATUSES = (
    "APPLIED", "RECRUITER_CONTACT", "INTERVIEW", "TECHNICAL_INTERVIEW",
    "FINAL_INTERVIEW", "OFFER", "REJECTED", "WITHDRAWN",
)
_MILESTONE_SET = frozenset(MILESTONE_STATUSES)
_USER_REPORTED_ATTRIBUTION = frozenset({"USER_REPORTED", "EXTERNAL_USER_REPORTED"})


def _utc_event_date(value):
    """Return the UTC calendar date for an audit timestamp, or None if invalid."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).date()


def advisor_company_report(store, profile_id: str, start_date: date,
                           end_date: date) -> dict:
    """Summarize application creation and reported milestones by company.

    Each application contributes at most once per milestone status in the
    selected window, so a repeated status update does not inflate the report.
    Only append-only user-reported pipeline events are considered; internal
    application state and submission attempts are not evidence of a milestone.
    """
    if not isinstance(start_date, date) or not isinstance(end_date, date):
        raise ValueError("ADVISOR_REPORT_DATE_INVALID")
    if start_date > end_date:
        raise ValueError("ADVISOR_REPORT_WINDOW_INVALID")

    store.profile(profile_id)
    with store.engine.connect() as connection:
        application_rows = list(connection.execute(
            select(m.applications.c.id, m.applications.c.created_at,
                   m.jobs.c.company_id, m.companies.c.name.label("company"))
            .select_from(m.applications.join(
                m.jobs, m.jobs.c.id == m.applications.c.job_id).join(
                m.companies, m.companies.c.id == m.jobs.c.company_id))
            .where(m.applications.c.profile_id == profile_id)
        ).mappings())

    application_ids = [row["id"] for row in application_rows]
    tracking = {}
    # Keep each audit lookup below SQLite's host-parameter limit even for
    # profiles with a long application history.
    for offset in range(0, len(application_ids), 500):
        batch = application_ids[offset:offset + 500]
        tracking.update(list_application_tracking(store, profile_id, batch))
    companies = {}
    for row in application_rows:
        company = companies.setdefault(row["company_id"], {
            "company_id": row["company_id"], "company": row["company"],
            "applications_created": 0, "_milestone_applications": set(),
            "_milestone_pairs": set(),
        })
        created = _utc_event_date(row["created_at"])
        if created is not None and start_date <= created <= end_date:
            company["applications_created"] += 1

        for event in tracking[row["id"]]["history"]:
            if (event.get("type") != "status"
                    or event.get("status") not in _MILESTONE_SET
                    or event.get("attribution") not in _USER_REPORTED_ATTRIBUTION):
                continue
            event_date = _utc_event_date(event.get("timestamp"))
            if event_date is None or not start_date <= event_date <= end_date:
                continue
            company["_milestone_applications"].add(row["id"])
            company["_milestone_pairs"].add((row["id"], event["status"]))

    report_companies = []
    for company in companies.values():
        milestones = {}
        for status in MILESTONE_STATUSES:
            application_count = sum(
                milestone == status
                for _, milestone in company["_milestone_pairs"])
            if application_count:
                milestones[status] = application_count
        if not company["applications_created"] and not milestones:
            continue
        report_companies.append({
            "company_id": company["company_id"],
            "company": company["company"],
            "applications_created": company["applications_created"],
            "milestone_application_count": len(company["_milestone_applications"]),
            "milestones": milestones,
        })

    report_companies.sort(key=lambda item: (item["company"].casefold(), item["company_id"]))
    return {
        "window": {"start_date": start_date.isoformat(), "end_date": end_date.isoformat()},
        "evidence_basis": {
            "applications_created": "PERSISTED_APPLICATION_RECORDS",
            "milestones": "USER_REPORTED_APPLICATION_PIPELINE_STATUS",
        },
        "companies": report_companies,
    }
