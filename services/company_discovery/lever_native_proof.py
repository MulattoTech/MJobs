"""Non-authorizing Lever native-posting candidate receipt (pure validation)."""
import hashlib
import json

from services.discovery.sources.lever import endpoint, listing_url, native_posting_pointer

SCHEMA = 'LEVER_NATIVE_POSTING_CANDIDATE_V1'


def candidate_receipt(pointer_url, payload, *, source_sha256, expected_title):
    """Bind native API evidence to an untrusted pointer without granting authority."""
    pointer = native_posting_pointer(pointer_url)
    if pointer is None or not isinstance(payload, dict):
        return None
    if (not isinstance(source_sha256, str) or len(source_sha256) != 64
            or any(ch not in '0123456789abcdef' for ch in source_sha256)
            or not isinstance(expected_title, str) or not expected_title.strip()
            or len(expected_title) > 512):
        return None
    tenant, identifier = pointer['tenant'], pointer['posting_id']
    title, hosted_url, apply_url = payload.get('text'), payload.get('hostedUrl'), payload.get('applyUrl')
    if (not isinstance(title, str) or not title.strip() or len(title) > 512
            or ' '.join(title.split()).casefold() != ' '.join(expected_title.split()).casefold()
            or payload.get('id') != identifier
            or not isinstance(hosted_url, str) or not isinstance(apply_url, str)
            or listing_url(tenant, hosted_url, identifier=identifier) != pointer['listing_url']
            or apply_url != pointer['listing_url'] + '/apply'):
        return None
    try:
        data = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                          allow_nan=False, separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    if len(data) > 512 * 1024:
        return None
    return {
        'schema': SCHEMA, 'provider': 'lever', 'tenant': tenant,
        'posting_id': identifier, 'listing_url': pointer['listing_url'],
        'native_endpoint': endpoint(tenant) + '/' + identifier,
        'title': title, 'source_sha256': source_sha256,
        'native_payload_sha256': hashlib.sha256(data).hexdigest(),
        'authority': 'CANDIDATE_ONLY',
    }

def candidate_receipt_from_response(pointer_url, response, *, source_sha256, expected_title):
    """Parse a bounded exact Lever native API response into candidate-only evidence.

    The caller owns authorization, DNS/robots, rate, deadline and byte budgets.
    This function performs no I/O and cannot authorize domain or ATS enrollment.
    """
    pointer = native_posting_pointer(pointer_url)
    if pointer is None or response is None:
        return None
    try:
        expected_endpoint = endpoint(pointer['tenant']) + '/' + pointer['posting_id']
        if (response.status_code != 200 or str(response.url) != expected_endpoint
                or str(response.request.url) != expected_endpoint):
            return None
        data = response.content
        if len(data) > 512 * 1024:
            return None

        def unique_fields(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('LEVER_NATIVE_JSON_AMBIGUOUS')
                result[key] = value
            return result

        payload = json.loads(data, object_pairs_hook=unique_fields,
                             parse_constant=lambda _: (_ for _ in ()).throw(
                                 ValueError('LEVER_NATIVE_JSON_INVALID')))
        return candidate_receipt(pointer_url, payload, source_sha256=source_sha256,
                                 expected_title=expected_title)
    except (TypeError, ValueError, AttributeError, KeyError, RecursionError):
        return None


def employer_page_candidate(native_receipt, *, pointer_url, native_payload,
                            source_sha256, expected_title,
                            employer_url, company_name, response):
    """Reconstruct the native receipt before evaluating an employer page."""
    if not validate_candidate_receipt(native_receipt, pointer_url, native_payload,
                                      source_sha256=source_sha256,
                                      expected_title=expected_title):
        return None
    return _employer_page_candidate_from_validated_receipt(
        native_receipt, employer_url=employer_url,
        company_name=company_name, response=response)


def _employer_page_candidate_from_validated_receipt(native_receipt, *, employer_url, company_name, response):
    """Require independent same-job structured employer page and reciprocal ATS link.

    The caller must independently enforce DNS, robots, bounded fetches, source-copy
    and current DB authorization. This pure result is never sufficient to enroll.
    """
    from urllib.parse import urljoin, urlsplit

    from bs4 import BeautifulSoup

    from services.company_discovery.aggregator_bootstrap import NON_EMPLOYER_HOSTS
    from services.company_discovery.domain_acquisition import (
        _job_page_identity_matches, _same_origin,
    )

    if (not isinstance(native_receipt, dict)
            or set(native_receipt) != {
                'schema', 'provider', 'tenant', 'posting_id', 'listing_url',
                'native_endpoint', 'title', 'source_sha256',
                'native_payload_sha256', 'authority'}
            or native_receipt.get('schema') != SCHEMA
            or native_receipt.get('provider') != 'lever'
            or native_receipt.get('authority') != 'CANDIDATE_ONLY'
            or not isinstance(native_receipt.get('title'), str)
            or not native_receipt['title'].strip()
            or any(not isinstance(native_receipt.get(field), str)
                   or len(native_receipt[field]) != 64
                   or any(ch not in '0123456789abcdef' for ch in native_receipt[field])
                   for field in ('source_sha256', 'native_payload_sha256'))
            or not isinstance(employer_url, str) or not isinstance(company_name, str)
            or not company_name.strip() or response is None):
        return None
    try:
        html = response.text
        html_bytes = html.encode('utf-8')
        if len(html_bytes) > 512 * 1024:
            return None
        final_url = str(response.url)
        parsed = urlsplit(final_url)
        pointer = native_posting_pointer(native_receipt.get('listing_url'))
        if (pointer is None or not _same_origin(employer_url, final_url)
                or parsed.hostname in NON_EMPLOYER_HOSTS
                or response.status_code != 200
                or pointer['tenant'] != native_receipt.get('tenant')
                or pointer['posting_id'] != native_receipt.get('posting_id')
                or native_receipt['native_endpoint'] != (
                    endpoint(pointer['tenant']) + '/' + pointer['posting_id'])
                or not _job_page_identity_matches({
                    'website': employer_url, 'native_job_id': pointer['posting_id'],
                    'title': native_receipt.get('title'),
                }, company_name, response)):
            return None
        links = BeautifulSoup(html, 'html.parser').find_all('a', href=True)
        if len(links) > 256:
            return None
        natives = {parsed_link['listing_url'] for link in links
                   if (parsed_link := native_posting_pointer(
                       urljoin(final_url, str(link['href'])))) is not None}
        if natives != {pointer['listing_url']}:
            return None
        return {'schema': 'LEVER_FIRST_PARTY_JOB_CANDIDATE_V1',
                'authority': 'CANDIDATE_ONLY', 'employer_url': final_url,
                'tenant': pointer['tenant'], 'posting_id': pointer['posting_id'],
                'native_payload_sha256': native_receipt['native_payload_sha256'],
                'employer_html_sha256': hashlib.sha256(html_bytes).hexdigest()}
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return None


def candidate_read_plan(pointer_url, employer_url):
    """Preflight exact independent HTTPS read targets, without performing I/O."""
    from services.company_discovery.public_client import _parse_url
    from services.company_discovery.aggregator_bootstrap import NON_EMPLOYER_HOSTS

    pointer = native_posting_pointer(pointer_url)
    native_endpoint = endpoint(pointer['tenant']) + '/' + pointer['posting_id'] if pointer else None
    native = _parse_url(native_endpoint) if native_endpoint else None
    employer = _parse_url(employer_url)
    if (native is None or employer is None
            or employer[1] in NON_EMPLOYER_HOSTS
            or employer[1] == native[1]):
        return None
    return {'schema': 'LEVER_CANDIDATE_READ_PLAN_V1',
            'authority': 'CANDIDATE_ONLY', 'native_url': native_endpoint,
            'employer_url': employer_url, 'native_origin': 'https://' + native[1],
            'employer_origin': 'https://' + employer[1]}


def candidate_evidence_chain(pointer_url, native_response, employer_response, *,
                             source_sha256, expected_title, employer_url, company_name):
    """Pair two independent, read-only response candidates without enrollment authority.

    The caller must separately enforce current authorization, source-copy binding,
    DNS/robots, per-origin rate limits and a shared request/byte/deadline budget.
    """
    if candidate_read_plan(pointer_url, employer_url) is None:
        return None
    native = candidate_receipt_from_response(pointer_url, native_response,
        source_sha256=source_sha256, expected_title=expected_title)
    if native is None:
        return None
    employer = _employer_page_candidate_from_validated_receipt(native, employer_url=employer_url,
        company_name=company_name, response=employer_response)
    if employer is None:
        return None
    return {'schema': 'LEVER_READ_ONLY_EVIDENCE_CHAIN_V1',
            'authority': 'CANDIDATE_ONLY', 'native': native, 'employer': employer}


def validate_candidate_evidence_chain(chain, pointer_url, native_response,
                                      employer_response, *, source_sha256,
                                      expected_title, employer_url, company_name):
    """Reconstruct the entire chain from original responses before trusting it."""
    if not isinstance(chain, dict):
        return False
    expected = candidate_evidence_chain(pointer_url, native_response,
        employer_response, source_sha256=source_sha256,
        expected_title=expected_title, employer_url=employer_url,
        company_name=company_name)
    return expected is not None and chain == expected


def validate_candidate_receipt(receipt, pointer_url, payload, *,
                               source_sha256, expected_title):
    """Recompute every candidate field at the persistence boundary.

    A receipt supplied by a worker callback is untrusted. Exact reconstruction
    binds the typed value to the durable source copy and native response again.
    """
    if not isinstance(receipt, dict):
        return False
    expected = candidate_receipt(pointer_url, payload,
                                 source_sha256=source_sha256,
                                 expected_title=expected_title)
    return expected is not None and receipt == expected


def validate_employer_page_candidate(receipt, native_receipt, pointer_url, payload, *,
                                     source_sha256, expected_title, employer_url,
                                     company_name, response):
    """Rebuild both untrusted candidates from their bound original inputs.

    This only verifies integrity and identity, not fetch policy or enrollment.
    """
    if not isinstance(receipt, dict):
        return False
    if not validate_candidate_receipt(native_receipt, pointer_url, payload,
                                      source_sha256=source_sha256,
                                      expected_title=expected_title):
        return False
    expected = _employer_page_candidate_from_validated_receipt(native_receipt, employer_url=employer_url,
                                       company_name=company_name, response=response)
    return expected is not None and receipt == expected
