"""Controlled transport tests: no socket, DNS, enrollment or DB writes."""
import ast
import json
from pathlib import Path
import unittest

import httpx

from services.company_discovery.aggregator_bootstrap import BudgetedPublicClient
from services.company_discovery.lever_read_transport import fetch_lever_candidate_chain
from services.company_discovery.public_client import PublicFetchError


ID = '00000000-0000-0000-0000-000000000001'
POINTER = f'https://jobs.lever.co/example/{ID}'
NATIVE = f'https://api.lever.co/v0/postings/example/{ID}'
EMPLOYER = 'https://employer.example/careers/python'
RAW = {'id': ID, 'text': 'Senior Python Engineer', 'hostedUrl': POINTER,
       'applyUrl': POINTER + '/apply'}
JOB = {'@context': 'https://schema.org', '@type': 'JobPosting',
       'identifier': {'value': ID}, 'title': RAW['text'], 'url': EMPLOYER,
       'hiringOrganization': {'name': 'Example Employer',
                              'url': 'https://employer.example/'}}
HTML = ('<script type="application/ld+json">' + json.dumps(JOB)
        + '</script><a href="' + POINTER + '">Apply</a>')


class ControlledClient(BudgetedPublicClient):
    fixture_only = True
    reads = []
    fail_extra_request = False

    def get(self, url):
        self.check()
        self.item_budget.begin_request(url)  # Controlled robots reservation
        self.item_budget.begin_request(url)  # Controlled document reservation
        if self.fail_extra_request:
            self.item_budget.begin_request(url)
        self.reads.append(url)
        if url == NATIVE:
            return httpx.Response(200, json=RAW, request=httpx.Request('GET', url))
        if url == EMPLOYER:
            return httpx.Response(200, text=HTML, request=httpx.Request('GET', url))
        raise AssertionError('unexpected URL')


class LeverReadTransportTests(unittest.TestCase):
    def setUp(self):
        ControlledClient.reads = []
        ControlledClient.fail_extra_request = False
        self.targets = []
        self.kwargs = dict(source_sha256='a' * 64,
            expected_title='Senior Python Engineer',
            company_name='Example Employer', check=lambda: None,
            check_target=lambda role, url: self.targets.append((role, url)),
            rate_limit=60, request_timeout=10, client_factory=ControlledClient)

    def test_two_exact_bounded_reads_return_candidate_only(self):
        result = fetch_lever_candidate_chain(POINTER, EMPLOYER, **self.kwargs)
        self.assertEqual(result['authority'], 'CANDIDATE_ONLY')
        self.assertEqual(ControlledClient.reads, [NATIVE, EMPLOYER])
        self.assertEqual(self.targets, [('native', NATIVE), ('employer', EMPLOYER)])
        self.assertEqual(result['native']['posting_id'], ID)

    def test_bad_employer_origin_is_rejected_before_client_creation(self):
        self.assertIsNone(fetch_lever_candidate_chain(
            POINTER, 'https://boards.greenhouse.io/example', **self.kwargs))
        self.assertEqual(ControlledClient.reads, [])

    def test_cancellation_precedes_reads(self):
        def cancelled():
            raise RuntimeError('cancelled')
        with self.assertRaisesRegex(RuntimeError, 'cancelled'):
            fetch_lever_candidate_chain(POINTER, EMPLOYER,
                **{**self.kwargs, 'check': cancelled})
        self.assertEqual(ControlledClient.reads, [])

    def test_revocation_after_native_response_prevents_employer_read(self):
        def live_authorization():
            if ControlledClient.reads:
                raise PublicFetchError('DISCOVERY_AUTHORIZATION_CHANGED')
        with self.assertRaises(PublicFetchError) as raised:
            fetch_lever_candidate_chain(POINTER, EMPLOYER,
                **{**self.kwargs, 'check': live_authorization})
        self.assertEqual(raised.exception.code, 'DISCOVERY_AUTHORIZATION_CHANGED')
        self.assertEqual(ControlledClient.reads, [NATIVE])

    def test_target_authorization_rechecked_before_each_document(self):
        def target_check(role, url):
            self.targets.append((role, url))
            if role == 'employer':
                raise PublicFetchError('LEVER_TARGET_AUTHORIZATION_CHANGED')
        with self.assertRaises(PublicFetchError) as raised:
            fetch_lever_candidate_chain(POINTER, EMPLOYER,
                **{**self.kwargs, 'check_target': target_check})
        self.assertEqual(raised.exception.code, 'LEVER_TARGET_AUTHORIZATION_CHANGED')
        self.assertEqual(self.targets, [('native', NATIVE), ('employer', EMPLOYER)])
        self.assertEqual(ControlledClient.reads, [NATIVE])

    def test_missing_target_authorizer_blocks_all_reads(self):
        with self.assertRaises(PublicFetchError):
            fetch_lever_candidate_chain(POINTER, EMPLOYER,
                **{**self.kwargs, 'check_target': None})
        self.assertEqual(ControlledClient.reads, [])

    def test_shared_request_cap_rejects_extra_http_starts(self):
        ControlledClient.fail_extra_request = True
        with self.assertRaises(PublicFetchError) as raised:
            fetch_lever_candidate_chain(POINTER, EMPLOYER, **self.kwargs)
        self.assertEqual(raised.exception.code, 'BOOTSTRAP_REQUEST_LIMIT')

    def test_invalid_policy_rejected_without_read(self):
        for override in ({'rate_limit': 0}, {'source_sha256': 'wrong'},
                         {'expected_title': ''}, {'company_name': ''}):
            with self.subTest(override=override):
                with self.assertRaises(PublicFetchError):
                    fetch_lever_candidate_chain(POINTER, EMPLOYER,
                        **{**self.kwargs, **override})
                self.assertEqual(ControlledClient.reads, [])

    def test_live_runtime_has_no_lever_transport_or_staging_caller(self):
        """Regression fence: no runtime path may enroll an inert Lever intent.

        Deliberately remove this gate only alongside an owner-bound worker
        authorization and its live integration tests. Static AST coverage does
        not purport to detect dynamic imports or authorize any transport.
        """
        root = Path(__file__).resolve().parents[2]
        forbidden = {'fetch_lever_candidate_chain', 'stage_lever_pending_intent'}
        boundaries = ('apps', 'cli', 'packages', 'services', 'workers')
        allowed = {
            root / 'services/company_discovery/lever_read_transport.py',
            root / 'services/company_discovery/lever_intent_staging.py',
        }
        offenders = []
        for boundary in boundaries:
            for path in (root / boundary).rglob('*.py'):
                if path in allowed:
                    continue
                tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Name) and node.id in forbidden:
                        offenders.append(f'{path.relative_to(root)}:{node.lineno}:{node.id}')
                    elif isinstance(node, ast.Attribute) and node.attr in forbidden:
                        offenders.append(f'{path.relative_to(root)}:{node.lineno}:{node.attr}')
                    elif isinstance(node, ast.ImportFrom) and any(
                            alias.name in forbidden for alias in node.names):
                        offenders.append(f'{path.relative_to(root)}:{node.lineno}:import')
        self.assertEqual(offenders, [], 'Lever runtime call-site requires new authorization')
