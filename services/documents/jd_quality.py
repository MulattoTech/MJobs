"""Local, snapshot-bound JD keyword evidence and one-pass regeneration."""
from types import MappingProxyType
import re

from services.documents.errors import PreparationError


MAX_REGENERATIONS = 1
MAX_SKILLS = 1000
MAX_FACTS = 1000
MAX_PARAGRAPHS = 1000
MAX_PARAGRAPH_CHARS = 100_000
MAX_CANDIDATE_CHARS = 1_000_000
MAX_FACT_TEXT_CHARS = MAX_PARAGRAPH_CHARS
MAX_FACT_SOURCE_CHARS = 10_000
MAX_TOTAL_FACT_TEXT_CHARS = 2_000_000
# Bound pattern-length × scanned-text work across both audit passes.
MAX_AUDIT_REGEX_WORK = 50_000_000
_HEX_SHA256 = re.compile(r'^[0-9a-f]{64}$')
_VALID_CLAIM_DECISIONS = {'PRESERVED_EXACT', 'USER_ATTESTED_FACTUAL_PARAPHRASE'}
_VALID_VALIDATION_STRATEGIES = {
    'DETERMINISTIC_EXACT_FACT_PRESERVATION',
    'USER_REVIEWED_FACTUAL_PARAPHRASE_WITH_EXACT_NUMERIC_PRESERVATION',
}


def _validate_snapshot(job_id, profile_version, expected_profile_version,
                       job_fingerprint, expected_job_fingerprint):
    if (type(job_id) is not str or not job_id or len(job_id) > 128
            or type(profile_version) is not str or not _HEX_SHA256.fullmatch(profile_version)
            or type(expected_profile_version) is not str
            or not _HEX_SHA256.fullmatch(expected_profile_version)
            or type(job_fingerprint) is not str or not _HEX_SHA256.fullmatch(job_fingerprint)
            or type(expected_job_fingerprint) is not str
            or not _HEX_SHA256.fullmatch(expected_job_fingerprint)
            or profile_version != expected_profile_version
            or job_fingerprint != expected_job_fingerprint):
        raise PreparationError('JD_QUALITY_CONTEXT_STALE', 'Reload the saved profile and job before auditing generated content')


def _skill_terms(values):
    if (type(values) is not list or len(values) > MAX_SKILLS
            or any(type(value) is not str or not value.strip() or len(value) > 100
                   for value in values)):
        raise ValueError('Saved job skill terms are invalid')
    result = []
    seen = set()
    for value in values:
        term = ' '.join(value.split())
        key = term.casefold()
        if key not in seen:
            seen.add(key)
            result.append(term)
    return result


def _eligible_facts(values):
    if type(values) is not list or len(values) > MAX_FACTS:
        raise ValueError('Approved career facts are invalid')
    result = []
    seen = set()
    total_chars = 0
    for row in values:
        identifier = row.get('fact_id') if isinstance(row, dict) else None
        text = row.get('text') if isinstance(row, dict) else None
        source = row.get('source') if isinstance(row, dict) else None
        confidence = row.get('confidence') if isinstance(row, dict) else None
        if (type(identifier) is not str or not identifier or len(identifier) > 128
                or identifier in seen or type(text) is not str or not text.strip()
                or len(text) > MAX_FACT_TEXT_CHARS or type(source) is not str
                or not source.strip() or len(source) > MAX_FACT_SOURCE_CHARS
                or row.get('verified') is not True or row.get('user_approved') is not True
                or type(confidence) not in (int, float) or not 80 <= confidence <= 100):
            raise ValueError('Approved career facts are invalid')
        total_chars += len(text)
        if total_chars > MAX_TOTAL_FACT_TEXT_CHARS:
            raise ValueError('Approved career facts exceed the audit size limit')
        seen.add(identifier)
        result.append({'fact_id': identifier, 'text': text})
    return result


def _candidate(value, approved_ids):
    if not isinstance(value, dict):
        raise ValueError('Generated document candidate is invalid')
    paragraphs = value.get('paragraphs')
    fact_ids = value.get('fact_ids')
    fact_paragraphs = value.get('fact_paragraphs')
    if (type(paragraphs) is not list or len(paragraphs) > MAX_PARAGRAPHS
            or any(type(text) is not str or len(text) > MAX_PARAGRAPH_CHARS
                   for text in paragraphs)
            or sum(len(text) for text in paragraphs) > MAX_CANDIDATE_CHARS
            or type(fact_ids) is not list or len(fact_ids) > MAX_FACTS
            or any(type(identifier) is not str or not identifier or len(identifier) > 128
                   for identifier in fact_ids)
            or len(set(fact_ids)) != len(fact_ids)
            or not isinstance(fact_paragraphs, dict)
            or set(fact_paragraphs) != set(fact_ids)
            or any(type(identifier) is not str or type(text) is not str
                   or not text.strip() or len(text) > MAX_PARAGRAPH_CHARS
                   or text not in paragraphs
                   for identifier, text in fact_paragraphs.items())
            or sum(len(text) for text in fact_paragraphs.values()) > MAX_CANDIDATE_CHARS):
        raise ValueError('Generated document candidate is invalid')
    if not set(fact_ids).issubset(approved_ids):
        raise PreparationError('UNSUPPORTED_CLAIM', 'Generated document references an unapproved career fact')
    return {'paragraphs': list(paragraphs), 'fact_ids': list(fact_ids),
            'fact_paragraphs': dict(fact_paragraphs)}


def _term_pattern(term):
    words = term.casefold().split()
    return re.compile(r'(?<!\w)' + r'\s+'.join(re.escape(word) for word in words) + r'(?!\w)')


def _candidate_scan_work(patterns, fact_texts, candidate):
    """Return folded candidate evidence and a conservative matching-work estimate."""
    candidate_texts = {
        identifier: text.casefold()
        for identifier, text in candidate['fact_paragraphs'].items()
    }
    if not patterns:
        return candidate_texts, 0
    pattern_chars = sum(len(pattern.pattern) for _, pattern in patterns)
    scan_chars = (sum(len(text) for text in fact_texts.values())
                  + sum(len(text) for text in candidate_texts.values()))
    normalization_chars = sum(len(text) for text in candidate['fact_paragraphs'].values())
    return candidate_texts, pattern_chars * scan_chars + normalization_chars


def _check_audit_work(work_used, additional_work):
    total_work = work_used + additional_work
    if total_work > MAX_AUDIT_REGEX_WORK:
        raise ValueError('JD quality audit exceeds the audit matching work limit')
    return total_work


def _audit(patterns, candidate, fact_texts, candidate_texts):
    selected = set(candidate['fact_ids'])
    keyword_mentions = []
    supported_gaps = []
    source_supported_unmentioned = []
    unsupported_gaps = []
    for term, pattern in patterns:
        supporting = [identifier for identifier, text in fact_texts.items()
                      if pattern.search(text)]
        supporting_ids = set(supporting)
        selected_support = [identifier for identifier in candidate['fact_ids']
                            if identifier in supporting_ids]
        mentioned = [identifier for identifier in selected_support
                     if pattern.search(candidate_texts[identifier])]
        if mentioned:
            keyword_mentions.append({'term': term, 'fact_ids': mentioned})
        elif supporting:
            omitted_support = [identifier for identifier in supporting if identifier not in selected]
            unmentioned_support = [identifier for identifier in selected_support
                                   if not pattern.search(candidate['fact_paragraphs'][identifier].casefold())]
            if omitted_support:
                supported_gaps.append({'term': term, 'fact_ids': omitted_support})
            if unmentioned_support:
                source_supported_unmentioned.append({'term': term, 'fact_ids': unmentioned_support})
        else:
            unsupported_gaps.append(term)
    return {
        'keyword_mentions': keyword_mentions,
        'supported_gaps': supported_gaps,
        'source_supported_unmentioned': source_supported_unmentioned,
        'unsupported_gaps': unsupported_gaps,
        'fact_ids': list(candidate['fact_ids']),
    }


def _validate_candidate(candidate, validate):
    result = validate({
        'paragraphs': list(candidate['paragraphs']),
        'fact_ids': list(candidate['fact_ids']),
        'fact_paragraphs': dict(candidate['fact_paragraphs']),
    })
    if (not isinstance(result, dict)
            or result.get('strategy') not in _VALID_VALIDATION_STRATEGIES
            or type(result.get('claims')) is not list):
        raise PreparationError('UNSUPPORTED_CLAIM', 'Generated document lacks a successful factual validation receipt')
    claims = result['claims']
    if (any(not isinstance(claim, dict) or type(claim.get('fact_id')) is not str
            or claim.get('decision') not in _VALID_CLAIM_DECISIONS for claim in claims)
            or [claim['fact_id'] for claim in claims] != candidate['fact_ids']):
        raise PreparationError('UNSUPPORTED_CLAIM', 'Generated document lacks a successful factual validation receipt')


def audit_and_regenerate(*, job_id, profile_version, expected_profile_version,
                         job_fingerprint, expected_job_fingerprint, job_skills,
                         candidate, approved_facts, validate_candidate,
                         regenerate_candidate=None):
    """Audit exact JD terms and permit one feedback pass over approved fact IDs.

    Keyword mentions must occur in the rendered factual paragraph mapped to a
    selected, validated fact ID and in that approved source fact. The report
    distinguishes literal keyword presence from qualification and contains no
    career-fact text. A regeneration callback receives immutable fact IDs and
    keyword feedback only; it never receives candidate paragraphs. The callback
    must return a candidate that the exact fact validator accepts.
    """
    _validate_snapshot(job_id, profile_version, expected_profile_version,
                       job_fingerprint, expected_job_fingerprint)
    terms = _skill_terms(job_skills)
    fact_rows = _eligible_facts(approved_facts)
    patterns = [(term, _term_pattern(term)) for term in terms]
    fact_texts = {row['fact_id']: row['text'].casefold() for row in fact_rows} if patterns else {}
    work_used = sum(len(row['text']) for row in fact_rows) if patterns else 0
    work_used += sum(len(pattern.pattern) for _, pattern in patterns)
    approved_ids = {row['fact_id'] for row in fact_rows}
    if not callable(validate_candidate):
        raise ValueError('Candidate validation is required')

    current = _candidate(candidate, approved_ids)
    candidate_texts, scan_work = _candidate_scan_work(patterns, fact_texts, current)
    work_used = _check_audit_work(work_used, scan_work)
    _validate_candidate(current, validate_candidate)
    before = _audit(patterns, current, fact_texts, candidate_texts)
    after = before
    regeneration_count = 0
    added_fact_ids = []

    if callable(regenerate_candidate) and before['supported_gaps']:
        baseline_fact_ids = tuple(current['fact_ids'])
        allowed_addition_ids = frozenset(
            identifier for row in before['supported_gaps'] for identifier in row['fact_ids'])
        feedback = MappingProxyType({
            'missing_supported_skills': tuple(row['term'] for row in before['supported_gaps']),
            'supported_fact_ids': tuple(identifier for identifier in
                                        dict.fromkeys(identifier for row in before['supported_gaps']
                                                      for identifier in row['fact_ids'])),
        })
        regenerated = _candidate(
            regenerate_candidate(baseline_fact_ids, feedback), approved_ids)
        additions = [identifier for identifier in regenerated['fact_ids']
                     if identifier not in baseline_fact_ids]
        if (not set(baseline_fact_ids).issubset(regenerated['fact_ids'])
                or not set(additions).issubset(allowed_addition_ids)):
            raise PreparationError(
                'UNSUPPORTED_CLAIM',
                'Regenerated document changed facts outside the approved feedback selection',
            )
        regeneration_count = 1
        added_fact_ids = additions
        current = regenerated
        candidate_texts, scan_work = _candidate_scan_work(patterns, fact_texts, current)
        work_used = _check_audit_work(work_used, scan_work)
        _validate_candidate(current, validate_candidate)
        after = _audit(patterns, current, fact_texts, candidate_texts)

    return {
        'schema_version': 1,
        'job_id': job_id,
        'job_fingerprint': job_fingerprint,
        'profile_version': profile_version,
        'interpretation': 'EXACT_TERM_PRESENCE_NOT_QUALIFICATION',
        'max_regenerations': MAX_REGENERATIONS,
        'regeneration_count': regeneration_count,
        'added_fact_ids': added_fact_ids,
        'factual_validation': 'PASS',
        'before': before,
        'after': after,
    }
