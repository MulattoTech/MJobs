"""Disposable PostgreSQL contention gate for inert Lever claims; no egress."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from packages.persistence import models as m
from packages.persistence.store import Store
from services.company_discovery.lever_intent_staging import (
    LeverIntentStagingError, claim_staged_lever_intent,
    recheck_claimed_lever_read_target, abort_staged_lever_claim,
)
from workers.operations import claim
import tests.unit.test_lever_staging_lifecycle as lifecycle


@unittest.skipUnless(os.environ.get('MJOBS_TEST_POSTGRES_URL'),
                     'Disposable PostgreSQL URL required')
class LeverClaimPostgreSQLTests(unittest.TestCase):
    def setUp(self):
        url = make_url(os.environ['MJOBS_TEST_POSTGRES_URL'])
        if (not url.drivername.startswith('postgresql')
                or url.host not in ('localhost', '127.0.0.1', '::1')
                or url.query or not url.database
                or not url.database.startswith('mjobs_test')):
            raise RuntimeError('Disposable loopback mjobs_test database required')
        self.admin = create_engine(url)
        self.addCleanup(self.admin.dispose)
        self.schema = 'lever_claim_' + uuid4().hex
        with self.admin.begin() as connection:
            connection.execute(text('CREATE SCHEMA "' + self.schema + '"'))
        self.addCleanup(self.drop_schema)
        scoped = url.update_query_dict({'options':
            '-csearch_path=' + self.schema +
            ' -clock_timeout=10000 -cstatement_timeout=30000'})
        db_url = scoped.render_as_string(hide_password=False)

        class PostgreSQLStore(Store):
            def __init__(self, _ignored):
                super().__init__(db_url)

            def migrate(self):
                m.metadata.create_all(self.engine)

        self.case = lifecycle.LeverStagingLifecycleTests()
        with patch.object(lifecycle, 'Store', PostgreSQLStore):
            self.case.setUp()
        self.addCleanup(self.case.tearDown)

    def drop_schema(self):
        with self.admin.begin() as connection:
            connection.execute(text('DROP SCHEMA "' + self.schema + '" CASCADE'))

    def test_competing_claimants_only_one_owner(self):
        self.case.stage()
        barrier = Barrier(2)

        def try_claim():
            barrier.wait(timeout=10)
            try:
                return claim_staged_lever_intent(self.case.store, 'lever-operation')
            except LeverIntentStagingError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: try_claim(), range(2)))
        self.assertEqual(sum(value is not None for value in results), 1)
        with self.case.store.engine.connect() as connection:
            row = connection.execute(select(m.operations).where(
                m.operations.c.id == 'lever-operation')).mappings().one()
        self.assertEqual((row['state'], row['attempt_count']), ('RUNNING', 1))

    def test_inert_claim_and_generic_worker_share_discovery_ceiling(self):
        self.case.stage()
        with patch.dict(os.environ, {'MJOBS_COMPANY_DISCOVERY_CONCURRENCY': '1'}):
            claim_staged_lever_intent(self.case.store, 'lever-operation')
            with self.case.store.engine.begin() as connection:
                connection.execute(m.operations.insert().values(
                    id='generic-discovery', kind='COMPANY_DISCOVER',
                    entity_id='company', params={},
                    state='QUEUED', attempt_count=0,
                    updated_at='2026-11-17T00:00:00Z'))
            self.assertIsNone(claim(self.case.store, 'generic-discovery'))
        with self.case.store.engine.connect() as connection:
            generic = connection.execute(select(m.operations).where(
                m.operations.c.id == 'generic-discovery')).mappings().one()
        self.assertEqual((generic['state'], generic['attempt_count']), ('QUEUED', 0))

    def test_read_preflight_requires_live_claim_owner_before_and_after_abort(self):
        intent = self.case.stage()
        proof = claim_staged_lever_intent(self.case.store, 'lever-operation')

        def read(owner_token):
            return recheck_claimed_lever_read_target(
                self.case.store, 'lever-operation',
                expected_lease_expires_at=proof['lease_expires_at'],
                expected_binding_sha256=proof['binding_sha256'],
                owner_token=owner_token, role='native',
                requested_url=intent['native_url'])

        self.assertEqual(read(proof['owner_token']), intent)
        with self.assertRaisesRegex(LeverIntentStagingError, 'OWNER_CHANGED'):
            read('00' * 32)
        self.assertTrue(abort_staged_lever_claim(
            self.case.store, 'lever-operation',
            owner_token=proof['owner_token'],
            expected_lease_expires_at=proof['lease_expires_at']))
        with self.assertRaises(LeverIntentStagingError):
            read(proof['owner_token'])

    def test_concurrent_preflight_and_abort_never_allow_post_abort_read(self):
        intent = self.case.stage()
        proof = claim_staged_lever_intent(self.case.store, 'lever-operation')
        barrier = Barrier(2)

        def preflight():
            barrier.wait(timeout=10)
            try:
                return recheck_claimed_lever_read_target(
                    self.case.store, 'lever-operation',
                    expected_lease_expires_at=proof['lease_expires_at'],
                    expected_binding_sha256=proof['binding_sha256'],
                    owner_token=proof['owner_token'], role='native',
                    requested_url=intent['native_url'])
            except LeverIntentStagingError:
                return None

        def abort():
            barrier.wait(timeout=10)
            return abort_staged_lever_claim(
                self.case.store, 'lever-operation',
                owner_token=proof['owner_token'],
                expected_lease_expires_at=proof['lease_expires_at'])

        with ThreadPoolExecutor(max_workers=2) as pool:
            read_future = pool.submit(preflight)
            abort_future = pool.submit(abort)
            earlier_read = read_future.result(timeout=20)
            self.assertTrue(abort_future.result(timeout=20))
        self.assertIn(earlier_read, (None, intent))
        with self.assertRaises(LeverIntentStagingError):
            recheck_claimed_lever_read_target(
                self.case.store, 'lever-operation',
                expected_lease_expires_at=proof['lease_expires_at'],
                expected_binding_sha256=proof['binding_sha256'],
                owner_token=proof['owner_token'], role='native',
                requested_url=intent['native_url'])
