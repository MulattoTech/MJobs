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

def employer_page_candidate(native_receipt, *, pointer_url, native_payload,
                            source_sha256, expected_title,
                            employer_url, company_name, response):
    """Require independent same-job structured employer page and reciprocal ATS link.

    The caller must independently enforce DNS, robots, bounded fetches, source-copy
    and current DB authorization. This pure result is never sufficient to enroll.
    """
    from urllib.parse import urljoin, urlsplit

    from bs4 import BeautifulSoup

    from services.company_discovery.domain_acquisition import (
        _job_page_identity_matches, _same_origin,
    )

    if (not validate_candidate_receipt(
            native_receipt, pointer_url, native_payload,
            source_sha256=source_sha256, expected_title=expected_title)
            or native_receipt.get('schema') != SCHEMA
            or native_receipt.get('authority') != 'CANDIDATE_ONLY'
            or not isinstance(employer_url, str) or not isinstance(company_name, str)
            or not company_name.strip() or response is None):
        return None
    try:
        final_url = str(response.url)
        parsed = urlsplit(final_url)
        pointer = native_posting_pointer(native_receipt.get('listing_url'))
        if (pointer is None or not _same_origin(employer_url, final_url)
                or parsed.hostname in {'jobs.lever.co', 'jobs.eu.lever.co'}
                or response.status_code != 200
                or pointer['tenant'] != native_receipt.get('tenant')
                or pointer['posting_id'] != native_receipt.get('posting_id')
                or not _job_page_identity_matches({
                    'website': employer_url, 'native_job_id': pointer['posting_id'],
                    'title': native_receipt.get('title'),
                }, company_name, response)):
            return None
        html = response.text
        if len(html.encode('utf-8')) > 512 * 1024:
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
                'employer_html_sha256': hashlib.sha256(html.encode('utf-8')).hexdigest()}
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return None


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
