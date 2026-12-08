"""Applicant timezone eligibility remains unresolved geography, regardless of zone name."""
from copy import deepcopy

import pytest

from services.discovery.search_semantics import classify_location, evaluate_search


def evidence(description):
    location = "Remote, United States"
    attributes = classify_location(location, description)
    value = {"location": location, "description": description,
             "remote_type": attributes["remote_type"], "attributes": attributes}
    before = deepcopy(value)
    result = evaluate_search({"remote": "REQUIRED", "remote_residence_state": "OK"}, value)
    assert value == before
    return result


@pytest.mark.parametrize("zone", ["GMT", "UTC", "Central European", "GMT+01:00"])
@pytest.mark.parametrize("spelling", ["time zone", "time-zone", "timezone"])
@pytest.mark.parametrize("template", [
    "Candidates based in the {zone} {spelling} may apply.",
    "Applicants in the {zone} {spelling} are eligible.",
    "{zone} {spelling} applicants will be considered.",
])
def test_explicit_applicant_timezone_rules_do_not_inherit_us_eligibility(zone, spelling, template):
    result = evidence("Remote within the United States. " + template.format(zone=zone, spelling=spelling))
    assert result["remote_residence"] == {"state": "OK", "status": "UNKNOWN"}
    assert not result["matched"]
    assert "REMOTE_RESIDENCE_UNKNOWN" in result["reasons"]


@pytest.mark.parametrize("description", [
    "Collaboration hours overlap the GMT time zone.",
    "We collaborate with teams in the Central European timezone.",
    "Working hours follow UTC.",
    "Applicants may work the GMT time zone collaboration hours.",
    "Candidates in good standing may apply. Collaboration hours follow GMT timezone.",
])
def test_collaboration_hours_alone_do_not_restrict_residence(description):
    result = evidence("Remote within the United States. " + description)
    assert result["remote_residence"] == {"state": "OK", "status": "ELIGIBLE"}
    assert result["matched"]


def test_unclosed_repeated_applicant_clauses_do_not_create_eligibility_rules():
    result = evidence("Remote within the United States. " + "Candidates in GMT timezone " * 2000)
    assert result["remote_residence"]["status"] == "ELIGIBLE"


@pytest.mark.parametrize("description", [
    "Candidates in GMT timezone cannot apply.",
    "GMT timezone applicants are not eligible.",
    "Applicants in the Central European time zone aren't eligible.",
    "Applicants in UTC timezone are ineligible.",
    "GMT time-zone applicants cannot apply.",
    "Applicants in GMT timezone may not apply.",
])
def test_explicit_timezone_exclusions_do_not_confirm_unrelated_state_eligibility(description):
    result = evidence("Remote within the United States. " + description)
    assert result["remote_residence"] == {"state": "OK", "status": "UNKNOWN"}
    assert not result["matched"]
