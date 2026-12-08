"""Saved Jobs filter edits retain their original evaluation basis unless explicitly replaced."""
from copy import deepcopy

import pytest

from packages.persistence.store import Store
from services.discovery.search_profiles import get_search_profile, save_search_profile
from tests.unit.test_search_history_service import PROFILE


FILTERS = {"q": "", "remote_type": "HYBRID", "provider": "", "sort": "title"}
SEARCH = {"id": "saved-view", "profile_id": "fixture", "name": "Saved view", "enabled": False}


@pytest.fixture
def store(tmp_path):
    value = Store(f"sqlite:///{(tmp_path / 'filters.db').as_posix()}")
    value.migrate()
    value.save_profile(dict(PROFILE))
    value.save_profile({**PROFILE, "id": "other"})
    try:
        yield value
    finally:
        value.engine.dispose()


@pytest.mark.parametrize("basis", ["STORED", "EVALUATED"])
def test_filter_update_without_basis_preserves_existing_choice_and_other_updates(store, basis):
    save_search_profile(store, {**SEARCH, "job_filters": {**FILTERS, "arrangement_basis": basis}})
    update = {**SEARCH, "job_filters": {**FILTERS, "q": "administrator", "sort": "newest"}}
    before_request = deepcopy(update)
    save_search_profile(store, update)
    stored = get_search_profile(store, SEARCH["id"])["criteria"]["job_filters"]
    assert stored["arrangement_basis"] == basis
    assert (stored["q"], stored["sort"]) == ("administrator", "newest")
    assert update == before_request


@pytest.mark.parametrize("basis,replacement", [("EVALUATED", "STORED"), ("STORED", "EVALUATED")])
def test_explicit_basis_replacement_remains_available(store, basis, replacement):
    save_search_profile(store, {**SEARCH, "job_filters": {**FILTERS, "arrangement_basis": basis}})
    save_search_profile(store, {**SEARCH, "job_filters": {**FILTERS, "arrangement_basis": replacement}})
    assert get_search_profile(store, SEARCH["id"])["criteria"]["job_filters"]["arrangement_basis"] == replacement


def test_omitted_filters_preserve_basis_and_explicit_null_removes_the_snapshot(store):
    save_search_profile(store, {**SEARCH, "job_filters": {**FILTERS, "arrangement_basis": "EVALUATED"}})
    save_search_profile(store, {**SEARCH, "name": "Renamed"})
    assert get_search_profile(store, SEARCH["id"])["criteria"]["job_filters"]["arrangement_basis"] == "EVALUATED"
    save_search_profile(store, {**SEARCH, "job_filters": None})
    assert "job_filters" not in get_search_profile(store, SEARCH["id"])["criteria"]


def test_legacy_snapshot_without_basis_remains_legacy_after_filter_update(store):
    save_search_profile(store, {**SEARCH, "job_filters": FILTERS})
    save_search_profile(store, {**SEARCH, "job_filters": {**FILTERS, "q": "administrator"}})
    assert "arrangement_basis" not in get_search_profile(store, SEARCH["id"])["criteria"]["job_filters"]


@pytest.mark.parametrize("change", [
    {"profile_id": "other", "job_filters": {**FILTERS, "arrangement_basis": "STORED"}},
    {"job_filters": {**FILTERS, "arrangement_basis": "UNKNOWN"}},
    {"enabled": True, "job_filters": FILTERS},
])
def test_rejected_owner_basis_and_scheduling_changes_leave_saved_view_unchanged(store, change):
    save_search_profile(store, {**SEARCH, "job_filters": {**FILTERS, "arrangement_basis": "EVALUATED"}})
    before = get_search_profile(store, SEARCH["id"])
    with pytest.raises(ValueError):
        save_search_profile(store, {**SEARCH, **change})
    assert get_search_profile(store, SEARCH["id"]) == before
