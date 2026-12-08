"""Retain valid legacy receipts without widening saved-search identity rules."""
from copy import deepcopy

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from apps.api.search_history import create_search_history_router
from packages.persistence import models as m
from packages.persistence.store import Store, identity
from services.discovery.search_history import record_search_history
from tests.integration.test_spine import PROFILE


LEGACY_LABELS = [
    "legacy\x7fsearch", "\x7flegacy", "legacy\x7f", "\x7f", "x" * 127 + "\x7f",
]


@pytest.fixture
def history(tmp_path):
    store = Store(f"sqlite:///{(tmp_path / 'history.db').as_posix()}")
    store.migrate()
    store.bind_workspace_mode("FIXTURE")
    store.save_profile(deepcopy(PROFILE))
    store.save_profile({**PROFILE, "id": "other", "email": "other@example.test"})
    yield store
    store.engine.dispose()


def receipt(run_id, label, owner="fixture", day="09"):
    value = {
        "run_id": run_id, "profile_id": owner, "source": "fixture-feed",
        "query": "Synthetic role", "filters": {"states": ["TX"]},
        "started_at": f"2026-10-{day}T11:55:00.000000+00:00",
        "finished_at": f"2026-10-{day}T12:00:00.000000+00:00",
        "status": "COMPLETED", "results": 3, "new_jobs": 1, "duplicates": 1,
        "errors": ["Synthetic retained warning"],
        "posting_activity": {"new": 1, "unchanged": 1, "updated": 1},
    }
    if label is not None:
        value["search_profile_id"] = label
    return value


def insert_legacy(store, run):
    # The historical writer normalized ordinary fields but admitted DEL labels.
    # Seed its durable receipt directly; current writers must continue rejecting it.
    with store.engine.begin() as connection:
        connection.execute(m.audit.insert().values(
            id=identity("search-history", run["profile_id"], run["run_id"]),
            entity_id=run["profile_id"], action=f"SEARCH_RUN_{run['status']}",
            payload=run, timestamp=run["finished_at"],
        ))


def audit_bytes(store):
    with store.engine.connect() as connection:
        return connection.execute(select(
            m.audit.c.id, m.audit.c.entity_id, m.audit.c.action,
            func.hex(m.audit.c.payload), m.audit.c.timestamp,
        ).order_by(m.audit.c.id)).all()


def client(store, lister=None):
    app = FastAPI()
    app.include_router(create_search_history_router(store, history_lister=lister))
    return TestClient(app)


def projected(run, *, omit_label=False):
    result = {
        key: value for key, value in run.items()
        if key != "run_id" and not (omit_label and key == "search_profile_id")
    }
    return {**result, "id": run["run_id"]}


@pytest.mark.parametrize("label", LEGACY_LABELS)
def test_legacy_del_label_cannot_block_unscoped_history_or_change_audit_bytes(history, label):
    legacy = receipt("legacy-run", label)
    legacy.pop("posting_activity")
    insert_legacy(history, legacy)
    valid = record_search_history(history, receipt("valid-run", "current-search", day="08"))
    foreign = receipt("foreign-run", label, owner="other")
    foreign.pop("posting_activity")
    insert_legacy(history, foreign)
    before = audit_bytes(history)

    with client(history) as api:
        first = api.get("/profiles/fixture/search-history", params={"limit": 1})
        assert first.status_code == 200, first.text
        page = first.json()
        assert page["profile_id"] == "fixture"
        assert page["items"] == [projected(legacy, omit_label=True)]
        assert "search_profile_id" not in page["items"][0]
        assert isinstance(page["next_cursor"], str)
        assert len(page["next_cursor"]) <= 512

        second = api.get("/profiles/fixture/search-history", params={
            "limit": 1, "cursor": page["next_cursor"],
        })
        assert second.status_code == 200, second.text
        assert second.json() == {
            "profile_id": "fixture", "items": [projected(valid)], "next_cursor": None,
        }
        other = api.get("/profiles/other/search-history")
        assert other.status_code == 200, other.text
        assert other.json()["items"] == [projected(foreign, omit_label=True)]
        wrong_owner_cursor = api.get("/profiles/other/search-history", params={
            "cursor": page["next_cursor"],
        })
        assert wrong_owner_cursor.status_code == 422

    assert audit_bytes(history) == before


@pytest.mark.parametrize("label", ["current-search", " current-search ", "\U0001f680" * 128, None])
def test_current_labels_and_unlabeled_receipts_keep_their_exact_projection(history, label):
    saved = record_search_history(history, receipt("valid-run", label))
    before = audit_bytes(history)
    with client(history) as api:
        response = api.get("/profiles/fixture/search-history")
        assert response.status_code == 200, response.text
        assert response.json() == {
            "profile_id": "fixture", "items": [projected(saved)], "next_cursor": None,
        }
        if label is not None:
            scoped = api.get("/profiles/fixture/search-history", params={"search_profile_id": label})
            assert scoped.status_code == 200, scoped.text
            assert scoped.json()["items"] == [projected(saved)]
            foreign = api.get("/profiles/other/search-history", params={"search_profile_id": label})
            assert foreign.status_code == 200
            assert foreign.json()["items"] == []
    assert audit_bytes(history) == before


@pytest.mark.parametrize("label", LEGACY_LABELS)
def test_new_del_writes_and_scoped_requests_remain_invalid(history, label):
    before = audit_bytes(history)
    with pytest.raises(ValueError, match="SEARCH_HISTORY_SEARCH_PROFILE_ID_INVALID"):
        record_search_history(history, receipt("new-run", label))
    with client(history) as api:
        response = api.get("/profiles/fixture/search-history", params={"search_profile_id": label})
        assert response.status_code == 422
    assert audit_bytes(history) == before


def lister_for(run):
    def list_history(_store, owner, **_options):
        return {"profile_id": owner, "runs": [run], "next_cursor": None}
    return list_history


@pytest.mark.parametrize("label", [
    "", " ", 7, False, "bad\x00label", "bad\x7f\x00label",
    "bad\x7f\ud800label", " padded\x7flabel ", "x" * 128 + "\x7f",
])
def test_nonlegacy_or_malformed_labels_still_fail_closed(history, label):
    before = audit_bytes(history)
    with client(history, lister_for(receipt("bad-run", label))) as api:
        response = api.get("/profiles/fixture/search-history")
        assert response.status_code == 500
        assert response.json() == {"detail": {"code": "SEARCH_HISTORY_RESPONSE_INVALID"}}
    assert audit_bytes(history) == before


def test_legacy_label_never_relaxes_the_receipt_owner_guard(history):
    run = receipt("foreign-secret-run", "legacy\x7fsearch", owner="other")
    before = audit_bytes(history)
    with client(history, lister_for(run)) as api:
        response = api.get("/profiles/fixture/search-history")
        assert response.status_code == 500
        assert response.json() == {"detail": {"code": "SEARCH_HISTORY_SCOPE_MISMATCH"}}
        assert "foreign-secret-run" not in response.text
    assert audit_bytes(history) == before


def test_valid_scoped_request_cannot_receive_an_unavailable_legacy_label(history):
    before = audit_bytes(history)
    with client(history, lister_for(receipt("legacy-run", "legacy\x7fsearch"))) as api:
        response = api.get("/profiles/fixture/search-history", params={
            "search_profile_id": "current-search",
        })
        assert response.status_code == 500
        assert response.json() == {"detail": {"code": "SEARCH_HISTORY_RESPONSE_INVALID"}}
    assert audit_bytes(history) == before


@pytest.mark.parametrize("override", [
    {"results": True}, {"filters": "not a mapping"}, {"errors": [7]},
    {"posting_activity": {"new": 1, "unchanged": 1, "updated": 7}},
    {"status": "FAILED"},
])
def test_legacy_projection_does_not_drop_or_relax_other_malformed_receipt_fields(history, override):
    run = {**receipt("bad-run", "legacy\x7fsearch"), **override}
    before = audit_bytes(history)
    with client(history, lister_for(run)) as api:
        response = api.get("/profiles/fixture/search-history")
        assert response.status_code == 500
        assert response.json() == {"detail": {"code": "SEARCH_HISTORY_RESPONSE_INVALID"}}
    assert audit_bytes(history) == before
