"""Strict native Lever receipt tests, without network or ATS enrollment."""
from copy import deepcopy
import unittest
import json

import httpx

from services.company_discovery.lever_native_proof import (candidate_receipt, employer_page_candidate,
    validate_candidate_receipt)


ID = '00000000-0000-0000-0000-000000000001'
SOURCE_HASH = 'a' * 64


def example(region='global'):
    host = 'jobs.lever.co' if region == 'global' else 'jobs.eu.lever.co'
    url = f'https://{host}/example/{ID}'
    return url, {'id': ID, 'text': 'Senior Python Engineer', 'hostedUrl': url,
                 'applyUrl': url + '/apply', 'categories': {'location': 'Remote'}}


class LeverNativeProofTests(unittest.TestCase):
    def receive(self, url, payload):
        return candidate_receipt(url, payload, source_sha256=SOURCE_HASH,
                                 expected_title='Senior Python Engineer')

    def test_global_and_eu_receipt_is_only_candidate_evidence(self):
        for region, api in [('global', 'api.lever.co'), ('eu', 'api.eu.lever.co')]:
            with self.subTest(region=region):
                url, raw = example(region)
                receipt = self.receive(url, raw)
                self.assertEqual(receipt['schema'], 'LEVER_NATIVE_POSTING_CANDIDATE_V1')
                self.assertEqual(receipt['tenant'], region + ':example')
                self.assertEqual(receipt['native_endpoint'],
                                 f'https://{api}/v0/postings/example/{ID}')
                self.assertEqual(receipt['authority'], 'CANDIDATE_ONLY')
                self.assertEqual(receipt['source_sha256'], SOURCE_HASH)
                self.assertEqual(len(receipt['native_payload_sha256']), 64)

    def test_mismatched_native_identity_and_copy_fail_closed(self):
        url, baseline = example()
        changes = {
            'id': '00000000-0000-0000-0000-000000000002',
            'text': 'Different Engineer',
            'hostedUrl': url.replace('/example/', '/other/'),
            'applyUrl': url + '/apply?tracking=1',
        }
        for key, value in changes.items():
            with self.subTest(field=key):
                raw = deepcopy(baseline)
                raw[key] = value
                self.assertIsNone(self.receive(url, raw))
        self.assertIsNone(self.receive(url + '?ref=source', baseline))
        self.assertIsNone(self.receive(url.replace('jobs.lever.co', 'jobs.eu.lever.co'),
                                       baseline))
        self.assertIsNone(candidate_receipt(
            url, baseline, source_sha256='not-a-hash',
            expected_title='Senior Python Engineer'))
        self.assertIsNone(candidate_receipt(
            url, baseline, source_sha256=SOURCE_HASH,
            expected_title='Not The Same Job'))

    def test_non_json_and_oversized_payloads_fail_closed(self):
        url, raw = example()
        self.assertIsNone(self.receive(url, {**raw, 'unexpected': object()}))
        self.assertIsNone(self.receive(url, {**raw, 'salary': float('nan')}))
        self.assertIsNone(self.receive(url, {**raw, 'description': 'x' * (512 * 1024)}))

    def test_first_party_page_requires_matching_structured_job_and_link(self):
        url, raw = example()
        receipt = self.receive(url, raw)
        employer_url = 'https://employer.example/careers/python'
        node = {'@context': 'https://schema.org', '@type': 'JobPosting',
                'identifier': {'@type': 'PropertyValue', 'value': ID},
                'title': raw['text'], 'url': employer_url,
                'hiringOrganization': {'@type': 'Organization', 'name': 'Example Employer',
                                       'url': 'https://employer.example/'}}
        def page(markup, final=employer_url, status=200):
            return httpx.Response(status, text=markup, request=httpx.Request('GET', final))
        def html(job, link=url):
            return ('<script type="application/ld+json">' + json.dumps(job)
                    + '</script><a href="' + link + '">Apply</a>')
        def check(response, candidate=receipt, **overrides):
            bound = {'pointer_url': url, 'native_payload': raw,
                     'source_sha256': SOURCE_HASH, 'expected_title': raw['text']}
            bound.update(overrides)
            return employer_page_candidate(candidate, employer_url=employer_url,
                                           company_name='Example Employer', response=response,
                                           **bound)
        valid = check(page(html(node)))
        self.assertEqual(valid['authority'], 'CANDIDATE_ONLY')
        self.assertEqual(valid['posting_id'], ID)
        self.assertEqual(len(valid['employer_html_sha256']), 64)
        for field, value in [('title', 'Different Job'),
                             ('identifier', {'value': 'wrong'}),
                             ('hiringOrganization', {'name': 'Other Employer',
                                                    'url': 'https://employer.example/'})]:
            with self.subTest(field=field):
                self.assertIsNone(check(page(html(dict(node, **{field: value})))))
        for link in ['https://jobs.lever.co/other/' + ID,
                     'https://jobs.lever.co/example/00000000-0000-0000-0000-000000000002',
                     'https://jobs.lever.co.attacker.invalid/example/' + ID]:
            with self.subTest(link=link):
                self.assertIsNone(check(page(html(node, link))))
        self.assertIsNone(check(page(html(node), 'https://attacker.invalid/careers/python')))
        self.assertIsNone(check(page(html(node), status=403)))
        forged = {**receipt, 'native_payload_sha256': 'b' * 64}
        self.assertIsNone(check(page(html(node)), candidate=forged))
        self.assertIsNone(check(page(html(node)), source_sha256='b' * 64))
        self.assertIsNone(check(page(html(node)), native_payload={**raw, 'description': 'changed'}))
        self.assertIsNone(check(page(html(node)), expected_title='Different Engineer'))

    def test_candidate_receipt_binding(self):
        url, raw = example()
        receipt = self.receive(url, raw)
        self.assertTrue(validate_candidate_receipt(receipt, url, raw,
                        source_sha256=SOURCE_HASH, expected_title='Senior Python Engineer'))
        self.assertFalse(validate_candidate_receipt(receipt, url, raw,
                        source_sha256='b' * 64, expected_title='Senior Python Engineer'))
        self.assertFalse(validate_candidate_receipt(receipt, url,
                        {**raw, 'description': 'changed'}, source_sha256=SOURCE_HASH,
                        expected_title='Senior Python Engineer'))
        self.assertFalse(validate_candidate_receipt({**receipt, 'authority': 'VERIFIED'},
                        url, raw, source_sha256=SOURCE_HASH,
                        expected_title='Senior Python Engineer'))
