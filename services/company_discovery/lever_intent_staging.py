"""Transactional staging of a Lever intent; does not dispatch or authorize I/O.

No production caller is wired. This API accepts only a pre-existing queued
operation whose exact Lever marker, source copy and current profile agree.
"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from hmac import compare_digest
from secrets import token_hex

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from packages.persistence import models as m
from packages.persistence.store import Store, now
from services.company_discovery.lever_pending_intent import (
    build_lever_pending_intent, validate_lever_pending_intent,
)
from services.company_discovery.requests import _source, _lock_source_rows
from services.dedupe.ingestion_identity import lock_company_ingestion


class LeverIntentStagingError(ValueError):
    pass


def stage_lever_pending_intent(store, connection, request_id, operation_id,
                               *, pointer_url, employer_url):
    """Write a PENDING_ONLY ledger row inside the caller's owned transaction.

    The record is inert. A future worker MUST independently revalidate its
    persisted authorization under the full lock order before every egress.
    """
    if not connection.in_transaction():
        raise LeverIntentStagingError("LEVER_STAGING_TRANSACTION_REQUIRED")
    try:
        initial = connection.execute(select(m.company_discovery_requests).where(
            m.company_discovery_requests.c.id == request_id)).mappings().one_or_none()
        if initial is None:
            raise LeverIntentStagingError("LEVER_STAGING_BINDING_CHANGED")
        # Match the intake lock order: company ingestion -> source -> request.
        # On PostgreSQL never wait for a profile writer while holding these locks.
        lock_company_ingestion(connection, [initial['company_id']])
        _lock_source_rows(connection, initial)
        request = connection.execute(select(m.company_discovery_requests).where(
            m.company_discovery_requests.c.id == request_id).with_for_update()).mappings().one_or_none()
        operation = connection.execute(select(m.operations).where(
            m.operations.c.id == operation_id).with_for_update()).mappings().one_or_none()
        if (request is None or operation is None
                or request['company_id'] != initial['company_id']
                or request['company_source_id'] != initial['company_source_id']):
            raise LeverIntentStagingError("LEVER_STAGING_BINDING_CHANGED")
        params = operation["params"]
        if (not isinstance(params, dict)
                or request["operation_id"] != operation_id
                or request["state"] != "QUEUED"
                or request["authorization"] != "LEVER_BOOTSTRAP_PENDING"
                or operation["kind"] != "COMPANY_DISCOVER"
                or operation["entity_id"] != request["company_id"]
                or operation["state"] != "QUEUED"
                or operation["cancel_requested"]
                or operation["attempt_count"] != 0
                or params.get("lever_bootstrap") != "LEVER_BOOTSTRAP_PENDING_V1"
                or params.get("discovery_request_id") != request_id
                or params.get("discovery_request_revision") != request["revision"]
                or params.get("profile_id") != request["profile_id"]
                or params.get("profile_version") != request["profile_version"]
                or params.get("lever_pointer_url") != pointer_url
                or params.get("lever_employer_url") != employer_url):
            raise LeverIntentStagingError("LEVER_STAGING_BINDING_CHANGED")
        source = _source(connection, request)
        if source["id"] != request["company_source_id"]:
            raise LeverIntentStagingError("LEVER_STAGING_SOURCE_CHANGED")
        candidate = connection.execute(select(
            m.posting_value_candidates.c.application_url,
            m.posting_value_candidates.c.posting_snapshot_id,
            m.posting_snapshots.c.sha256,
        ).select_from(m.posting_value_candidates).join(
            m.posting_snapshots,
            m.posting_snapshots.c.id == m.posting_value_candidates.c.posting_snapshot_id,
        ).where(m.posting_value_candidates.c.id == request["candidate_id"])).mappings().one_or_none()
        if candidate is None or candidate["application_url"] != pointer_url:
            raise LeverIntentStagingError("LEVER_STAGING_SOURCE_CHANGED")
        profile_version_query = select(m.profiles.c.version).where(
            m.profiles.c.id == request["profile_id"])
        if connection.dialect.name == 'postgresql':
            profile_version_query = profile_version_query.with_for_update(
                read=True, skip_locked=True)
        if connection.execute(profile_version_query).scalar_one_or_none() != request["profile_version"]:
            raise LeverIntentStagingError("LEVER_STAGING_PROFILE_CHANGED")
        profile = Store._profile_on(connection, request["profile_id"])
        if profile["version"] != request["profile_version"]:
            raise LeverIntentStagingError("LEVER_STAGING_PROFILE_CHANGED")
        from services.discovery.sources.lever import native_posting_pointer
        pointer = native_posting_pointer(pointer_url)
        if pointer is None:
            raise LeverIntentStagingError("LEVER_STAGING_SOURCE_CHANGED")
        current = dict(profile=profile,
            source_id=source["id"], source_sha256=candidate["sha256"],
            company_id=request["company_id"], request_id=request_id,
            request_revision=request["revision"], operation_id=operation_id,
            operation_attempt=1, posting_id=pointer["posting_id"],
            pointer_url=pointer_url, employer_url=employer_url)
        intent = build_lever_pending_intent(**current)
        if intent is None or not validate_lever_pending_intent(intent, **current):
            raise LeverIntentStagingError("LEVER_STAGING_CONSENT_OR_BINDING_INVALID")
        connection.execute(m.lever_bootstrap_pending_intents.insert().values(
            id=operation_id, request_id=request_id,
            request_revision=request["revision"], operation_id=operation_id,
            operation_attempt=1, profile_id=profile["id"],
            profile_version=profile["version"], source_id=source["id"],
            source_sha256=candidate["sha256"], binding_sha256=intent["binding_sha256"],
            intent=intent, state="PENDING", created_at=now()))
        return intent
    except (KeyError, TypeError, AttributeError, IntegrityError, ValueError) as error:
        if isinstance(error, LeverIntentStagingError):
            raise
        raise LeverIntentStagingError("LEVER_STAGING_BINDING_CHANGED") from None


def inspect_staged_lever_intent(connection, operation_id, *, _claimed=False,
                                _expected_lease=None):
    """Reconcile an inert staged row against current database state.

    This is an observational check, NOT a worker authorization or permission
    to perform HTTP I/O. Any future egress path must perform its own locked,
    per-attempt consent check after claiming the operation.
    """
    try:
        row = connection.execute(select(m.lever_bootstrap_pending_intents).where(
            m.lever_bootstrap_pending_intents.c.operation_id == operation_id
        )).mappings().one_or_none()
        if row is None or row["state"] != "PENDING":
            raise LeverIntentStagingError("LEVER_INTENT_NOT_PENDING")
        request = connection.execute(select(m.company_discovery_requests).where(
            m.company_discovery_requests.c.id == row["request_id"]
        )).mappings().one_or_none()
        operation = connection.execute(select(m.operations).where(
            m.operations.c.id == operation_id
        )).mappings().one_or_none()
        if request is None or operation is None:
            raise LeverIntentStagingError("LEVER_INTENT_STALE")
        params = operation["params"]
        intent = row["intent"]
        if (not isinstance(params, dict) or not isinstance(intent, dict)
                or row["id"] != operation_id
                or row["operation_attempt"] != 1
                or row["request_revision"] != request["revision"]
                or row["profile_id"] != request["profile_id"]
                or row["profile_version"] != request["profile_version"]
                or row["source_id"] != request["company_source_id"]
                or row["binding_sha256"] != intent.get("binding_sha256")
                or request["operation_id"] != operation_id
                or request["authorization"] != "LEVER_BOOTSTRAP_PENDING"
                or request["state"] != "QUEUED"
                or operation["kind"] != "COMPANY_DISCOVER"
                or operation["entity_id"] != request["company_id"]
                or operation["state"] != ("RUNNING" if _claimed else "QUEUED")
                or operation["cancel_requested"]
                or operation["attempt_count"] != (1 if _claimed else 0)
                or params.get("lever_bootstrap") != "LEVER_BOOTSTRAP_PENDING_V1"
                or params.get("discovery_request_id") != row["request_id"]
                or params.get("discovery_request_revision") != row["request_revision"]
                or params.get("profile_id") != row["profile_id"]
                or params.get("profile_version") != row["profile_version"]
                or not isinstance(params.get("lever_pointer_url"), str)
                or params.get("lever_employer_url") != intent.get("employer_url")):
            raise LeverIntentStagingError("LEVER_INTENT_STALE")
        if _claimed:
            lease = operation["lease_expires_at"]
            if (not isinstance(lease, str) or not isinstance(_expected_lease, str)
                    or lease != _expected_lease):
                raise LeverIntentStagingError("LEVER_INTENT_LEASE_CHANGED")
            try:
                expires = datetime.fromisoformat(lease.replace("Z", "+00:00"))
                if expires.tzinfo is None or expires.astimezone(timezone.utc) <= datetime.now(timezone.utc):
                    raise LeverIntentStagingError("LEVER_INTENT_LEASE_EXPIRED")
            except (ValueError, OverflowError) as error:
                if isinstance(error, LeverIntentStagingError):
                    raise
                raise LeverIntentStagingError("LEVER_INTENT_LEASE_INVALID") from None
        source = _source(connection, request)
        candidate = connection.execute(select(
            m.posting_value_candidates.c.application_url,
            m.posting_snapshots.c.sha256,
        ).select_from(m.posting_value_candidates).join(
            m.posting_snapshots,
            m.posting_snapshots.c.id == m.posting_value_candidates.c.posting_snapshot_id,
        ).where(m.posting_value_candidates.c.id == request["candidate_id"])
        ).mappings().one_or_none()
        if (source["id"] != row["source_id"] or candidate is None
                or candidate["application_url"] != params["lever_pointer_url"]
                or candidate["sha256"] != row["source_sha256"]):
            raise LeverIntentStagingError("LEVER_INTENT_SOURCE_CHANGED")
        profile = Store._profile_on(connection, row["profile_id"])
        if profile["version"] != row["profile_version"]:
            raise LeverIntentStagingError("LEVER_INTENT_PROFILE_CHANGED")
        from services.discovery.sources.lever import native_posting_pointer
        pointer = native_posting_pointer(params["lever_pointer_url"])
        if pointer is None:
            raise LeverIntentStagingError("LEVER_INTENT_STALE")
        current = dict(profile=profile, source_id=row["source_id"],
            source_sha256=row["source_sha256"], company_id=request["company_id"],
            request_id=row["request_id"], request_revision=row["request_revision"],
            operation_id=operation_id, operation_attempt=row["operation_attempt"],
            posting_id=pointer["posting_id"], pointer_url=params["lever_pointer_url"],
            employer_url=intent["employer_url"])
        expected = build_lever_pending_intent(**current)
        if expected is None or expected != intent or not validate_lever_pending_intent(intent, **current):
            raise LeverIntentStagingError("LEVER_INTENT_BINDING_INVALID")
        return intent
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        if isinstance(error, LeverIntentStagingError):
            raise
        raise LeverIntentStagingError("LEVER_INTENT_STALE") from None


def inspect_staged_lever_intent_locked(connection, operation_id, *, _claimed=False,
                                       _expected_lease=None):
    """Inspect a staged queued/claimed intent under intake-order DB locks.

    Requires a caller-owned transaction and holds locks only until that
    transaction ends. The returned PENDING_ONLY value cannot authorize egress,
    particularly after those locks are released. This does not claim a job.
    """
    if not connection.in_transaction():
        raise LeverIntentStagingError("LEVER_INSPECTION_TRANSACTION_REQUIRED")
    try:
        ledger = connection.execute(select(m.lever_bootstrap_pending_intents).where(
            m.lever_bootstrap_pending_intents.c.operation_id == operation_id
        )).mappings().one_or_none()
        if ledger is None or ledger["state"] != "PENDING":
            raise LeverIntentStagingError("LEVER_INTENT_NOT_PENDING")
        initial = connection.execute(select(m.company_discovery_requests).where(
            m.company_discovery_requests.c.id == ledger["request_id"]
        )).mappings().one_or_none()
        if initial is None:
            raise LeverIntentStagingError("LEVER_INTENT_STALE")
        lock_company_ingestion(connection, [initial["company_id"]])
        _lock_source_rows(connection, initial)
        request = connection.execute(select(m.company_discovery_requests).where(
            m.company_discovery_requests.c.id == ledger["request_id"]
        ).with_for_update()).mappings().one_or_none()
        operation = connection.execute(select(m.operations).where(
            m.operations.c.id == operation_id
        ).with_for_update()).mappings().one_or_none()
        if (request is None or operation is None
                or request["company_id"] != initial["company_id"]
                or request["company_source_id"] != initial["company_source_id"]):
            raise LeverIntentStagingError("LEVER_INTENT_STALE")
        # Like staging, refuse to wait behind a profile writer while
        # holding company/source/request locks.
        version_query = select(m.profiles.c.version).where(
            m.profiles.c.id == ledger["profile_id"])
        if connection.dialect.name == "postgresql":
            version_query = version_query.with_for_update(read=True, skip_locked=True)
        if connection.execute(version_query).scalar_one_or_none() != ledger["profile_version"]:
            raise LeverIntentStagingError("LEVER_INTENT_PROFILE_CHANGED")
        return inspect_staged_lever_intent(connection, operation_id,
            _claimed=_claimed, _expected_lease=_expected_lease)
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        if isinstance(error, LeverIntentStagingError):
            raise
        raise LeverIntentStagingError("LEVER_INTENT_STALE") from None


def inspect_claimed_lever_intent_locked(connection, operation_id, *, expected_lease_expires_at):
    """Inspect an already-claimed first attempt; never claim or authorize I/O.

    A future worker can use this as one database-state input to a per-egress
    guard, but must additionally enforce lease, deadline, DNS and fetch policy.
    """
    return inspect_staged_lever_intent_locked(connection, operation_id,
        _claimed=True, _expected_lease=expected_lease_expires_at)


def mint_lever_claim_owner(operation_id, *, attempt_count):
    """Create an isolated owner secret and persistable digest envelope.

    The token is returned only to its caller; this function never writes it,
    claims work, or grants network access. A future claim must atomically
    store the envelope with the QUEUED-to-RUNNING state transition.
    """
    if (type(operation_id) is not str or not 0 < len(operation_id) <= 128
            or operation_id != operation_id.strip()
            or type(attempt_count) is not int or attempt_count != 1):
        raise LeverIntentStagingError('LEVER_INTENT_OWNER_INVALID')
    token = token_hex(32)
    owner = {'operation_id': operation_id, 'attempt_count': attempt_count,
             'token_sha256': sha256(bytes.fromhex(token)).hexdigest()}
    return token, owner


def claim_staged_lever_intent(store, operation_id, *, lease_seconds=30):
    """Isolated first-attempt CAS with a digest-only ownership record.

    No production caller exists. It uses the existing discovery capacity gate,
    but cannot dispatch a worker or authorize egress; the generic worker still
    refuses Lever markers. Return the raw token only to the direct claimant.
    """
    if type(lease_seconds) is not int or not 2 <= lease_seconds <= 60:
        raise LeverIntentStagingError('LEVER_INTENT_LEASE_INVALID')
    from workers.operations import (
        _lock, _browser_capacity_held, CATEGORY_KINDS, category_limit,
    )
    with store.engine.begin() as connection:
        _lock(connection, 'company_discovery')
        active = connection.execute(select(func.count()).select_from(m.operations).where(
            m.operations.c.kind.in_(CATEGORY_KINDS['company_discovery']),
            _browser_capacity_held())).scalar_one()
        if active >= category_limit('company_discovery'):
            raise LeverIntentStagingError('LEVER_INTENT_CAPACITY_FULL')
        intent = inspect_staged_lever_intent_locked(connection, operation_id)
        row = connection.execute(select(m.operations).where(
            m.operations.c.id == operation_id).with_for_update()).mappings().one()
        if (row['state'] != 'QUEUED' or row['attempt_count'] != 0
                or row['lease_expires_at'] is not None
                or row['next_attempt_at'] is not None
                or row['recovery_metadata'] != {}):
            raise LeverIntentStagingError('LEVER_INTENT_CLAIM_CHANGED')
        token, owner = mint_lever_claim_owner(operation_id, attempt_count=1)
        timestamp = now()
        lease = (datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)).isoformat()
        changed = connection.execute(update(m.operations).where(
            m.operations.c.id == operation_id,
            m.operations.c.state == 'QUEUED',
            m.operations.c.attempt_count == 0,
            m.operations.c.cancel_requested.is_(False),
            m.operations.c.lease_expires_at.is_(None),
        ).values(state='RUNNING', attempt_count=1,
                 lease_expires_at=lease, last_attempt_at=timestamp,
                 updated_at=timestamp, started_at=row['started_at'] or timestamp,
                 current_step='PREPARING', progress=max(1, row['progress'] or 0),
                 recovery_metadata={'lever_claim_owner': owner}))
        if changed.rowcount != 1:
            raise LeverIntentStagingError('LEVER_INTENT_CLAIM_CHANGED')
        store._audit(connection, operation_id, 'OPERATION_ATTEMPT_STARTED',
                     {'attempt_count': 1, 'lever_inert_claim': True})
        return {'owner_token': token, 'lease_expires_at': lease,
                'binding_sha256': intent['binding_sha256']}


def abort_staged_lever_claim(store, operation_id, *, owner_token,
                             expected_lease_expires_at):
    """Terminalize only this inert claimant; scrub its persisted owner digest.

    Cleanup deliberately needs no current Lever consent, so a revocation
    cannot strand ownership. It cannot complete a proof or requeue the job.
    """
    if (type(owner_token) is not str or len(owner_token) != 64
            or any(c not in '0123456789abcdef' for c in owner_token)
            or type(expected_lease_expires_at) is not str):
        raise LeverIntentStagingError('LEVER_INTENT_OWNER_INVALID')
    with store.engine.begin() as connection:
        if connection.dialect.name == 'sqlite':
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        row = connection.execute(select(m.operations).where(
            m.operations.c.id == operation_id).with_for_update()).mappings().one_or_none()
        if row is None:
            raise LeverIntentStagingError('LEVER_INTENT_OWNER_CHANGED')
        metadata = row['recovery_metadata']
        owner = metadata.get('lever_claim_owner') if isinstance(metadata, dict) else None
        digest = owner.get('token_sha256') if isinstance(owner, dict) else None
        if (row['kind'] != 'COMPANY_DISCOVER'
                or not isinstance(row['params'], dict)
                or row['params'].get('lever_bootstrap') != 'LEVER_BOOTSTRAP_PENDING_V1'
                or row['state'] != 'RUNNING' or row['attempt_count'] != 1
                or row['lease_expires_at'] != expected_lease_expires_at
                or not isinstance(owner, dict)
                or set(owner) != {'operation_id', 'attempt_count', 'token_sha256'}
                or owner['operation_id'] != operation_id
                or type(owner['attempt_count']) is not int or owner['attempt_count'] != 1
                or type(digest) is not str or len(digest) != 64
                or any(c not in '0123456789abcdef' for c in digest)
                or not compare_digest(sha256(bytes.fromhex(owner_token)).hexdigest(), digest)):
            raise LeverIntentStagingError('LEVER_INTENT_OWNER_CHANGED')
        timestamp = now()
        changed = connection.execute(update(m.operations).where(
            m.operations.c.id == operation_id,
            m.operations.c.state == 'RUNNING',
            m.operations.c.attempt_count == 1,
            m.operations.c.lease_expires_at == expected_lease_expires_at,
        ).values(state='FAILED', error='LEVER_INERT_CLAIM_ABORTED',
                 updated_at=timestamp, completed_at=timestamp,
                 current_step='FINALIZING', lease_expires_at=None,
                 next_attempt_at=None, recovery_metadata={}))
        if changed.rowcount != 1:
            raise LeverIntentStagingError('LEVER_INTENT_OWNER_CHANGED')
        store._audit(connection, operation_id, 'OPERATION_FAILED',
                     {'error': 'LEVER_INERT_CLAIM_ABORTED'})
        return True


def recover_expired_staged_lever_claim(store, operation_id):
    """Terminalize only a strictly expired, digest-owned inert claim."""
    with store.engine.begin() as connection:
        if connection.dialect.name == 'sqlite':
            connection.exec_driver_sql('BEGIN IMMEDIATE')
        row = connection.execute(select(m.operations).where(
            m.operations.c.id == operation_id).with_for_update()).mappings().one_or_none()
        if row is None:
            raise LeverIntentStagingError('LEVER_INTENT_RECOVERY_CHANGED')
        metadata = row['recovery_metadata']
        owner = metadata.get('lever_claim_owner') if type(metadata) is dict else None
        digest = owner.get('token_sha256') if type(owner) is dict else None
        lease = row['lease_expires_at']
        if (row['kind'] != 'COMPANY_DISCOVER'
                or type(row['params']) is not dict
                or row['params'].get('lever_bootstrap') != 'LEVER_BOOTSTRAP_PENDING_V1'
                or row['state'] != 'RUNNING' or row['attempt_count'] != 1
                or type(metadata) is not dict or set(metadata) != {'lever_claim_owner'}
                or type(owner) is not dict
                or set(owner) != {'operation_id', 'attempt_count', 'token_sha256'}
                or owner['operation_id'] != operation_id
                or type(owner['attempt_count']) is not int or owner['attempt_count'] != 1
                or type(digest) is not str or len(digest) != 64
                or any(c not in '0123456789abcdef' for c in digest)):
            raise LeverIntentStagingError('LEVER_INTENT_RECOVERY_CHANGED')
        if type(lease) is not str:
            raise LeverIntentStagingError('LEVER_INTENT_LEASE_INVALID')
        try:
            expiry = datetime.fromisoformat(lease.replace('Z', '+00:00'))
        except ValueError as exc:
            raise LeverIntentStagingError('LEVER_INTENT_LEASE_INVALID') from exc
        if expiry.tzinfo is None or expiry.utcoffset() is None:
            raise LeverIntentStagingError('LEVER_INTENT_LEASE_INVALID')
        if expiry > datetime.now(timezone.utc):
            raise LeverIntentStagingError('LEVER_INTENT_LEASE_ACTIVE')
        timestamp = now()
        changed = connection.execute(update(m.operations).where(
            m.operations.c.id == operation_id, m.operations.c.state == 'RUNNING',
            m.operations.c.attempt_count == 1,
            m.operations.c.lease_expires_at == lease,
        ).values(state='FAILED', error='LEVER_INERT_CLAIM_EXPIRED',
                 updated_at=timestamp, completed_at=timestamp,
                 current_step='FINALIZING', lease_expires_at=None,
                 next_attempt_at=None, recovery_metadata={}))
        if changed.rowcount != 1:
            raise LeverIntentStagingError('LEVER_INTENT_RECOVERY_CHANGED')
        store._audit(connection, operation_id, 'OPERATION_FAILED',
                     {'error': 'LEVER_INERT_CLAIM_EXPIRED'})
        return True


def inspect_claimed_lever_owner_locked(connection, operation_id, *,
                                      expected_lease_expires_at, owner_token):
    """Inert claimed-state inspection plus a strict per-attempt owner proof.

    Only a future dedicated claim path may mint and persist the token digest.
    This checker does not claim work or authorize I/O after commit.
    """
    if (type(owner_token) is not str or len(owner_token) != 64
            or any(ch not in '0123456789abcdef' for ch in owner_token)):
        raise LeverIntentStagingError("LEVER_INTENT_OWNER_INVALID")
    intent = inspect_claimed_lever_intent_locked(connection, operation_id,
        expected_lease_expires_at=expected_lease_expires_at)
    operation = connection.execute(select(m.operations).where(
        m.operations.c.id == operation_id).with_for_update()).mappings().one()
    metadata = operation['recovery_metadata']
    owner = metadata.get('lever_claim_owner') if isinstance(metadata, dict) else None
    digest = owner.get('token_sha256') if isinstance(owner, dict) else None
    if (not isinstance(owner, dict)
            or set(owner) != {'operation_id', 'attempt_count', 'token_sha256'}
            or owner['operation_id'] != operation_id
            or type(owner['attempt_count']) is not int
            or owner['attempt_count'] != operation['attempt_count']
            or type(digest) is not str or len(digest) != 64
            or any(ch not in '0123456789abcdef' for ch in digest)
            or not compare_digest(sha256(bytes.fromhex(owner_token)).hexdigest(), digest)):
        raise LeverIntentStagingError("LEVER_INTENT_OWNER_CHANGED")
    return intent


def recheck_claimed_lever_intent(store, operation_id, *,
                                expected_lease_expires_at, expected_binding_sha256):
    """Fresh transactional recheck for one planned read boundary.

    Does not authorize I/O. A future worker must also enforce its own claim
    identity, deadlines, endpoint policy and transport controls.
    """
    if (not isinstance(expected_binding_sha256, str)
            or len(expected_binding_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_binding_sha256)):
        raise LeverIntentStagingError("LEVER_INTENT_BINDING_INVALID")
    with store.engine.begin() as connection:
        intent = inspect_claimed_lever_intent_locked(connection, operation_id,
            expected_lease_expires_at=expected_lease_expires_at)
        if intent["binding_sha256"] != expected_binding_sha256:
            raise LeverIntentStagingError("LEVER_INTENT_BINDING_CHANGED")
        return dict(intent)


def recheck_claimed_lever_read_target(store, operation_id, *,
                                      expected_lease_expires_at,
                                      expected_binding_sha256,
                                      owner_token, role, requested_url):
    """Inert per-read preflight: same-transaction claim owner, intent and URL.

    Every proposed read needs a fresh ownership proof. This never issues HTTP
    or bypasses transport DNS, robots, rate, lease-expiry and deadline policy.
    """
    if role not in ("native", "employer") or type(requested_url) is not str:
        raise LeverIntentStagingError("LEVER_INTENT_READ_TARGET_INVALID")
    if (type(expected_binding_sha256) is not str
            or len(expected_binding_sha256) != 64
            or any(c not in "0123456789abcdef" for c in expected_binding_sha256)):
        raise LeverIntentStagingError("LEVER_INTENT_BINDING_INVALID")
    try:
        expiry = datetime.fromisoformat(expected_lease_expires_at.replace("Z", "+00:00"))
        if expiry.tzinfo is None or expiry.utcoffset() is None:
            raise ValueError("naive lease")
    except (AttributeError, TypeError, ValueError):
        raise LeverIntentStagingError("LEVER_INTENT_LEASE_INVALID") from None
    with store.engine.begin() as connection:
        intent = inspect_claimed_lever_owner_locked(connection, operation_id,
            expected_lease_expires_at=expected_lease_expires_at,
            owner_token=owner_token)
        # Evaluate time after row-lock acquisition, not before lock contention.
        if expiry <= datetime.now(timezone.utc):
            raise LeverIntentStagingError("LEVER_INTENT_LEASE_EXPIRED")
        if intent["binding_sha256"] != expected_binding_sha256:
            raise LeverIntentStagingError("LEVER_INTENT_BINDING_CHANGED")
        if requested_url != intent[role + "_url"]:
            raise LeverIntentStagingError("LEVER_INTENT_READ_TARGET_CHANGED")
        return dict(intent)
