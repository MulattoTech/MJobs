"""Historical cursor and immutable-receipt compatibility at the real Store boundary."""
import base64
import hashlib
import json

import pytest
from sqlalchemy import select

from packages.persistence import models as m
from packages.persistence.store import Store
from services.discovery.search_history import list_search_history, record_search_history
from services.discovery.search_profiles import save_search_profile
from tests.unit.test_search_history_service import PROFILE


@pytest.fixture
def store(tmp_path):
    value = Store(f"sqlite:///{(tmp_path / 'history.db').as_posix()}")
    value.migrate()
    value.save_profile(dict(PROFILE))
    value.save_profile({**PROFILE, "id": "other"})
    try:
        yield value
    finally:
        value.engine.dispose()


def run(run_id, *, owner="fixture", search_id=None, finished_at="2026-10-09T10:01:00Z"):
    value = {
        "run_id": run_id, "profile_id": owner, "source": "fixture-source",
        "query": "systems administrator", "filters": {"remote": "REQUIRED"},
        "started_at": "2026-10-09T10:00:00Z", "finished_at": finished_at,
        "status": "COMPLETED", "results": 4, "new_jobs": 2,
        "duplicates": 2, "errors": [],
    }
    if search_id is not None:
        value["search_profile_id"] = search_id
    return value


def rows(store):
    with store.engine.connect() as connection:
        return [dict(row) for row in connection.execute(
            select(m.audit).order_by(m.audit.c.id),
        ).mappings()]


def encode(fields):
    return base64.urlsafe_b64encode(json.dumps(
        fields, sort_keys=True, separators=(",", ":"),
    ).encode()).decode().rstrip("=")


def raw_id_binding(owner, search_id):
    # This is the exact serialized format emitted by the historical service.
    return hashlib.sha256(json.dumps(
        [owner, search_id], separators=(",", ":"),
    ).encode("ascii")).hexdigest()


@pytest.mark.parametrize("owner,search_id,format_name", [
    ("fixture", " infra ", "current"),
    ("fixture", " infra ", "raw-id"),
    ("fixture", " infra ", "legacy-fields"),
    ("\U0001f680" * 128, " " + "\U0001f680" * 126 + " ", "current"),
    ("\U0001f680" * 128, " " + "\U0001f680" * 126 + " ", "raw-id"),
])
def test_historical_cursor_formats_continue_exact_owner_receipts(store, owner, search_id, format_name):
    if owner != "fixture":
        store.save_profile({**PROFILE, "id": owner})
    for identifier, stamp in (("old", "2026-10-09T10:01:00Z"), ("new", "2026-10-09T10:02:00Z")):
        record_search_history(store, run(identifier, owner=owner, search_id=search_id, finished_at=stamp))
    first = list_search_history(store, owner, limit=1, search_profile_id=search_id)
    assert [value["run_id"] for value in first["runs"]] == ["new"]
    cursor = first["next_cursor"]
    fields = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    if format_name == "raw-id":
        fields["scope"] = raw_id_binding(owner, search_id)
        cursor = encode(fields)
    elif format_name == "legacy-fields":
        fields.pop("scope")
        fields.update(profile_id=owner, search_scope=hashlib.sha256(search_id.encode()).hexdigest())
        cursor = encode(fields)
    assert len(cursor) <= 512
    before = rows(store)
    page = list_search_history(store, owner, limit=1, cursor=cursor, search_profile_id=search_id)
    assert [(value["run_id"], value["profile_id"], value["search_profile_id"])
            for value in page["runs"]] == [("old", owner, search_id)]
    assert page["next_cursor"] is None
    assert rows(store) == before


@pytest.mark.parametrize("case", [
    "other-owner", "other-search", "trimmed-search", "unscoped", "missing-anchor",
    "wrong-time", "peer-anchor", "other-search-anchor", "non-search-anchor",
    "malformed", "oversized",
])
def test_raw_id_cursor_keeps_all_owner_scope_and_anchor_guards(store, case):
    search_id = " infra "
    for identifier, owner, saved, stamp in (
        ("old", "fixture", search_id, "2026-10-09T10:01:00Z"),
        ("new", "fixture", search_id, "2026-10-09T10:02:00Z"),
        ("beta", "fixture", "beta", "2026-10-09T10:03:00Z"),
        ("peer", "other", search_id, "2026-10-09T10:04:00Z"),
    ):
        record_search_history(store, run(identifier, owner=owner, search_id=saved, finished_at=stamp))
    by_run = {row["payload"]["run_id"]: row for row in rows(store) if "run_id" in row["payload"]}
    with store.engine.begin() as connection:
        connection.execute(m.audit.insert(), {
            "id": "f" * 64, "entity_id": "fixture", "action": "NON_SEARCH_FIXTURE",
            "payload": {"search_profile_id": search_id}, "timestamp": "2026-10-09T10:05:00.000000+00:00",
        })
    fields = {"scope": raw_id_binding("fixture", search_id),
              "id": by_run["new"]["id"], "timestamp": by_run["new"]["timestamp"]}
    owner, requested_search = "fixture", search_id
    if case == "other-owner":
        owner = "other"
    elif case == "other-search":
        requested_search = "beta"
    elif case == "trimmed-search":
        requested_search = search_id.strip()
    elif case == "unscoped":
        requested_search = None
    elif case == "missing-anchor":
        fields["id"] = "0" * 64
    elif case == "wrong-time":
        fields["timestamp"] = "2026-10-09T10:02:01Z"
    elif case in ("peer-anchor", "other-search-anchor"):
        anchor = by_run["peer" if case == "peer-anchor" else "beta"]
        fields.update({key: anchor[key] for key in ("id", "timestamp")})
    elif case == "non-search-anchor":
        fields.update(id="f" * 64, timestamp="2026-10-09T10:05:00Z")
    cursor = encode(fields)
    if case == "malformed":
        cursor += "!"
    elif case == "oversized":
        cursor = "x" * 513
    before = rows(store)
    with pytest.raises(ValueError, match="^SEARCH_HISTORY_CURSOR_INVALID$"):
        list_search_history(store, owner, cursor=cursor, search_profile_id=requested_search)
    assert rows(store) == before


@pytest.mark.parametrize("search_id", ["owned-search", " infra "])
def test_identical_legacy_receipt_replay_returns_original_without_attribution(store, search_id):
    save_search_profile(store, {"id": search_id, "profile_id": "fixture", "name": "Owned search"})
    original = record_search_history(store, run("legacy"))
    before = rows(store)
    replay = record_search_history(store, run("legacy", search_id=search_id))
    assert replay == original
    assert "search_profile_id" not in replay
    assert list_search_history(store, "fixture")["runs"] == [original]
    assert list_search_history(store, "fixture", search_profile_id=search_id)["runs"] == []
    assert list_search_history(store, "other")["runs"] == []
    assert rows(store) == before


@pytest.mark.parametrize("change", [
    {"source": "changed-source"}, {"query": "changed query"}, {"results": 5},
    {"finished_at": "2026-10-09T10:03:00Z"}, {"status": "FAILED"},
    {"posting_activity": {"new": 1, "unchanged": 2, "updated": 1}},
    {"campaign_id": "owned-search", "campaign_snapshot": {
        "id": "owned-search", "name": "Owned campaign", "criteria": {},
        "source_ids": ["fixture-source"], "updated_at": "2026-10-09T09:00:00Z",
    }},
])
def test_legacy_receipt_replay_does_not_ignore_any_other_changed_data(store, change):
    record_search_history(store, run("legacy"))
    before = rows(store)
    with pytest.raises(ValueError, match="^SEARCH_HISTORY_RUN_CONFLICT$"):
        record_search_history(store, {**run("legacy", search_id="owned-search"), **change})
    assert rows(store) == before


@pytest.mark.parametrize("search_id", [None, "different-search"])
def test_legacy_allowance_cannot_remove_or_replace_an_existing_search_identity(store, search_id):
    original = record_search_history(store, run("labeled", search_id="owned-search"))
    before = rows(store)
    with pytest.raises(ValueError, match="^SEARCH_HISTORY_RUN_CONFLICT$"):
        record_search_history(store, run("labeled", search_id=search_id))
    assert list_search_history(store, "fixture")["runs"] == [original]
    assert rows(store) == before


def test_legacy_replay_does_not_return_or_relabel_a_peer_owners_receipt(store):
    original = record_search_history(store, run("same-run"))
    other = record_search_history(store, run("same-run", owner="other", search_id="other-search"))
    assert other["profile_id"] == "other" and other["search_profile_id"] == "other-search"
    assert list_search_history(store, "fixture")["runs"] == [original]
    assert list_search_history(store, "fixture", search_profile_id="other-search")["runs"] == []
    assert list_search_history(store, "other")["runs"] == [other]
