"""Independent, default-deny Lever employer-verification preference.

A saved preference is not execution authority: a future transactional bootstrap
must re-check the current profile, source, and activation before every read.
"""
from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, field_validator

from packages.domain.employer_verification import _ID, _PROFILE, _VERSION

DISABLED = "DISABLED"
LEVER_RECIPROCAL = "LEVER_RECIPROCAL_V1"
_INVALID = "LEVER_EMPLOYER_VERIFICATION_AUTHORIZATION_INVALID"
_CHANGED = "LEVER_EMPLOYER_VERIFICATION_ACTIVATION_ID_CHANGED"


class LeverEmployerVerificationPreference(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: Literal[1] = 1
    mode: Literal["DISABLED", "LEVER_RECIPROCAL_V1"] = DISABLED
    activation_id: str | None = None

    @field_validator("version", mode="before")
    @classmethod
    def exact_version(cls, value):
        if type(value) is not int or value != 1:
            raise ValueError(_INVALID)
        return value

    @field_validator("activation_id", mode="before")
    @classmethod
    def exact_activation_id(cls, value):
        if value is not None and (type(value) is not str or not _ID.fullmatch(value)):
            raise ValueError(_INVALID)
        return value


def disabled_lever_preference() -> dict:
    return LeverEmployerVerificationPreference().model_dump()


def normalize_lever_activation(value, previous=None, *, company_discovery_enabled: bool) -> dict:
    """Persist independent Lever activation, forbidding replay after revocation."""
    if type(company_discovery_enabled) is not bool:
        raise ValueError(_INVALID)
    try:
        incoming = LeverEmployerVerificationPreference.model_validate(value)
    except (ValueError, TypeError):
        raise ValueError(_INVALID) from None
    if not company_discovery_enabled or incoming.mode == DISABLED:
        return disabled_lever_preference()
    try:
        old = LeverEmployerVerificationPreference.model_validate(
            disabled_lever_preference() if previous is None else previous
        )
    except (ValueError, TypeError):
        raise ValueError(_INVALID) from None
    if old.mode == LEVER_RECIPROCAL:
        if old.activation_id is None:
            raise ValueError(_INVALID)
        if incoming.activation_id not in (None, old.activation_id):
            raise ValueError(_CHANGED)
        activation_id = old.activation_id
    else:
        if incoming.activation_id is not None:
            raise ValueError(_CHANGED)
        activation_id = uuid4().hex
    return LeverEmployerVerificationPreference(
        mode=LEVER_RECIPROCAL, activation_id=activation_id
    ).model_dump()


def lever_verification_policy_snapshot(profile: dict) -> dict | None:
    """Project a saved preference, never dispatch I/O or imply bootstrap authority."""
    try:
        discovery = (profile.get("preferences") or {}).get("company_discovery") or {}
        enabled = discovery.get("company_discovery_enabled", True)
        if type(enabled) is not bool:
            raise ValueError(_INVALID)
        value = LeverEmployerVerificationPreference.model_validate(
            discovery.get("lever_employer_verification", disabled_lever_preference())
        )
        if not enabled or value.mode == DISABLED:
            return None
        profile_id, version = profile["id"], profile["version"]
        if (value.activation_id is None
                or type(profile_id) is not str or not _PROFILE.fullmatch(profile_id)
                or type(version) is not str or not _VERSION.fullmatch(version)):
            raise ValueError(_INVALID)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError(_INVALID) from None
    return {
        "schema": "LEVER_EMPLOYER_VERIFICATION_POLICY_V1",
        "version": 1,
        "mode": LEVER_RECIPROCAL,
        "profile_id": profile_id,
        "profile_version": version,
        "activation_id": value.activation_id,
        "native_provider": "lever",
        "origin_scope": "PERSISTED_HINT_AND_RECIPROCAL_EMPLOYER",
        "rate_scope": "ONE_DISCOVERY_ITEM_SHARED_NATIVE_EMPLOYER",
        "request_timeout": 10,
        "rate_limit": 30,
        "concurrency": 1,
    }
