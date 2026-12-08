"""Real fixture-backed, inert Lever intent staging and revocation lifecycle."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch
import tempfile
from threading import Barrier
import unittest

from sqlalchemy import select, update

from packages.persistence import models as m
from packages.persistence.store import Store
from packages.domain.lever_employer_verification import LEVER_RECIPROCAL
from services.company_discovery.requests import record_discovery_request
from services.company_discovery.lever_intent_staging import (
    LeverIntentStagingError, stage_lever_pending_intent, inspect_staged_lever_intent,
    inspect_staged_lever_intent_locked, inspect_claimed_lever_intent_locked,
    recheck_claimed_lever_intent, recheck_claimed_lever_read_target,
    inspect_claimed_lever_owner_locked, mint_lever_claim_owner,
    claim_staged_lever_intent, abort_staged_lever_claim,
    recover_expired_staged_lever_claim,
)
from tests.integration.test_spine import PROFILE
from workers.operations import claim, recover_expired
from workers.dispatch import _pending_operations


POSTING_ID = "00000000-0000-0000-0000-000000000001"
POINTER = f"https://jobs.lever.co/example/{POSTING_ID}"
EMPLOYER = "https://employer.example/jobs/python"
LEASE = "2099-01-01T00:00:00Z"


class LeverStagingLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(f"sqlite:///{(Path(self.temp.name) / 'staging.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("PERSONAL")
        self.store.save_profile(deepcopy(PROFILE))
        active = deepcopy(self.store.profile("fixture"))
        active["preferences"]["company_discovery"]["lever_employer_verification"] = {
            "version": 1, "mode": LEVER_RECIPROCAL, "activation_id": None}
        self.store.save_profile(active)
        self.profile = self.store.profile("fixture")
        with self.store.engine.begin() as connection:
            connection.execute(m.companies.insert().values(id="company", name="Employer", domain=""))
            connection.execute(m.company_sources.insert().values(
                id="source", company_id="company", provider="rss", tenant="tenant",
                endpoint="https://employer.example/feed", discovered_automatically=True,
                collection_strategy="RSS", confidence=0.9, enabled=True))
            connection.execute(m.jobs.insert().values(
                id="job", company_id="company", requisition="req", title="Role",
                description="Description", skills=[], location="Remote", remote_type="REMOTE",
                attributes={"source_resolution": {"selected_candidate_id": "candidate"}}))
            connection.execute(m.postings.insert().values(
                id="posting", job_id="job", source="feed", source_job_id="req",
                source_url="https://employer.example/feed", application_url=POINTER,
                raw={}, fetched_at="2026-11-17T00:00:00Z"))
            connection.execute(m.posting_snapshots.insert().values(
                id="snapshot", posting_id="posting", raw={}, sha256="a" * 64,
                retrieved_at="2026-11-17T00:00:00Z"))
            connection.execute(m.source_quality_observations.insert().values(
                id="quality", company_source_id="source",
                source_endpoint="https://employer.example/feed",
                observed_at="2026-11-17T00:00:00Z", succeeded=True, available=True))
            connection.execute(m.posting_value_candidates.insert().values(
                id="candidate", posting_id="posting", posting_snapshot_id="snapshot",
                company_source_id="source", quality_observation_id="quality",
                observed_at="2026-11-17T00:00:00Z",
                normalized={"attributes": {"source_endpoint": "https://employer.example/feed"}},
                application_url=POINTER))
        with self.store.engine.begin() as connection:
            self.request_id = record_discovery_request(connection, "job",
                {"id": "fixture", "version": self.profile["version"]},
                is_new_company=True)
        with self.store.engine.begin() as connection:
            row = connection.execute(select(m.company_discovery_requests).where(
                m.company_discovery_requests.c.id == self.request_id)).mappings().one()
            self.revision = row["revision"] + 1
            connection.execute(m.operations.insert().values(
                id="lever-operation", kind="COMPANY_DISCOVER", entity_id="company",
                state="QUEUED", attempt_count=0, updated_at="2026-11-17T00:00:00Z",
                params={"lever_bootstrap": "LEVER_BOOTSTRAP_PENDING_V1",
                    "discovery_request_id": self.request_id,
                    "discovery_request_revision": self.revision,
                    "profile_id": "fixture", "profile_version": self.profile["version"],
                    "lever_pointer_url": POINTER, "lever_employer_url": EMPLOYER}))
            connection.execute(update(m.company_discovery_requests).where(
                m.company_discovery_requests.c.id == self.request_id).values(
                revision=self.revision, state="QUEUED",
                authorization="LEVER_BOOTSTRAP_PENDING",
                selected_website=POINTER, operation_id="lever-operation"))

    def tearDown(self):
        self.store.engine.dispose()
        self.temp.cleanup()

    def stage(self):
        with self.store.engine.begin() as connection:
            return stage_lever_pending_intent(self.store, connection,
                self.request_id, "lever-operation",
                pointer_url=POINTER, employer_url=EMPLOYER)

    def inspect(self):
        with self.store.engine.connect() as connection:
            return inspect_staged_lever_intent(connection, "lever-operation")

    def claimed(self, connection, lease=LEASE):
        return inspect_claimed_lever_intent_locked(connection, "lever-operation",
            expected_lease_expires_at=lease)

    def test_generic_worker_cannot_claim_inert_staged_lever_intent(self):
        intent = self.stage()
        self.assertEqual(intent["authority"], "PENDING_ONLY")
        self.assertIsNone(claim(self.store, "lever-operation"))
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == "lever-operation")).mappings().one()
        self.assertEqual(row["state"], "QUEUED")
        self.assertEqual(row["attempt_count"], 0)
        self.assertIsNone(row["lease_expires_at"])

    def test_malformed_or_removed_marker_cannot_dispatch_or_claim_ledger_bound_intent(self):
        self.stage()
        for params in ({}, {"lever_bootstrap": None}, {"lever_bootstrap": "unknown"}):
            with self.subTest(params=params):
                with self.store.engine.begin() as connection:
                    connection.execute(update(m.operations).where(
                        m.operations.c.id == "lever-operation").values(params=params))
                    self.assertNotIn("lever-operation", {row["id"] for row in _pending_operations(connection)})
                self.assertIsNone(claim(self.store, "lever-operation"))
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == "lever-operation")).mappings().one()
        self.assertEqual((row["state"], row["attempt_count"]), ("QUEUED", 0))

    def test_isolated_claim_is_atomic_digest_only_and_nonreplayable(self):
        intent = self.stage()
        proof = claim_staged_lever_intent(self.store, 'lever-operation')
        self.assertEqual(proof['binding_sha256'], intent['binding_sha256'])
        with self.store.engine.begin() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
            self.assertEqual(row['state'], 'RUNNING')
            self.assertEqual(row['attempt_count'], 1)
            self.assertEqual(row['lease_expires_at'], proof['lease_expires_at'])
            self.assertNotIn(proof['owner_token'], str(row['recovery_metadata']))
            self.assertEqual(inspect_claimed_lever_owner_locked(connection,
                'lever-operation', expected_lease_expires_at=proof['lease_expires_at'],
                owner_token=proof['owner_token']), intent)
        with self.assertRaises(LeverIntentStagingError):
            claim_staged_lever_intent(self.store, 'lever-operation')
        with self.store.engine.connect() as connection:
            after = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual(after['attempt_count'], 1)
        self.assertEqual(after['recovery_metadata'], row['recovery_metadata'])

    def test_isolated_claim_respects_discovery_capacity_and_keeps_queue_inert(self):
        self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(m.operations.insert().values(
                id='other-discovery', kind='COMPANY_DISCOVER', entity_id='company',
                params={}, state='RUNNING', attempt_count=1,
                updated_at='2026-11-17T00:00:00Z'))
        with patch.dict('os.environ', {'MJOBS_COMPANY_DISCOVERY_CONCURRENCY': '1'}):
            with self.assertRaisesRegex(LeverIntentStagingError, 'CAPACITY_FULL'):
                claim_staged_lever_intent(self.store, 'lever-operation')
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((row['state'], row['attempt_count']), ('QUEUED', 0))
        self.assertIsNone(row['lease_expires_at'])
        self.assertEqual(row['recovery_metadata'], {})
        with patch.dict('os.environ', {'MJOBS_COMPANY_DISCOVERY_CONCURRENCY': '2'}):
            proof = claim_staged_lever_intent(self.store, 'lever-operation')
        self.assertEqual(len(proof['owner_token']), 64)
        with self.store.engine.connect() as connection:
            count = connection.execute(select(m.operations.c.id).where(
                m.operations.c.state == 'RUNNING',
                m.operations.c.kind == 'COMPANY_DISCOVER')).all()
        self.assertEqual(len(count), 2)

    def test_inert_claim_abort_scrubs_owner_and_rejects_replay(self):
        self.stage()
        proof = claim_staged_lever_intent(self.store, 'lever-operation')
        def abort(token=proof['owner_token'], lease=proof['lease_expires_at']):
            return abort_staged_lever_claim(self.store, 'lever-operation',
                owner_token=token, expected_lease_expires_at=lease)
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            abort('cd' * 32)
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            abort(lease=LEASE)
        self.assertTrue(abort())
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual(row['state'], 'FAILED')
        self.assertEqual(row['attempt_count'], 1)
        self.assertIsNone(row['lease_expires_at'])
        self.assertEqual(row['recovery_metadata'], {})
        self.assertIsNone(row['next_attempt_at'])
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            abort()

    def test_inert_claim_abort_survives_consent_revocation(self):
        self.stage()
        proof = claim_staged_lever_intent(self.store, 'lever-operation')
        changed = deepcopy(self.store.profile('fixture'))
        changed['preferences']['career_goals'] = 'Revoked during claim'
        self.store.save_profile(changed)
        self.assertTrue(abort_staged_lever_claim(self.store, 'lever-operation',
            owner_token=proof['owner_token'],
            expected_lease_expires_at=proof['lease_expires_at']))
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((row['state'], row['recovery_metadata']), ('FAILED', {}))

    def test_expired_claim_recovery_revokes_owner_and_denies_replay(self):
        self.stage()
        proof = claim_staged_lever_intent(self.store, 'lever-operation')
        with self.assertRaisesRegex(LeverIntentStagingError, 'LEASE_ACTIVE'):
            recover_expired_staged_lever_claim(self.store, 'lever-operation')
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    lease_expires_at='2000-01-01T00:00:00+00:00'))
        with self.store.engine.connect() as connection:
            before = dict(connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one())
        recover_expired(self.store)
        with self.store.engine.connect() as connection:
            after = dict(connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one())
        self.assertEqual(after, before)
        self.assertTrue(recover_expired_staged_lever_claim(self.store, 'lever-operation'))
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((row['state'], row['attempt_count'], row['error']),
                         ('FAILED', 1, 'LEVER_INERT_CLAIM_EXPIRED'))
        self.assertIsNone(row['lease_expires_at'])
        self.assertIsNone(row['next_attempt_at'])
        self.assertEqual(row['recovery_metadata'], {})
        with self.assertRaisesRegex(LeverIntentStagingError, 'RECOVERY_CHANGED'):
            recover_expired_staged_lever_claim(self.store, 'lever-operation')
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            abort_staged_lever_claim(self.store, 'lever-operation',
                owner_token=proof['owner_token'],
                expected_lease_expires_at=proof['lease_expires_at'])

    def test_expired_claim_recovery_fails_closed_on_bad_lease_or_owner(self):
        self.stage()
        claim_staged_lever_intent(self.store, 'lever-operation')
        for bad_lease in ('not-a-time', '2000-01-01T00:00:00', None):
            with self.subTest(bad_lease=bad_lease):
                with self.store.engine.begin() as connection:
                    connection.execute(update(m.operations).where(
                        m.operations.c.id == 'lever-operation').values(
                            lease_expires_at=bad_lease))
                with self.assertRaisesRegex(LeverIntentStagingError, 'LEASE_INVALID'):
                    recover_expired_staged_lever_claim(self.store, 'lever-operation')
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    lease_expires_at='2000-01-01T00:00:00Z',
                    recovery_metadata={'lever_claim_owner': {'operation_id': 'other',
                        'attempt_count': 1, 'token_sha256': 'a' * 64}}))
        with self.assertRaisesRegex(LeverIntentStagingError, 'RECOVERY_CHANGED'):
            recover_expired_staged_lever_claim(self.store, 'lever-operation')
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual(row['state'], 'RUNNING')

    def test_expired_claim_recovery_succeeds_after_consent_revocation(self):
        self.stage()
        claim_staged_lever_intent(self.store, 'lever-operation')
        changed = deepcopy(self.store.profile('fixture'))
        changed['preferences']['career_goals'] = 'Revoked during inert lease'
        self.store.save_profile(changed)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    lease_expires_at='2000-01-01T00:00:00Z'))
        self.assertTrue(recover_expired_staged_lever_claim(self.store, 'lever-operation'))
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((row['state'], row['recovery_metadata']), ('FAILED', {}))

    def test_competing_isolated_claims_never_both_win(self):
        self.stage()
        start = Barrier(2)
        def contend():
            start.wait(timeout=5)
            try:
                return claim_staged_lever_intent(self.store, 'lever-operation')
            except LeverIntentStagingError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(contend) for _ in range(2)]
            results = [future.result(timeout=15) for future in futures]
        self.assertEqual(sum(result is not None for result in results), 1)
        with self.store.engine.connect() as connection:
            operation = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((operation['state'], operation['attempt_count']), ('RUNNING', 1))
        self.assertEqual(operation['recovery_metadata']['lever_claim_owner']['token_sha256'],
            sha256(bytes.fromhex(next(result['owner_token'] for result in results
                                       if result is not None))).hexdigest())

    def test_isolated_claim_denies_cancelled_and_revoked_intents(self):
        self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(cancel_requested=True))
        with self.assertRaises(LeverIntentStagingError):
            claim_staged_lever_intent(self.store, 'lever-operation')
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(cancel_requested=False))
            connection.execute(update(m.lever_bootstrap_pending_intents).values(state='REVOKED'))
        with self.assertRaises(LeverIntentStagingError):
            claim_staged_lever_intent(self.store, 'lever-operation')
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((row['state'], row['attempt_count']), ('QUEUED', 0))

    def test_owner_minting_is_unique_digest_only_and_first_attempt(self):
        minted = [mint_lever_claim_owner('lever-operation', attempt_count=1)
                  for _ in range(20)]
        self.assertEqual(len({token for token, _ in minted}), 20)
        self.assertEqual(len({owner['token_sha256'] for _, owner in minted}), 20)
        for token, owner in minted:
            self.assertEqual(len(token), 64)
            self.assertEqual(set(owner), {'operation_id', 'attempt_count', 'token_sha256'})
            self.assertNotIn(token, str(owner))
            self.assertEqual(owner['token_sha256'], sha256(bytes.fromhex(token)).hexdigest())
        for operation, attempt in (('', 1), (' lever-operation', 1),
                                   ('lever-operation', 0), ('lever-operation', 2),
                                   ('lever-operation', True), (None, 1)):
            with self.subTest(operation=operation, attempt=attempt):
                with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_INVALID'):
                    mint_lever_claim_owner(operation, attempt_count=attempt)

    def test_owner_proof_inspection_rejects_absent_wrong_and_stale_claims(self):
        intent = self.stage()
        token, owner = mint_lever_claim_owner('lever-operation', attempt_count=1)
        digest = sha256(bytes.fromhex(token)).hexdigest()
        self.assertEqual(owner['token_sha256'], digest)
        def inspect(proof):
            with self.store.engine.begin() as connection:
                return inspect_claimed_lever_owner_locked(connection, 'lever-operation',
                    expected_lease_expires_at=LEASE, owner_token=proof)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    state='RUNNING', attempt_count=1, lease_expires_at=LEASE))
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            inspect(token)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    recovery_metadata={'lever_claim_owner': owner}))
        self.assertEqual(inspect(token), intent)
        for bad in ('AB' * 32, 'cd' * 32, '', None):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_'):
                    inspect(bad)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    recovery_metadata={'lever_claim_owner': dict(owner, attempt_count=2)}))
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            inspect(token)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == 'lever-operation').values(
                    recovery_metadata={'lever_claim_owner': owner}, cancel_requested=True))
        with self.assertRaisesRegex(LeverIntentStagingError, 'STALE'):
            inspect(token)

    def test_read_target_preflight_binds_exact_both_urls_and_rechecks_revocation(self):
        intent = self.stage()
        token, owner = mint_lever_claim_owner("lever-operation", attempt_count=1)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    state="RUNNING", attempt_count=1, lease_expires_at=LEASE,
                    recovery_metadata={"lever_claim_owner": owner}))
        def check(role, url, proof=token):
            return recheck_claimed_lever_read_target(
                self.store, "lever-operation",
                expected_lease_expires_at=LEASE,
                expected_binding_sha256=intent["binding_sha256"],
                owner_token=proof, role=role, requested_url=url)
        self.assertEqual(check("native", intent["native_url"]), intent)
        self.assertEqual(check("employer", intent["employer_url"]), intent)
        for bad_proof in ("00" * 32, "AB" * 32, None):
            with self.subTest(bad_proof=bad_proof):
                with self.assertRaisesRegex(LeverIntentStagingError, "OWNER_"):
                    check("native", intent["native_url"], proof=bad_proof)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    lease_expires_at="2000-01-01T00:00:00Z"))
        with self.assertRaisesRegex(LeverIntentStagingError, "LEASE_EXPIRED"):
            recheck_claimed_lever_read_target(
                self.store, "lever-operation",
                expected_lease_expires_at="2000-01-01T00:00:00Z",
                expected_binding_sha256=intent["binding_sha256"],
                owner_token=token, role="native", requested_url=intent["native_url"])
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    lease_expires_at=LEASE))
        for role, url in (
                ("native", POINTER),
                ("native", intent["employer_url"]),
                ("employer", intent["native_url"]),
                ("employer", "https://attacker.example/jobs"),
                ("extra", intent["native_url"])):
            with self.subTest(role=role, url=url):
                with self.assertRaisesRegex(LeverIntentStagingError, "READ_TARGET_"):
                    check(role, url)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(cancel_requested=True))
        with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
            check("employer", intent["employer_url"])

    def test_fresh_recheck_rejects_revocation_between_read_boundaries(self):
        intent = self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    state="RUNNING", attempt_count=1, lease_expires_at=LEASE))
        def recheck(digest=intent["binding_sha256"]):
            return recheck_claimed_lever_intent(self.store, "lever-operation",
                expected_lease_expires_at=LEASE, expected_binding_sha256=digest)
        self.assertEqual(recheck(), intent)
        self.assertEqual(recheck(), intent)
        with self.assertRaisesRegex(LeverIntentStagingError, "BINDING_CHANGED"):
            recheck("f" * 64)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == "source").values(enabled=False))
        with self.assertRaises(LeverIntentStagingError):
            recheck()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == "source").values(enabled=True))
        changed = deepcopy(self.store.profile("fixture"))
        changed["preferences"]["career_goals"] = "Updated"
        self.store.save_profile(changed)
        with self.assertRaisesRegex(LeverIntentStagingError, "NOT_PENDING"):
            recheck()

    def test_claimed_inspection_requires_fresh_matching_lease(self):
        self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    state="RUNNING", attempt_count=1, lease_expires_at=LEASE))
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "LEASE_CHANGED"):
                self.claimed(connection, "2099-01-02T00:00:00Z")
        for stale in ("2000-01-01T00:00:00Z", "not-an-instant",
                      "2099-01-01T00:00:00"):
            with self.subTest(stale=stale):
                with self.store.engine.begin() as connection:
                    connection.execute(update(m.operations).where(
                        m.operations.c.id == "lever-operation").values(
                            lease_expires_at=stale))
                with self.store.engine.begin() as connection:
                    with self.assertRaisesRegex(LeverIntentStagingError, "LEASE_"):
                        self.claimed(connection, stale)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    lease_expires_at=None))
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "LEASE_CHANGED"):
                self.claimed(connection)

    def test_claimed_inspection_accepts_only_first_running_attempt(self):
        intent = self.stage()
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
                self.claimed(connection)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    state="RUNNING", attempt_count=1, lease_expires_at=LEASE))
        with self.store.engine.begin() as connection:
            self.assertEqual(self.claimed(connection), intent)
            with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
                inspect_staged_lever_intent_locked(connection, "lever-operation")
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(attempt_count=2))
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
                self.claimed(connection)

    def test_claimed_inspection_rejects_cancellation_and_changed_consent(self):
        self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(
                    state="RUNNING", attempt_count=1, cancel_requested=True,
                    lease_expires_at=LEASE))
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
                self.claimed(connection)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(cancel_requested=False))
        changed = deepcopy(self.store.profile("fixture"))
        changed["preferences"]["company_discovery"]["lever_employer_verification"] = {
            "version": 1, "mode": "DISABLED", "activation_id": None}
        self.store.save_profile(changed)
        with self.store.engine.begin() as connection:
            with self.assertRaises(LeverIntentStagingError):
                self.claimed(connection)

    def test_locked_inspection_requires_transaction_and_returns_only_pending(self):
        intent = self.stage()
        with self.store.engine.connect() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "TRANSACTION_REQUIRED"):
                inspect_staged_lever_intent_locked(connection, "lever-operation")
        with self.store.engine.begin() as connection:
            self.assertEqual(inspect_staged_lever_intent_locked(
                connection, "lever-operation"), intent)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(state="RUNNING", attempt_count=1, lease_expires_at=LEASE))
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
                inspect_staged_lever_intent_locked(connection, "lever-operation")

    def test_locked_inspection_rejects_revoked_intent(self):
        self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.lever_bootstrap_pending_intents).values(state="REVOKED"))
        with self.store.engine.begin() as connection:
            with self.assertRaisesRegex(LeverIntentStagingError, "NOT_PENDING"):
                inspect_staged_lever_intent_locked(connection, "lever-operation")

    def test_read_side_inspection_is_inert_and_fails_closed(self):
        intent = self.stage()
        self.assertEqual(self.inspect(), intent)
        with self.store.engine.begin() as connection:
            connection.execute(update(m.operations).where(
                m.operations.c.id == "lever-operation").values(cancel_requested=True))
        with self.assertRaisesRegex(LeverIntentStagingError, "STALE"):
            self.inspect()

    def test_read_side_rejects_forged_ledger_and_snapshot_mutation(self):
        self.stage()
        with self.store.engine.begin() as connection:
            row = connection.execute(select(m.lever_bootstrap_pending_intents)).mappings().one()
            tampered = dict(row["intent"], employer_url="https://attacker.example/jobs")
            connection.execute(update(m.lever_bootstrap_pending_intents).values(intent=tampered))
        with self.assertRaisesRegex(LeverIntentStagingError, "STALE|BINDING_INVALID"):
            self.inspect()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.lever_bootstrap_pending_intents).values(intent=row["intent"]))
            connection.execute(update(m.posting_snapshots).where(
                m.posting_snapshots.c.id == "snapshot").values(sha256="b" * 64))
        with self.assertRaisesRegex(LeverIntentStagingError, "SOURCE_CHANGED"):
            self.inspect()

    def test_read_side_rejects_revocation_and_disabled_source(self):
        self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == "source").values(enabled=False))
        with self.assertRaises(LeverIntentStagingError):
            self.inspect()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == "source").values(enabled=True))
        changed = deepcopy(self.store.profile("fixture"))
        changed["preferences"]["career_goals"] = "Other role"
        self.store.save_profile(changed)
        with self.assertRaisesRegex(LeverIntentStagingError, "NOT_PENDING"):
            self.inspect()

    def test_successful_staging_is_inert_and_replay_is_rejected(self):
        intent = self.stage()
        self.assertEqual(intent["authority"], "PENDING_ONLY")
        self.assertEqual(intent["source_sha256"], "a" * 64)
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.lever_bootstrap_pending_intents)).mappings().one()
            self.assertEqual(row["binding_sha256"], intent["binding_sha256"])
            self.assertEqual(row["state"], "PENDING")
        with self.assertRaisesRegex(LeverIntentStagingError, "BINDING_CHANGED"):
            self.stage()
        with self.store.engine.connect() as connection:
            self.assertEqual(connection.execute(select(m.lever_bootstrap_pending_intents)).all().__len__(), 1)

    def test_unchanged_profile_save_preserves_staged_intent(self):
        self.stage()
        original_version = self.store.profile('fixture')['version']
        self.assertEqual(self.store.save_profile(self.store.profile('fixture')),
                         original_version)
        with self.store.engine.connect() as connection:
            state = connection.execute(select(
                m.lever_bootstrap_pending_intents.c.state).where(
                m.lever_bootstrap_pending_intents.c.operation_id == 'lever-operation'
            )).scalar_one()
        self.assertEqual(state, 'PENDING')

    def test_profile_change_revokes_staged_intent(self):
        self.stage()
        changed = deepcopy(self.store.profile("fixture"))
        changed["preferences"]["career_goals"] = "New role"
        self.store.save_profile(changed)
        with self.store.engine.connect() as connection:
            row = connection.execute(select(m.lever_bootstrap_pending_intents)).mappings().one()
            self.assertEqual(row["state"], "REVOKED")

    def test_disabled_source_and_stale_profile_cannot_stage(self):
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == "source").values(enabled=False))
        with self.assertRaisesRegex(LeverIntentStagingError, "BINDING_CHANGED"):
            self.stage()
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == "source").values(enabled=True))
        changed = deepcopy(self.store.profile("fixture"))
        changed["preferences"]["company_discovery"]["lever_employer_verification"] = {
            "version": 1, "mode": "DISABLED", "activation_id": None}
        self.store.save_profile(changed)
        with self.assertRaisesRegex(LeverIntentStagingError, "PROFILE_CHANGED"):
            self.stage()


if __name__ == "__main__":
    unittest.main()
