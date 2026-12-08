"""Explicit local geography must outrank conflicting saved metadata."""
from copy import deepcopy

import pytest

from services.discovery.search_semantics import evaluate_search


def job(location, arrangement="HYBRID", **attributes):
    return {
        "title": "Systems administrator", "description": "",
        "location": location, "remote_type": arrangement,
        "attributes": {"city": "Austin", "state": "TX", "country": "US", **attributes},
    }


@pytest.mark.parametrize("arrangement", ["HYBRID", "ONSITE"])
@pytest.mark.parametrize("location", [
    "Toronto, ON", "Toronto, ON, Canada", "Austin, XX",
    "Austin, TX; Toronto, ON", "Austin, TX / Toronto, ON",
    "Austin, TX | Seattle, WA", "Austin, TX, Seattle, WA",
    "Austin, TX, Canada", "Austin, Texas, Canada",
    "Austin, TX extra", "Austin, TX 78701 extra", "Austin, TX (Hiring)",
    "Austin, Texas extra", "Austin, Texas (Hiring)",
    "Austin, Texas | Seattle, Washington", "Durant, Oklahoma, Hiring",
    "Austin, Texas; Toronto, Ontario", "Austin, Texas / Seattle, Washington",
    "Austin, Texas, Seattle, Washington", "Raleigh, North Carolina extra",
    "Austin, Texas 78701 extra", "Toronto, Ontario", "Paris, France",
])
def test_explicit_ambiguous_or_foreign_locality_cannot_use_conflicting_metadata(location, arrangement):
    value = job(location, arrangement)
    before = deepcopy(value)
    result = evaluate_search(
        {"states": ["TX"], "cities": ["Austin"], "work_arrangements": [arrangement]}, value,
    )
    assert result["matched"] is False
    assert "STATES_MISMATCH" in result["reasons"]
    assert "CITIES_MISMATCH" in result["reasons"]
    assert value == before


@pytest.mark.parametrize("location", [
    "Durant, OK", "Durant, Oklahoma", "Durant, OK (Hybrid)",
    "Durant, Oklahoma 74701-1234 (Hybrid)", "Durant, OK 74701 (Hybrid)",
    "Hybrid - Durant, OK", "Hybrid, Durant, Oklahoma",
    "On-site: Durant, Oklahoma", "Durant OK", "Durant OK 74701",
    "Durant, OK, United States", "Durant, OK 74701, U.S.",
    "Durant, OK (Hybrid), USA", "Durant, Oklahoma, United States of America",
])
def test_supported_complete_us_localities_still_override_conflicting_metadata(location):
    value = job(location)
    before = deepcopy(value)
    result = evaluate_search(
        {"states": ["OK"], "cities": ["Durant"], "work_arrangements": ["HYBRID"]}, value,
    )
    assert result["matched"] is True, result
    assert value == before


@pytest.mark.parametrize("location", [
    "", "Unknown", "Location unavailable", "Austin",
    "Hybrid, Unknown", "On-site, Location unavailable", "Unknown, USA",
])
def test_missing_explicit_locality_keeps_structured_fallback(location):
    assert evaluate_search({"states": ["TX"], "cities": ["Austin"]}, job(location))["matched"]


@pytest.mark.parametrize("location", ["NY", "On-site - NY", "NY (On-site)"])
def test_state_only_scope_is_preserved_without_inventing_a_city(location):
    value = job(location, "ONSITE", city="NY", state="NY")
    assert evaluate_search({"states": ["NY"], "work_arrangements": ["ONSITE"]}, value)["matched"]
    assert not evaluate_search({"states": ["NY"], "cities": ["NY"]}, value)["matched"]


def test_a_complete_other_us_locality_does_not_fall_back_to_a_matching_state():
    result = evaluate_search({"states": ["TX"], "cities": ["Austin"]}, job("Austin, WA"))
    assert not result["matched"]
    assert "STATES_MISMATCH" in result["reasons"]


def test_locality_guard_does_not_turn_remote_geography_into_local_matching_policy():
    value = job("Remote, United States", "REMOTE_US")
    assert evaluate_search({"remote": "REQUIRED", "states": ["TX"], "cities": ["Austin"]}, value)["matched"]


@pytest.mark.parametrize("location", [
    "Raleigh, North Carolina", "Raleigh, North Carolina 27601 (Hybrid)",
    "Hybrid - Raleigh, North Carolina, United States",
    "Raleigh, North Carolina (On-site), USA",
])
def test_supported_multiword_full_state_names_remain_complete_localities(location):
    value = job(location)
    assert evaluate_search({"states": ["NC"], "cities": ["Raleigh"]}, value)["matched"]
