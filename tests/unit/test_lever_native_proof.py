"""Strict native Lever receipt tests, without network or ATS enrollment."""
from copy import deepcopy
import unittest
from unittest.mock import patch
import json

import httpx

from services.company_discovery.lever_native_proof import (candidate_receipt,
    candidate_receipt_from_response, candidate_evidence_chain, candidate_read_plan,
    employer_page_candidate,
    validate_candidate_receipt, validate_candidate_evidence_chain,
    validate_employer_page_candidate)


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

    def test_native_response_parser_enforces_endpoint_json_and_size(self):
        for region, api in [('global', 'api.lever.co'), ('eu', 'api.eu.lever.co')]:
            with self.subTest(region=region):
                url, raw = example(region)
                native_url = f'https://{api}/v0/postings/example/{ID}'
                def response(content, endpoint=native_url, status=200):
                    return httpx.Response(status, content=content,
                                          request=httpx.Request('GET', endpoint))
                def check(value):
                    return candidate_receipt_from_response(url, value,
                        source_sha256=SOURCE_HASH, expected_title='Senior Python Engineer')
                serialized = json.dumps(raw).encode('utf-8')
                self.assertEqual(check(response(serialized)), self.receive(url, raw))
                self.assertIsNone(check(response(serialized, status=404)))
                self.assertIsNone(check(response(serialized, endpoint=native_url + '?mode=json')))
                self.assertIsNone(check(response(serialized, endpoint=native_url.replace(api, 'attacker.invalid'))))
                self.assertIsNone(check(response(b'not json')))
                self.assertIsNone(check(response(b'{"id": "first", "id": "second"}')))
                self.assertIsNone(check(response(serialized[:-1] + b',"salary":NaN}')))
                self.assertIsNone(check(response(b' ' * (512 * 1024 + 1))))
                self.assertIsNone(check(None))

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
        def check(response):
            return employer_page_candidate(receipt, pointer_url=url, native_payload=raw,
                    source_sha256=SOURCE_HASH, expected_title=raw["text"], employer_url=employer_url,
                                           company_name='Example Employer', response=response)
        valid = check(page(html(node)))
        self.assertEqual(valid['authority'], 'CANDIDATE_ONLY')
        self.assertEqual(valid['posting_id'], ID)
        self.assertEqual(len(valid['employer_html_sha256']), 64)
        forged = {**receipt, 'native_payload_sha256': 'b' * 64}
        self.assertIsNone(employer_page_candidate(
            forged, pointer_url=url, native_payload=raw,
            source_sha256=SOURCE_HASH, expected_title=raw['text'],
            employer_url=employer_url, company_name='Example Employer',
            response=page(html(node))))
        self.assertIsNone(employer_page_candidate(
            receipt, pointer_url=url, native_payload={**raw, 'description': 'changed'},
            source_sha256=SOURCE_HASH, expected_title=raw['text'],
            employer_url=employer_url, company_name='Example Employer',
            response=page(html(node))))
        for field, value in [('provider', 'greenhouse'),
                             ('native_endpoint', 'https://api.eu.lever.co/wrong'),
                             ('source_sha256', 'not-a-hash'),
                             ('native_payload_sha256', 'not-a-hash'),
                             ('schema', 'AGGREGATOR_NATIVE_BOOTSTRAP_V2'),
                             ('authority', 'VERIFIED')]:
            with self.subTest(receipt_field=field):
                altered = dict(receipt, **{field: value})
                self.assertIsNone(employer_page_candidate(altered, pointer_url=url, native_payload=raw,
                    source_sha256=SOURCE_HASH, expected_title=raw["text"],
                    employer_url=employer_url, company_name='Example Employer',
                    response=page(html(node))))
        self.assertIsNone(employer_page_candidate({**receipt, 'unexpected': 'field'}, pointer_url=url, native_payload=raw,
                    source_sha256=SOURCE_HASH, expected_title=raw["text"],
            employer_url=employer_url, company_name='Example Employer',
            response=page(html(node))))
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
        for host in ('remotive.com', 'weworkremotely.com',
                     'boards.greenhouse.io', 'job-boards.greenhouse.io',
                     'jobs.lever.co', 'jobs.eu.lever.co'):
            with self.subTest(disallowed_employer_host=host):
                redirected = 'https://' + host + '/careers/python'
                spoof = dict(node, url=redirected,
                             hiringOrganization={'name': 'Example Employer',
                                                 'url': 'https://' + host + '/'})
                self.assertIsNone(employer_page_candidate(receipt, pointer_url=url, native_payload=raw,
                    source_sha256=SOURCE_HASH, expected_title=raw["text"],
                    employer_url=redirected, company_name='Example Employer',
                    response=page(html(spoof), final=redirected)))

    def test_candidate_read_plan_preflights_independent_origins(self):
        employer_url = 'https://employer.example/careers/python?role=1'
        for region, api in [('global', 'api.lever.co'), ('eu', 'api.eu.lever.co')]:
            with self.subTest(region=region):
                pointer, _ = example(region)
                plan = candidate_read_plan(pointer, employer_url)
                self.assertEqual(plan['native_url'],
                    f'https://{api}/v0/postings/example/{ID}')
                self.assertEqual(plan['employer_url'], employer_url)
                self.assertEqual(plan['authority'], 'CANDIDATE_ONLY')
                self.assertEqual(plan['employer_origin'], 'https://employer.example')
                for disallowed in ('https://jobs.lever.co/example/careers',
                    'https://jobs.eu.lever.co/example/careers',
                    'https://boards.greenhouse.io/example',
                    'https://remotive.com/jobs/example',
                    'http://employer.example/careers',
                    'https://localhost/careers',
                    'https://employer.example:8443/careers',
                    'https://user@employer.example/careers'):
                    with self.subTest(disallowed=disallowed):
                        self.assertIsNone(candidate_read_plan(pointer, disallowed))
                self.assertIsNone(candidate_read_plan(pointer + '?ref=spam', employer_url))

    def test_read_only_chain_requires_both_original_responses(self):
        for region, api in [('global', 'api.lever.co'), ('eu', 'api.eu.lever.co')]:
            with self.subTest(region=region):
                pointer, raw = example(region)
                native_url = f'https://{api}/v0/postings/example/{ID}'
                native = httpx.Response(200, json=raw,
                    request=httpx.Request('GET', native_url))
                employer_url = 'https://employer.example/careers/python'
                job = {'@context': 'https://schema.org', '@type': 'JobPosting',
                    'identifier': {'value': ID}, 'title': raw['text'],
                    'url': employer_url,
                    'hiringOrganization': {'name': 'Example Employer',
                                           'url': 'https://employer.example/'}}
                markup = ('<script type="application/ld+json">' + json.dumps(job)
                          + '</script><a href="' + pointer + '">Apply</a>')
                employer = httpx.Response(200, text=markup,
                    request=httpx.Request('GET', employer_url))
                kwargs = dict(source_sha256=SOURCE_HASH,
                    expected_title='Senior Python Engineer', employer_url=employer_url,
                    company_name='Example Employer')
                chain = candidate_evidence_chain(pointer, native, employer, **kwargs)
                self.assertEqual(chain['schema'], 'LEVER_READ_ONLY_EVIDENCE_CHAIN_V1')
                self.assertEqual(chain['authority'], 'CANDIDATE_ONLY')
                self.assertTrue(validate_candidate_evidence_chain(
                    chain, pointer, native, employer, **kwargs))
                self.assertFalse(validate_candidate_evidence_chain(
                    {**chain, 'authority': 'VERIFIED'}, pointer, native, employer, **kwargs))
                changed_native = httpx.Response(200, json={**raw, 'text': 'Other Job'},
                    request=httpx.Request('GET', native_url))
                self.assertFalse(validate_candidate_evidence_chain(
                    chain, pointer, changed_native, employer, **kwargs))
                changed_employer = httpx.Response(200, text=markup + '<p>changed</p>',
                    request=httpx.Request('GET', employer_url))
                self.assertFalse(validate_candidate_evidence_chain(
                    chain, pointer, native, changed_employer, **kwargs))
                self.assertIsNone(candidate_evidence_chain(
                    pointer, native, None, **kwargs))

    def test_oversized_employer_html_is_rejected_before_structured_parse(self):
        url, raw = example()
        receipt = self.receive(url, raw)
        employer_url = 'https://employer.example/careers/python'
        oversized = httpx.Response(200, text='<p>' + ('x' * (512 * 1024)) + '</p>',
                                   request=httpx.Request('GET', employer_url))
        with patch('services.company_discovery.domain_acquisition._job_page_identity_matches',
                   side_effect=AssertionError('oversized HTML reached parser')) as parser:
            self.assertIsNone(employer_page_candidate(receipt, pointer_url=url, native_payload=raw,
                    source_sha256=SOURCE_HASH, expected_title=raw["text"],
                employer_url=employer_url, company_name='Example Employer',
                response=oversized))
            parser.assert_not_called()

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

    def test_employer_receipt_binding_rechecks_native_and_html(self):
        url, raw = example()
        native = self.receive(url, raw)
        employer_url = 'https://employer.example/careers/python'
        node = {'@context': 'https://schema.org', '@type': 'JobPosting',
                'identifier': {'value': ID}, 'title': raw['text'], 'url': employer_url,
                'hiringOrganization': {'name': 'Example Employer',
                                       'url': 'https://employer.example/'}}
        html = ('<script type="application/ld+json">' + json.dumps(node)
                + '</script><a href="' + url + '">Apply</a>')
        response = httpx.Response(200, text=html,
                                 request=httpx.Request('GET', employer_url))
        candidate = employer_page_candidate(native, pointer_url=url, native_payload=raw,
                    source_sha256=SOURCE_HASH, expected_title=raw["text"], employer_url=employer_url,
            company_name='Example Employer', response=response)
        self.assertIsNotNone(candidate)
        def check(candidate_value=candidate, native_value=native, raw_value=raw,
                  source=SOURCE_HASH, page=response):
            return validate_employer_page_candidate(candidate_value, native_value,
                url, raw_value, source_sha256=source,
                expected_title='Senior Python Engineer', employer_url=employer_url,
                company_name='Example Employer', response=page)
        self.assertTrue(check())
        self.assertFalse(check(candidate_value={**candidate, 'authority': 'VERIFIED'}))
        self.assertFalse(check(native_value={**native, 'title': 'Other'}))
        self.assertFalse(check(raw_value={**raw, 'description': 'changed'}))
        self.assertFalse(check(source='b' * 64))
        changed = httpx.Response(200, text=html + '<p>altered</p>',
                                 request=httpx.Request('GET', employer_url))
        self.assertFalse(check(page=changed))
        self.assertFalse(check(candidate_value=None))
