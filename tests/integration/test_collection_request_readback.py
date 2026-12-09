"""Exact collection admission readback is bounded before history pagination."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from apps.api.main import ProfileInput, create_app
from packages.persistence import models as m
from packages.persistence.store import Store
from services.operations.progress import operation_public_record

AT = "2026-12-01T00:00:00+00:00"


@pytest.fixture
def fixture(tmp_path: Path):
    store = Store(f"sqlite:///{(tmp_path / 'collection.db').as_posix()}")
    store.migrate()
    store.bind_workspace_mode("FIXTURE")
    for profile_id in ("profile-a", "profile-b", " profile-a "):
        store.save_profile({
            "id": profile_id, "name": "Synthetic profile",
            "email": "synthetic@example.invalid", "answers": [], "facts": [],
        })
    client = TestClient(create_app(
        store, "http://127.0.0.1:1", tmp_path, "redis://127.0.0.1:1/0",
        operation_mode="FIXTURE",
    ))
    try:
        yield store, client
    finally:
        client.close()
        store.engine.dispose()


def seed(store, identifier, *, request_id="request-a", profile_id="profile-a",
         kind="DISCOVER", updated_at=AT, state="COMPLETED", params=None,
         recovery_metadata=None, error=None):
    with store.engine.begin() as connection:
        connection.execute(m.operations.insert().values(
            id=identifier, kind=kind, entity_id=profile_id,
            params={"request_id": request_id, "source_id": "source-a",
                    "search_profile_id": "search-a", **(params or {})},
            state=state, updated_at=updated_at, recovery_metadata=recovery_metadata,
            error=error,
        ))


def snapshot(store):
    with store.engine.connect() as connection:
        return {
            table.name: [dict(row) for row in connection.execute(
                select(table).order_by(*table.primary_key.columns)).mappings()]
            for table in (m.operations, m.audit)
        }


def read(fixture, params=None, *, status=200):
    store, client = fixture
    before = snapshot(store)
    response = client.get("/operations", params=params)
    assert response.status_code == status, response.text
    assert snapshot(store) == before, "Request reconciliation must not mutate persisted state"
    return response.json()


def ids(body):
    return [row["id"] for row in body["operations"]]


def test_exact_request_is_found_behind_more_than_one_hundred_newer_operations(fixture):
    store, _ = fixture
    seed(store, "old-original")
    for index in range(125):
        seed(store, f"newer-{index}", request_id=f"newer-request-{index}",
             updated_at="2026-12-02T00:00:00+00:00")
    latest = read(fixture, {"profile_id": "profile-a"})
    assert len(latest["operations"]) == 100
    assert "old-original" not in ids(latest)
    exact = read(fixture, {"profile_id": "profile-a", "request_id": "request-a"})
    assert ids(exact) == ["old-original"]


def test_request_selector_excludes_other_profile_kind_and_coercible_json_values(fixture):
    store, _ = fixture
    seed(store, "original", request_id="123")
    seed(store, "foreign-profile", request_id="123", profile_id="profile-b")
    seed(store, "wrong-kind", request_id="123", kind="PREPARE")
    seed(store, "numeric-json", request_id=123)
    seed(store, "array-json", request_id=["123"])
    seed(store, "object-json", request_id={"request_id": "123"})
    seed(store, "null-json", request_id=None)
    seed(store, "prefix-request", request_id="123-other")
    seed(store, "prefix-profile", request_id="123", profile_id="profile-a-other")
    seed(store, "padded-profile", request_id="123", profile_id=" profile-a ")
    assert ids(read(fixture, {"profile_id": "profile-a", "request_id": "123"})) == ["original"]


def test_request_selector_preserves_significant_profile_spaces(fixture):
    store, _ = fixture
    seed(store, "raw-profile", profile_id=" profile-a ")
    seed(store, "different-trimmed-profile")
    assert ids(read(fixture, {"profile_id": " profile-a ", "request_id": "request-a"})) == ["raw-profile"]


def test_two_matches_are_returned_to_preserve_ambiguity_and_cap_larger_sets(fixture):
    store, _ = fixture
    seed(store, "duplicate-a")
    seed(store, "duplicate-b", updated_at="2026-12-02T00:00:00+00:00")
    query = {"profile_id": "profile-a", "request_id": "request-a"}
    assert ids(read(fixture, query)) == ["duplicate-b", "duplicate-a"]
    seed(store, "duplicate-c", updated_at="2026-12-03T00:00:00+00:00")
    assert ids(read(fixture, query)) == ["duplicate-c", "duplicate-b"]


def test_unknown_request_returns_empty_without_falling_back_to_recent_history(fixture):
    store, _ = fixture
    seed(store, "unrelated")
    assert read(fixture, {"profile_id": "profile-a", "request_id": "missing"}) == {"operations": []}


def test_exact_request_uses_the_existing_public_sanitized_serializer(fixture):
    store, _ = fixture
    seed(store, "original", params={"resume_result": {"secret": "SYNTHETIC_PRIVATE_VALUE"}},
         recovery_metadata={"manual_auth_owner": "SYNTHETIC_OWNER", "action": "READBACK"},
         error="CONTROL_UNAVAILABLE")
    body = read(fixture, {"profile_id": "profile-a", "request_id": "request-a"})
    with store.engine.connect() as connection:
        expected = operation_public_record(connection.execute(select(m.operations)).mappings().one())
    assert body == {"operations": [expected]}
    assert "resume_result" not in body["operations"][0]["params"]
    assert "manual_auth_owner" not in body["operations"][0]["recovery_metadata"]


def test_default_queue_counts_and_held_manual_auth_append_are_unchanged(fixture):
    store, _ = fixture
    seed(store, "held-browser", kind="MANUAL_AUTH", state="BLOCKED",
         error="BROWSER_RELEASE_UNCONFIRMED")
    seed(store, "running-browser", kind="MANUAL_AUTH", state="RUNNING")
    for index in range(101):
        seed(store, f"recent-{index}", request_id=f"recent-{index}", state="QUEUED",
             updated_at="2026-12-02T00:00:00+00:00")
    seed(store, "foreign-running", profile_id="profile-b", state="RUNNING")
    default = read(fixture, {"profile_id": "profile-a"})
    assert len(default["operations"]) == 102
    assert {"held-browser", "running-browser"} <= set(ids(default))
    assert "foreign-running" not in ids(default)
    assert default["queue_depth"] == {"queued": 101, "running": 1, "total": 102}
    assert read(fixture)["queue_depth"] == {"queued": 101, "running": 2, "total": 103}


@pytest.mark.parametrize("request_id", ["r", "r" * 64, "request:/?&=+percent%unicode-\u2603"])
def test_request_selector_accepts_bounded_literal_identity(fixture, request_id):
    store, _ = fixture
    seed(store, "exact", request_id=request_id)
    assert ids(read(fixture, {"profile_id": "profile-a", "request_id": request_id})) == ["exact"]


@pytest.mark.parametrize("params", [
    {"request_id": "request-a"},
    {"request_id": "request-a", "profile_id": ""},
    {"request_id": "request-a", "profile_id": "   "},
    {"request_id": "request-a", "profile_id": "p" * 129},
    {"request_id": "request-a", "profile_id": "profile-\n"},
    {"request_id": "", "profile_id": "profile-a"},
    {"request_id": "   ", "profile_id": "profile-a"},
    {"request_id": " request-a", "profile_id": "profile-a"},
    {"request_id": "request-a ", "profile_id": "profile-a"},
    {"request_id": "r" * 65, "profile_id": "profile-a"},
    {"request_id": "request-\x00", "profile_id": "profile-a"},
    {"request_id": "request-\nvalue", "profile_id": "profile-a"},
    {"request_id": "request-\x7f", "profile_id": "profile-a"},
    [("profile_id", "profile-a"), ("request_id", "request-a"), ("request_id", "request-b")],
    [("profile_id", "profile-a"), ("profile_id", "profile-b"), ("request_id", "request-a")],
])
def test_malformed_or_ambiguous_selectors_are_rejected_without_echo_or_mutation(fixture, params):
    store, _ = fixture
    seed(store, "original")
    assert read(fixture, params, status=422) == {"detail": "COLLECTION_REQUEST_SELECTOR_INVALID"}

@pytest.mark.parametrize("profile_id", [
    "profile-\x7f-owner", "\U0001f680" * 65, "\U0001f680" * 128,
])
def test_exact_lookup_preserves_existing_profile_admission_contract(fixture, profile_id):
    store, _ = fixture
    accepted = ProfileInput(
        id=profile_id, name="Synthetic owner", email="owner@example.invalid",
    ).model_dump(mode="json")
    assert accepted["id"] == profile_id
    store.save_profile(accepted)
    seed(store, "accepted-original", profile_id=profile_id)
    assert ids(read(fixture, {"profile_id": profile_id, "request_id": "request-a"})) == ["accepted-original"]
