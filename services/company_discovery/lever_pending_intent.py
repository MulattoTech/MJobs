"""Exact, non-executable Lever pending-intent envelope for future durable staging.

This module neither saves records nor authorizes network reads. Only an
independent locked request transition may eventually persist a reconstructed
intent and supply its immutable digest to a worker.
"""
import hashlib
import json
import re

from packages.domain.lever_employer_verification import (
    lever_verification_policy_snapshot,
)
from services.company_discovery.lever_native_proof import candidate_read_plan
from services.discovery.sources.lever import native_posting_pointer

_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
_SCHEMA = "LEVER_BOOTSTRAP_PENDING_INTENT_V1"
_MARKER = "LEVER_BOOTSTRAP_PENDING_V1"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def build_lever_pending_intent(*, profile, source_id, source_sha256,
                               company_id, request_id, request_revision,
                               operation_id, operation_attempt, posting_id,
                               pointer_url, employer_url):
    """Construct a canonical value from server-owned snapshots only.

    A valid shape is explicitly insufficient for egress. Source enabled state,
    source-copy existence, request revision, operation marker, cancellation,
    profile version and consent must be checked within a real DB transaction.
    """
    try:
        policy = lever_verification_policy_snapshot(profile)
        plan = candidate_read_plan(pointer_url, employer_url)
        pointer = native_posting_pointer(pointer_url)
        identifiers = (source_id, company_id, request_id, operation_id, posting_id)
        if (policy is None or plan is None or pointer is None
                or posting_id != pointer['posting_id']
                or any(type(identifier) is not str or not _ID.fullmatch(identifier)
                       for identifier in identifiers)
                or type(source_sha256) is not str or not _HASH.fullmatch(source_sha256)
                or type(request_revision) is not int or request_revision < 1
                or type(operation_attempt) is not int or operation_attempt < 1):
            return None
        binding = {
            "schema": _SCHEMA,
            "authority": "PENDING_ONLY",
            "operation_marker": _MARKER,
            "profile_id": policy["profile_id"],
            "profile_version": policy["profile_version"],
            "lever_activation_id": policy["activation_id"],
            "lever_policy_sha256": _digest(policy),
            "source_id": source_id,
            "source_sha256": source_sha256,
            "company_id": company_id,
            "request_id": request_id,
            "request_revision": request_revision,
            "operation_id": operation_id,
            "operation_attempt": operation_attempt,
            "posting_id": posting_id,
            "native_url": plan["native_url"],
            "employer_url": plan["employer_url"],
            "native_origin": plan["native_origin"],
            "employer_origin": plan["employer_origin"],
        }
        return {**binding, "binding_sha256": _digest(binding)}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def validate_lever_pending_intent(intent, **current_inputs):
    """Exact reconstruction rejects forged IDs, changed policy and stale copies."""
    if type(intent) is not dict:
        return False
    expected = build_lever_pending_intent(**current_inputs)
    return expected is not None and intent == expected
