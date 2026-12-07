"""Conservative attachment of new source postings; never merge existing jobs."""
import hashlib
from typing import Literal, NamedTuple
from urllib.parse import urlsplit

from sqlalchemy import select, text

from packages.persistence import models as m
from services.dedupe.signals import canonical_application_url


def lock_company_ingestion(connection, company_ids):
    """Serialize identity selection before company/source/job locks on PostgreSQL.

    SQLite ingestion already holds BEGIN IMMEDIATE. Transaction-scoped advisory
    locks also cover companies that have not yet been inserted by an adapter.
    """
    if connection.dialect.name == 'postgresql':
        for company_id in sorted(set(company_ids)):
            key = int.from_bytes(hashlib.sha256(
                ('mjobs-ingestion-company:' + company_id).encode()).digest()[:8], 'big', signed=True)
            connection.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': key})


def specific_application_url(value):
    """Exclude landing/search URLs from automatic exact-route identity evidence."""
    try:
        parsed = urlsplit(str(value or ''))
        if parsed.username or parsed.password:
            return ''
        canonical = canonical_application_url(value)
        parts = [part.casefold() for part in urlsplit(canonical).path.split('/') if part]
    except ValueError:
        return ''
    if len(parts) < 2 or parts[-1] in {
        'jobs', 'careers', 'career', 'apply', 'search', 'openings', 'positions',
        'job-search', 'jobsearch', 'index.html', 'index.php',
    }:
        return ''
    return canonical


class CanonicalIngestionDecision(NamedTuple):
    """Selection evidence with the full legacy job value.

    The container is immutable; its job is an ordinary copied dict, not a deeply
    immutable snapshot. Reasons describe this lookup, not durable event counts.
    """

    job: dict | None
    reason: Literal[
        'EXISTING_POSTING_BINDING',
        'EXISTING_PROPOSED_JOB',
        'UNIQUE_ATS_IDENTITY',
        'UNIQUE_SPECIFIC_APPLICATION_ROUTE',
        'NO_SAFE_TARGET',
    ]


def canonical_ingestion_decision(connection, *, company_id, proposed_id, posting_id, application_url,
                                 provider, tenant, requisition, batch_identities):
    """Select the existing job and report the evidence used by this lookup.

    Callers hold the company ingestion lock. Posting identity and already-created
    proposed jobs are sticky. Selection does not establish a duplicate, creation,
    source transition, or committed ingestion event. A missing target does not
    establish that a caller subsequently created a job.
    """
    existing_id = connection.execute(select(m.postings.c.job_id).where(
        m.postings.c.id == posting_id)).scalar_one_or_none()
    existing_reason = ('EXISTING_POSTING_BINDING' if existing_id else 'EXISTING_PROPOSED_JOB')
    existing_id = existing_id or proposed_id
    existing = connection.execute(select(m.jobs).where(
        m.jobs.c.id == existing_id).with_for_update()).mappings().one_or_none()
    if existing is not None:
        if existing['company_id'] != company_id:
            raise ValueError('SOURCE_VALUE_CANONICAL_IDENTITY_MISMATCH')
        return CanonicalIngestionDecision(dict(existing), existing_reason)
    # A stable ATS tenant/requisition pair is stronger than a particular
    # application URL. Employer URLs can change (or an aggregator may expose a
    # different apply URL) while the requisition and canonical job remain the
    # same. Scope the lookup to the resolved company and require one target so
    # ambiguous historical routes never cause an automatic merge.
    if provider and tenant and requisition:
        native_job_ids = set(connection.execute(select(m.routes.c.job_id).where(
            m.routes.c.company_id == company_id,
            m.routes.c.provider == provider,
            m.routes.c.tenant == tenant,
            m.routes.c.requisition == requisition,
        )).scalars())
        if len(native_job_ids) == 1:
            native_target = connection.execute(select(m.jobs).where(
                m.jobs.c.id == next(iter(native_job_ids)),
                m.jobs.c.company_id == company_id,
            ).with_for_update()).mappings().one_or_none()
            if native_target is not None:
                return CanonicalIngestionDecision(dict(native_target), 'UNIQUE_ATS_IDENTITY')
        elif len(native_job_ids) > 1:
            return CanonicalIngestionDecision(None, 'NO_SAFE_TARGET')
    url = specific_application_url(application_url)
    if not url:
        return CanonicalIngestionDecision(None, 'NO_SAFE_TARGET')
    routes = connection.execute(select(m.routes).where(m.routes.c.company_id == company_id)).mappings().all()
    matching = [route for route in routes if specific_application_url(route['url']) == url]
    job_ids = {route['job_id'] for route in matching}
    if len(job_ids) != 1:
        return CanonicalIngestionDecision(None, 'NO_SAFE_TARGET')
    target = connection.execute(select(m.jobs).where(
        m.jobs.c.id == next(iter(job_ids)), m.jobs.c.company_id == company_id
    ).with_for_update()).mappings().one_or_none()
    if target is None:
        return CanonicalIngestionDecision(None, 'NO_SAFE_TARGET')
    # Explicitly different native requisitions from one provider/tenant outrank
    # a reused application URL. Check preserved candidates as well as the route
    # because the first arrival may have been an aggregator.
    native_identities = [(route['provider'], route['tenant'], route['requisition']) for route in matching]
    native_identities.extend(batch_identities.get(target['id'], []))
    candidates = connection.execute(select(m.posting_value_candidates.c.normalized).join(
        m.postings, m.postings.c.id == m.posting_value_candidates.c.posting_id
    ).where(m.postings.c.job_id == target['id'])).scalars()
    native_identities.extend((value['attributes'].get('provider'), value['attributes'].get('tenant'),
                              value['requisition']) for value in candidates)
    if any(p == provider and t == tenant and r != requisition for p, t, r in native_identities):
        return CanonicalIngestionDecision(None, 'NO_SAFE_TARGET')
    # A preparation/refresh may have changed the route while we waited for job.
    current_routes = connection.execute(select(m.routes.c.url).where(
        m.routes.c.id.in_([route['id'] for route in matching]))).scalars()
    return (CanonicalIngestionDecision(dict(target), 'UNIQUE_SPECIFIC_APPLICATION_ROUTE')
            if any(specific_application_url(value) == url for value in current_routes)
            else CanonicalIngestionDecision(None, 'NO_SAFE_TARGET'))


def canonical_ingestion_job(connection, *, company_id, proposed_id, posting_id, application_url,
                            provider, tenant, requisition, batch_identities):
    """Return the existing job to retain, or None to create the native identity.

    Callers hold the company ingestion lock. Posting identity and already-created
    native jobs are sticky. Only an unambiguous exact route within the same stored
    company can attach a new posting; historic duplicate jobs remain reviewable.
    Route reads never take locks before the job lock used by application code.
    """
    return canonical_ingestion_decision(
        connection, company_id=company_id, proposed_id=proposed_id, posting_id=posting_id,
        application_url=application_url, provider=provider, tenant=tenant,
        requisition=requisition, batch_identities=batch_identities,
    ).job
