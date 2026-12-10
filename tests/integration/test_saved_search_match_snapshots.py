"""Isolated captured results; no selected endpoint or global score change."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sqlalchemy import event, func, select
from sqlalchemy.exc import NoResultFound
from sqlalchemy.sql.elements import quoted_name

from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.discovery.matching import build_explanation
from services.discovery.search_profiles import delete_search_profile, save_search_profile
from services.matching.selected_search_scoring import compose_selected_search_match
from tests.integration.test_spine import PROFILE


class SavedSearchMatchSnapshotTests(unittest.TestCase):
    def setUp(self):
        try:
            self.results = importlib.import_module("services.matching.saved_search_results")
        except ModuleNotFoundError as error:
            if error.name != "services.matching.saved_search_results":
                raise
            self.fail("Saved-search result persistence prerequisite is absent")
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-search-results-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = Store(f"sqlite:///{(self.root / 'results.db').as_posix()}")
        self.addCleanup(self.store.engine.dispose)
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        self.store.save_profile(deepcopy(PROFILE))
        self.store.save_profile({**deepcopy(PROFILE), "id": "other", "email": "other@example.test"})
        for search_id, profile_id in (("search-a", "fixture"), ("search-b", "fixture"), ("foreign", "other")):
            save_search_profile(self.store, {
                "id": search_id, "profile_id": profile_id, "name": search_id,
                "enabled": False, "source_ids": [], "remote": "ANY",
            })
        self._scoring("search-a", {"skills": 100, "ai_intensity": 0})
        self._scoring("search-b", {"skills": 0, "ai_intensity": 100})
        version = self.store.profile("fixture")["version"]
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {"id": "company", "name": "Synthetic Employer", "domain": "example.test"})
            for job_id in ("shared-job", "second-job"):
                upsert(connection, m.jobs, {
                    "id": job_id, "company_id": "company", "requisition": job_id,
                    "title": "Python Developer", "description": "Python is required.", "skills": ["Python"],
                    "location": "Remote", "remote_type": "REMOTE",
                    "attributes": {"specialized_signals": {"ai_intensity": {
                        "score": 30, "provenance": {"source": "job_metadata", "evidence_ref": "synthetic-signal"},
                    }}},
                })
                upsert(connection, m.matches, {
                    "id": "global-" + job_id, "job_id": job_id, "profile_id": "fixture",
                    "profile_version": version, "score": 47, "missing": [],
                    "components": {"preserve": "global baseline"},
                })
        self.at = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)

    def _scoring(self, search_id, weights, *, version="version-1"):
        with self.store.engine.begin() as connection:
            row = connection.execute(select(m.search_profiles).where(
                m.search_profiles.c.id == search_id,
            )).mappings().one()
            criteria = deepcopy(row["criteria"])
            criteria["role_scoring_profile"] = {
                "id": "scoring-" + search_id, "version": version, "schema_version": 1,
                "role_family": "Synthetic configured role", "weights": weights, "thresholds": {},
            }
            connection.execute(m.search_profiles.update().where(
                m.search_profiles.c.id == search_id,
            ).values(criteria=criteria))

    def _batch(self, search_id="search-a", jobs=("shared-job",)):
        context = self.results.capture_context(self.store, "fixture", search_id)
        profile = self.store.profile("fixture")
        with self.store.engine.connect() as connection:
            criteria = connection.execute(select(m.search_profiles.c.criteria).where(
                m.search_profiles.c.id == search_id,
            )).scalar_one()
            rows = list(connection.execute(select(m.jobs).where(m.jobs.c.id.in_(jobs))).mappings())
        output = []
        for row in rows:
            job = dict(row)
            legacy = build_explanation(job, profile)
            composed = compose_selected_search_match(job, legacy, criteria, candidate_profile=profile)
            output.append({
                "job_id": job["id"], "job_input_sha256": self.results.job_input_sha256(job),
                "score": composed["score"], "missing": legacy["missing"],
                "components": {**legacy["components"], "scoring_profile": composed["scoring_profile"],
                               "scoring_contributions": composed["scoring_contributions"]},
            })
        return context, output

    def _persist(self, request_id="request-a", search_id="search-a", *, at=None, jobs=("shared-job",)):
        context, rows = self._batch(search_id, jobs)
        return self.results.persist_captured_results(
            self.store, context=context, request_id=request_id, evaluated_at=at or self.at, results=rows,
        )

    def _non_result_state(self):
        ignored = {"selected_search_match_snapshots", "selected_search_match_results"}
        with self.store.engine.connect() as connection:
            return {
                table.name: sorted(json.dumps(dict(row), sort_keys=True, default=str)
                                   for row in connection.execute(select(table)).mappings())
                for table in m.metadata.sorted_tables if table.name not in ignored
            }

    def _counts(self):
        with self.store.engine.connect() as connection:
            return tuple(connection.scalar(select(func.count()).select_from(table))
                         for table in (m.selected_search_match_snapshots, m.selected_search_match_results))

    def test_existing_scorer_persists_overlapping_searches_without_global_changes(self):
        before = self._non_result_state()
        first = self._persist()
        second = self._persist("request-b", "search-b")
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertEqual(first["results"][0]["score"], 100)
        self.assertEqual(second["results"][0]["score"], 30)
        self.assertEqual(first["results"][0]["job_id"], second["results"][0]["job_id"])
        self.assertNotEqual(first["context"]["scoring_profile_id"], second["context"]["scoring_profile_id"])
        for search_id, expected in (("search-a", first), ("search-b", second)):
            actual = self.results.read_latest_captured_results(self.store, "fixture", search_id)
            self.assertEqual(actual, {key: value for key, value in expected.items() if key != "replayed"})
            self.assertEqual(actual["results"][0]["components"]["scoring_profile"]["profile_id"],
                             actual["context"]["scoring_profile_id"])
        self.assertEqual(self._counts(), (2, 2))
        self.assertEqual(self._non_result_state(), before)

    def test_same_configuration_in_two_searches_keeps_distinct_result_identity(self):
        with self.store.engine.begin() as connection:
            criteria = connection.execute(select(m.search_profiles.c.criteria).where(
                m.search_profiles.c.id == "search-a",
            )).scalar_one()
            connection.execute(m.search_profiles.update().where(
                m.search_profiles.c.id == "search-b",
            ).values(criteria=criteria))
        a, b = self._persist(), self._persist("request-b", "search-b")
        self.assertEqual(a["context"]["search_input_sha256"], b["context"]["search_input_sha256"])
        self.assertNotEqual(a["snapshot_id"], b["snapshot_id"])
        self.assertEqual(self._counts(), (2, 2))

    def test_exact_replay_after_edit_returns_prior_receipt_without_promoting(self):
        context, rows = self._batch()
        first = self._persist()
        newer = self._persist("newer", at=self.at + timedelta(seconds=1))
        self._scoring("search-a", {"skills": 0, "ai_intensity": 100}, version="edited")
        replay = self.results.persist_captured_results(
            self.store, context=context, request_id="request-a", evaluated_at=self.at, results=rows,
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["sequence"], first["sequence"])
        self.assertEqual(replay["snapshot_id"], first["snapshot_id"])
        self.assertEqual(self._counts(), (2, 2))
        with self.store.engine.connect() as connection:
            latest = connection.execute(select(m.selected_search_match_snapshots.c.id).where(
                m.selected_search_match_snapshots.c.search_profile_id == "search-a",
            ).order_by(m.selected_search_match_snapshots.c.sequence.desc()).limit(1)).scalar_one()
        self.assertEqual(latest, newer["snapshot_id"])
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")

    def test_reused_request_conflicts_on_scope_inputs_time_or_output(self):
        self._persist()
        context, rows = self._batch()
        cases = []
        changed = deepcopy(rows)
        changed[0]["score"] = 31
        cases.append((context, self.at, changed))
        cases.append((context, self.at + timedelta(seconds=1), rows))
        other_context, other_rows = self._batch("search-b")
        cases.append((other_context, self.at, other_rows))
        changed_context = deepcopy(context)
        changed_context["search_input_sha256"] = "a" * 64
        cases.append((changed_context, self.at, rows))
        for requested_context, at, requested_rows in cases:
            with self.subTest(context=requested_context["search_profile_id"], at=at):
                with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_REQUEST_CONFLICT"):
                    self.results.persist_captured_results(
                        self.store, context=requested_context, request_id="request-a", evaluated_at=at,
                        results=requested_rows,
                    )
        self.assertEqual(self._counts(), (1, 1))

    def test_revoked_profile_facts_block_stale_write_and_current_read(self):
        context, rows = self._batch()
        self._persist()
        changed = deepcopy(PROFILE)
        changed["facts"][0]["user_approved"] = False
        self.store.save_profile(changed)
        before = self._counts()
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.persist_captured_results(
                self.store, context=context, request_id="stale", evaluated_at=self.at + timedelta(seconds=1),
                results=rows,
            )
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        self.assertEqual(self._counts(), before)
        fresh = self._persist("fresh", at=self.at + timedelta(seconds=2))
        self.assertEqual(fresh["results"][0]["score"], 0)
        self.assertNotEqual(fresh["context"]["profile_version"], context["profile_version"])

    def test_criteria_and_scoring_edits_invalidate_captured_context(self):
        context, rows = self._batch()
        save_search_profile(self.store, {
            "id": "search-a", "profile_id": "fixture", "name": "Edited search",
            "include_titles": ["Different role"], "enabled": False,
        })
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.persist_captured_results(
                self.store, context=context, request_id="old-criteria", evaluated_at=self.at, results=rows,
            )
        next_context, next_rows = self._batch()
        # Even a malformed writer retaining the version cannot hide changed weights.
        self._scoring("search-a", {"skills": 0, "ai_intensity": 100})
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.persist_captured_results(
                self.store, context=next_context, request_id="old-weights", evaluated_at=self.at, results=next_rows,
            )
        self.assertEqual(self._counts(), (0, 0))

    def test_saved_jobs_filter_edit_invalidates_write_and_current_read(self):
        context, rows = self._batch()
        self._persist()
        save_search_profile(self.store, {
            "id": "search-a", "profile_id": "fixture", "name": "Search with saved facets",
            "enabled": False, "job_filters": {
                "q": "another role", "remote_type": "REMOTE", "provider": "", "sort": "score",
                "min_match_score": "80", "include_dismissed": True,
            },
        })
        current = self.results.capture_context(self.store, "fixture", "search-a")
        self.assertNotEqual(current["search_input_sha256"], context["search_input_sha256"])
        self.assertEqual(current["scoring_profile_sha256"], context["scoring_profile_sha256"])
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.persist_captured_results(
                self.store, context=context, request_id="old-filters",
                evaluated_at=self.at + timedelta(seconds=1), results=rows,
            )
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        self.assertEqual(self._counts(), (1, 1))

    def test_reverse_completion_and_equal_evaluation_cannot_replace_latest(self):
        context, rows = self._batch()
        newest = self._persist("newest", at=self.at + timedelta(seconds=2))
        for at in (self.at, self.at + timedelta(seconds=2)):
            with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_EVALUATION_NOT_NEWER"):
                self.results.persist_captured_results(
                    self.store, context=context, request_id="older", evaluated_at=at, results=rows,
                )
        self.assertEqual(self.results.read_latest_captured_results(
            self.store, "fixture", "search-a",
        )["snapshot_id"], newest["snapshot_id"])
        self.assertEqual(self._counts(), (1, 1))

    def test_latest_stale_batch_never_falls_back_to_an_older_matching_context(self):
        self._persist()
        original = self.results.capture_context(self.store, "fixture", "search-a")
        self._scoring("search-a", {"skills": 0, "ai_intensity": 100}, version="v2")
        self._persist("second", at=self.at + timedelta(seconds=1))
        self._scoring("search-a", {"skills": 100, "ai_intensity": 0})
        self.assertEqual(self.results.capture_context(self.store, "fixture", "search-a"), original)
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_CONTEXT_STALE"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        self.assertEqual(self._counts(), (2, 2))

    def test_job_hash_normalizes_string_column_keys_and_keeps_complete_row_identity(self):
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.jobs).where(
                m.jobs.c.id == "shared-job",
            )).mappings().one()
        plain = {str(key): value for key, value in dict(row).items()}
        encoded = json.dumps(plain, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":"), allow_nan=False).encode("utf-8")
        expected = hashlib.sha256(encoded).hexdigest()
        self.assertEqual(self.results.job_input_sha256(row), expected)
        quoted = {quoted_name(key, True): value for key, value in plain.items()}
        self.assertTrue(all(isinstance(key, str) and type(key) is not str for key in quoted))
        self.assertEqual(self.results.job_input_sha256(quoted), expected)
        self.assertNotEqual(self.results.job_input_sha256({
            **plain, "unrecognized_future_column": "still part of the complete row",
        }), expected)
        for invalid in ({**plain, 7: "nonstring column"},
                        {**plain, "attributes": {7: "nonstring nested JSON key"}}):
            with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_JSON_INVALID"):
                self.results.job_input_sha256(invalid)

    def test_job_input_changes_reject_new_publication_and_current_read(self):
        context, rows = self._batch()
        self._persist()
        with self.store.engine.begin() as connection:
            connection.execute(m.jobs.update().where(m.jobs.c.id == "shared-job").values(
                description="A materially changed saved role.",
            ))
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_JOB_INPUTS_STALE"):
            self.results.persist_captured_results(
                self.store, context=context, request_id="old-job", evaluated_at=self.at + timedelta(seconds=1),
                results=rows,
            )
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_JOB_INPUTS_STALE"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        self.assertEqual(self._counts(), (1, 1))

    def test_empty_completed_batch_is_distinct_from_no_result(self):
        self.assertIsNone(self.results.read_latest_captured_results(self.store, "fixture", "search-a"))
        context = self.results.capture_context(self.store, "fixture", "search-a")
        saved = self.results.persist_captured_results(
            self.store, context=context, request_id="empty", evaluated_at=self.at, results=[],
        )
        actual = self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        self.assertEqual(actual["snapshot_id"], saved["snapshot_id"])
        self.assertEqual(actual["results"], [])
        self.assertEqual(actual["result_count"], 0)
        self.assertEqual(self._counts(), (1, 0))

    def test_partial_insert_failure_rolls_back_parent_and_every_result(self):
        context, rows = self._batch(jobs=("shared-job", "second-job"))
        before = self._non_result_state()
        inserts = []

        def fail_result_insert(connection, cursor, statement, parameters, ctx, executemany):
            if statement.lstrip().upper().startswith("INSERT INTO SELECTED_SEARCH_MATCH_RESULTS"):
                inserts.append(statement)
                if len(inserts) == 2:
                    raise RuntimeError("synthetic interruption after first result insert")

        event.listen(self.store.engine, "before_cursor_execute", fail_result_insert)
        try:
            with patch.object(self.results, "_QUERY_CHUNK", 1), self.assertRaisesRegex(RuntimeError, "synthetic interruption"):
                self.results.persist_captured_results(
                    self.store, context=context, request_id="interrupted", evaluated_at=self.at, results=rows,
                )
        finally:
            event.remove(self.store.engine, "before_cursor_execute", fail_result_insert)
        self.assertEqual(len(inserts), 2)
        self.assertEqual(self._counts(), (0, 0))
        self.assertEqual(self._non_result_state(), before)
        retry = self.results.persist_captured_results(
            self.store, context=context, request_id="interrupted", evaluated_at=self.at, results=rows,
        )
        self.assertFalse(retry["replayed"])
        self.assertEqual(retry["result_count"], 2)

    def test_concurrent_identical_delivery_has_one_durable_batch(self):
        context, rows = self._batch()
        def submit(_):
            return self.results.persist_captured_results(
                self.store, context=context, request_id="same-delivery", evaluated_at=self.at, results=rows,
            )
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, range(2)))
        self.assertEqual({row["snapshot_id"] for row in results}, {results[0]["snapshot_id"]})
        self.assertEqual(sorted(row["replayed"] for row in results), [False, True])
        self.assertEqual(self._counts(), (1, 1))

    def test_saved_search_deletion_retains_history_and_fences_reads_and_replay(self):
        context, rows = self._batch()
        self._persist()
        deleted = delete_search_profile(self.store, "search-a", "fixture")
        self.assertTrue(deleted["deleted"])
        self.assertEqual(self._counts(), (1, 1))
        with self.assertRaises(NoResultFound):
            self.results.capture_context(self.store, "fixture", "search-a")
        with self.assertRaises(NoResultFound):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        for request_id in ("request-a", "after-delete"):
            with self.assertRaises(NoResultFound):
                self.results.persist_captured_results(
                    self.store, context=context, request_id=request_id, evaluated_at=self.at, results=rows,
                )
        self.assertEqual(self._counts(), (1, 1))

    def test_other_profile_cannot_capture_or_read_owned_search(self):
        self._persist()
        for profile_id, search_id in (("other", "search-a"), ("fixture", "foreign"), ("missing", "search-a")):
            with self.subTest(profile=profile_id, search=search_id):
                with self.assertRaises(NoResultFound):
                    self.results.capture_context(self.store, profile_id, search_id)
                with self.assertRaises(NoResultFound):
                    self.results.read_latest_captured_results(self.store, profile_id, search_id)
        self.assertEqual(self._counts(), (1, 1))

    def test_invalid_bounded_batches_do_not_write(self):
        context, rows = self._batch()
        invalid = []
        for score in (True, float("nan"), float("inf"), -1, 101, 10 ** 500):
            changed = deepcopy(rows); changed[0]["score"] = score; invalid.append(changed)
        invalid.extend([rows + deepcopy(rows), [deepcopy(rows[0])] * 10001])
        bad_components = deepcopy(rows); bad_components[0]["components"] = {"bad": float("nan")}
        invalid.append(bad_components)
        for results in invalid:
            with self.subTest(rows=len(results)):
                with self.assertRaises(ValueError):
                    self.results.persist_captured_results(
                        self.store, context=context, request_id="invalid", evaluated_at=self.at, results=results,
                    )
        self.assertEqual(self._counts(), (0, 0))

    def test_altered_persisted_result_is_not_returned_as_valid(self):
        self._persist()
        with self.store.engine.begin() as connection:
            connection.execute(m.selected_search_match_results.update().values(score=99))
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_SNAPSHOT_CORRUPT"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")

    def test_profile_query_order_does_not_change_context_identity(self):
        expected = self.results.capture_context(self.store, "fixture", "search-a")
        real_profile = self.store.profile
        def reversed_profile(*args, **kwargs):
            value = real_profile(*args, **kwargs)
            value["facts"] = list(reversed(value["facts"]))
            value["answers"] = list(reversed(value["answers"]))
            return value
        with patch.object(self.store, "profile", side_effect=reversed_profile):
            actual = self.results.capture_context(self.store, "fixture", "search-a")
        self.assertEqual(actual, expected)

    def test_altered_parent_request_identity_is_not_returned_as_valid(self):
        self._persist()
        with self.store.engine.begin() as connection:
            connection.execute(m.selected_search_match_snapshots.update().values(request_id="altered-request"))
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_SNAPSHOT_CORRUPT"):
            self.results.read_latest_captured_results(self.store, "fixture", "search-a")

    def test_readback_is_read_only_and_uses_one_snapshot_connection(self):
        self._persist()
        before = self._non_result_state()
        counts, checkouts = self._counts(), []
        def checkout(connection, record, proxy):
            checkouts.append(id(connection))
        event.listen(self.store.engine, "checkout", checkout)
        try:
            with patch("socket.create_connection", side_effect=AssertionError("Unexpected network")):
                self.results.read_latest_captured_results(self.store, "fixture", "search-a")
        finally:
            event.remove(self.store.engine, "checkout", checkout)
        self.assertEqual(len(checkouts), 1)
        self.assertEqual(self._counts(), counts)
        self.assertEqual(self._non_result_state(), before)

    def test_custom_zero_unknown_configuration_uses_existing_resolver(self):
        self._scoring("search-a", {"skills": 0, "custom_dimension": 100, "experience": 50})
        context, rows = self._batch()
        self.assertIsNotNone(context["scoring_profile_sha256"])
        contributions = {row["dimension"]: row for row in rows[0]["components"]["scoring_contributions"]}
        self.assertIsNone(contributions["custom_dimension"]["raw_score"])
        self.assertIsNone(contributions["experience"]["raw_score"])
        self._persist()
        self._scoring("search-a", {"skills": 100})
        with self.store.engine.begin() as connection:
            criteria = connection.execute(select(m.search_profiles.c.criteria).where(
                m.search_profiles.c.id == "search-a",
            )).scalar_one()
            criteria["role_scoring_profile"]["role_family"] = ["malformed"]
            connection.execute(m.search_profiles.update().where(
                m.search_profiles.c.id == "search-a",
            ).values(criteria=criteria))
        with self.assertRaisesRegex(ValueError, "SEARCH_MATCH_SEARCH_INPUTS_INVALID"):
            self.results.capture_context(self.store, "fixture", "search-a")


if __name__ == "__main__":
    unittest.main()
