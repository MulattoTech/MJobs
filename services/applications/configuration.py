"""Validated deployment settings for the existing submission admission policy."""

import os
import re

from packages.domain.safety import Policy


MINIMUM_MATCH_SETTING_NAME = "MJOBS_SUBMISSION_MINIMUM_MATCH_SCORE"

_LIMITS = {
    "hourly_limit": ("MJOBS_SUBMISSION_HOURLY_LIMIT", "3"),
    "daily_limit": ("MJOBS_SUBMISSION_DAILY_LIMIT", "10"),
    "company_limit": ("MJOBS_SUBMISSION_COMPANY_LIMIT", "1"),
}


def configured_submission_policy(environ=None) -> Policy:
    """Read bounded decimal limits; configuration cannot enable external submission."""
    environment = os.environ if environ is None else environ
    limits = {}
    for field, (name, default) in _LIMITS.items():
        value = environment.get(name, default)
        if (not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,5}", value)
                or int(value) > 10000):
            raise ValueError(f"{name}_INVALID")
        limits[field] = int(value)
    minimum_match = environment.get(MINIMUM_MATCH_SETTING_NAME, "80")
    if (not isinstance(minimum_match, str)
            or not re.fullmatch(r"[0-9]{1,3}", minimum_match)
            or int(minimum_match) > 100):
        raise ValueError(f"{MINIMUM_MATCH_SETTING_NAME}_INVALID")
    return Policy(external_submissions_enabled=False,
                  minimum_match=int(minimum_match), **limits)
