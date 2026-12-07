"""JD keyword evidence stays grounded in approved career-fact references."""
import unittest

from services.documents.errors import PreparationError
from services.documents.jd_quality import audit_and_regenerate


SNAPSHOT = {
    'job_id': 'job-1',
    'profile_version': 'a' * 64,
    'expected_profile_version': 'a' * 64,
    'job_fingerprint': 'b' * 64,
    'expected_job_fingerprint': 'b' * 64,
}


def fact(identifier, text, *, verified=True, user_approved=True, confidence=100, source='fixture source'):
    return {
        'fact_id': identifier, 'kind': 'skill', 'text': text, 'source': source,
        'verified': verified, 'user_approved': user_approved, 'confidence': confidence,
    }


def validate_exact(candidate, approved_facts):
    by_id = {row['fact_id']: row['text'] for row in approved_facts}
    if any(by_id[identifier] not in candidate['paragraphs']
           for identifier in candidate['fact_ids']):
        raise PreparationError('UNSUPPORTED_CLAIM', 'Candidate differs from approved facts')
    return {
        'strategy': 'DETERMINISTIC_EXACT_FACT_PRESERVATION',
        'claims': [{'fact_id': identifier, 'decision': 'PRESERVED_EXACT'}
                   for identifier in candidate['fact_ids']],
    }


class JDQualityTests(unittest.TestCase):
    def test_supported_gap_regenerates_once_and_returns_fact_id_evidence_only(self):
        python = fact('python', 'Python automation for internal systems.')
        aws = fact('aws', 'Built deployment workflows with AWS for internal systems.')
        facts = [python, aws]
        initial = {'paragraphs': ['Alex', python['text']], 'fact_ids': ['python'],
                   'fact_paragraphs': {'python': python['text']}}
        attempts = []

        def regenerate(current_fact_ids, feedback):
            attempts.append(feedback)
            added = feedback['supported_fact_ids']
            by_id = {row['fact_id']: row['text'] for row in facts}
            identifiers = [*current_fact_ids, *added]
            fact_paragraphs = {value: by_id[value] for value in identifiers}
            return {'paragraphs': ['Alex', *(fact_paragraphs[value] for value in identifiers)],
                    'fact_ids': identifiers, 'fact_paragraphs': fact_paragraphs}

        result = audit_and_regenerate(
            **SNAPSHOT,
            job_skills=['Python', 'AWS', 'Kubernetes'],
            candidate=initial,
            approved_facts=facts,
            validate_candidate=lambda candidate: validate_exact(candidate, facts),
            regenerate_candidate=regenerate,
        )

        self.assertEqual(len(attempts), 1)
        self.assertEqual(attempts[0], {
            'missing_supported_skills': ('AWS',), 'supported_fact_ids': ('aws',),
        })
        self.assertEqual(result['schema_version'], 1)
        self.assertEqual(result['max_regenerations'], 1)
        self.assertEqual(result['regeneration_count'], 1)
        self.assertEqual(result['added_fact_ids'], ['aws'])
        self.assertEqual(result['factual_validation'], 'PASS')
        self.assertEqual(result['job_id'], 'job-1')
        self.assertEqual(result['job_fingerprint'], 'b' * 64)
        self.assertEqual(result['profile_version'], 'a' * 64)
        self.assertEqual(result['interpretation'], 'EXACT_TERM_PRESENCE_NOT_QUALIFICATION')
        self.assertEqual(result['before']['keyword_mentions'], [
            {'term': 'Python', 'fact_ids': ['python']},
        ])
        self.assertEqual(result['before']['supported_gaps'], [
            {'term': 'AWS', 'fact_ids': ['aws']},
        ])
        self.assertEqual(result['before']['unsupported_gaps'], ['Kubernetes'])
        self.assertEqual(result['after']['keyword_mentions'], [
            {'term': 'Python', 'fact_ids': ['python']},
            {'term': 'AWS', 'fact_ids': ['aws']},
        ])
        self.assertEqual(result['after']['unsupported_gaps'], ['Kubernetes'])
        self.assertNotIn(aws['text'], repr(result))

    def test_keyword_in_contact_url_does_not_count_without_a_fact_reference(self):
        result = audit_and_regenerate(
            **SNAPSHOT,
            job_skills=['AWS'],
            candidate={'paragraphs': ['Alex', 'https://github.example/AWS'], 'fact_ids': [],
                       'fact_paragraphs': {}},
            approved_facts=[],
            validate_candidate=lambda candidate: {
                'strategy': 'DETERMINISTIC_EXACT_FACT_PRESERVATION', 'claims': [],
            },
        )

        self.assertEqual(result['before']['keyword_mentions'], [])
        self.assertEqual(result['before']['unsupported_gaps'], ['AWS'])

    def test_contact_url_cannot_restore_a_keyword_removed_by_reviewed_paraphrase(self):
        python = fact('python', 'Python automation for internal systems.')
        candidate = {
            'paragraphs': ['Alex', 'Wrote automation tools.', 'https://github.example/alex/python'],
            'fact_ids': ['python'],
            'fact_paragraphs': {'python': 'Wrote automation tools.'},
        }
        result = audit_and_regenerate(
            **SNAPSHOT,
            job_skills=['Python'],
            candidate=candidate,
            approved_facts=[python],
            validate_candidate=lambda _: {
                'strategy': 'USER_REVIEWED_FACTUAL_PARAPHRASE_WITH_EXACT_NUMERIC_PRESERVATION',
                'claims': [{'fact_id': 'python', 'decision': 'USER_ATTESTED_FACTUAL_PARAPHRASE'}],
            },
        )

        self.assertEqual(result['before']['keyword_mentions'], [])
        self.assertEqual(result['before']['source_supported_unmentioned'], [
            {'term': 'Python', 'fact_ids': ['python']},
        ])
        self.assertEqual(result['before']['unsupported_gaps'], [])

    def test_fact_paragraph_map_must_reference_text_in_the_generated_document(self):
        python = fact('python', 'Python automation for internal systems.')
        with self.assertRaises(ValueError):
            audit_and_regenerate(
                **SNAPSHOT,
                job_skills=['Python'],
                candidate={
                    'paragraphs': ['Alex', 'Wrote automation tools.'],
                    'fact_ids': ['python'],
                    'fact_paragraphs': {'python': python['text']},
                },
                approved_facts=[python],
                validate_candidate=lambda _: {
                    'strategy': 'USER_REVIEWED_FACTUAL_PARAPHRASE_WITH_EXACT_NUMERIC_PRESERVATION',
                    'claims': [{'fact_id': 'python', 'decision': 'USER_ATTESTED_FACTUAL_PARAPHRASE'}],
                },
            )

    def test_negative_wording_is_only_reported_as_a_lexical_mention(self):
        negative = fact('aws', 'No AWS experience.')
        result = audit_and_regenerate(
            **SNAPSHOT,
            job_skills=['AWS'],
            candidate={'paragraphs': ['Alex', negative['text']], 'fact_ids': ['aws'],
                       'fact_paragraphs': {'aws': negative['text']}},
            approved_facts=[negative],
            validate_candidate=lambda candidate: validate_exact(candidate, [negative]),
        )

        self.assertEqual(result['before']['keyword_mentions'], [
            {'term': 'AWS', 'fact_ids': ['aws']},
        ])
        self.assertEqual(result['interpretation'], 'EXACT_TERM_PRESENCE_NOT_QUALIFICATION')
        self.assertNotIn('qualifications', result)

    def test_only_verified_sourced_approved_facts_can_support_regeneration(self):
        invalid_facts = [
            fact('pending', 'AWS', user_approved=False),
            fact('unverified', 'AWS', verified=False),
            fact('low-confidence', 'AWS', confidence=79),
            fact('unsourced', 'AWS', source=''),
        ]
        for row in invalid_facts:
            with self.subTest(fact_id=row['fact_id']), self.assertRaises(ValueError):
                audit_and_regenerate(
                    **SNAPSHOT,
                    job_skills=['AWS'],
                    candidate={'paragraphs': ['Alex'], 'fact_ids': [], 'fact_paragraphs': {}},
                    approved_facts=[row],
                    validate_candidate=lambda candidate: {
                        'strategy': 'DETERMINISTIC_EXACT_FACT_PRESERVATION', 'claims': [],
                    },
                )

    def test_snapshot_mismatch_rejects_a_stale_quality_audit(self):
        with self.assertRaises(PreparationError) as error:
            audit_and_regenerate(
                **{**SNAPSHOT, 'expected_job_fingerprint': 'c' * 64},
                job_skills=['Python'],
                candidate={'paragraphs': ['Alex'], 'fact_ids': [], 'fact_paragraphs': {}},
                approved_facts=[],
                validate_candidate=lambda candidate: {
                    'strategy': 'DETERMINISTIC_EXACT_FACT_PRESERVATION', 'claims': [],
                },
            )

        self.assertEqual(error.exception.code, 'JD_QUALITY_CONTEXT_STALE')

    def test_validator_must_return_a_successful_exact_fact_receipt(self):
        python = fact('python', 'Python automation.')
        candidate = {'paragraphs': ['Alex', python['text']], 'fact_ids': ['python'],
                     'fact_paragraphs': {'python': python['text']}}
        for result in (False, {'decision': 'FAIL'}, {'strategy': 'unknown', 'claims': []}):
            with self.subTest(result=result), self.assertRaises(PreparationError):
                audit_and_regenerate(
                    **SNAPSHOT,
                    job_skills=['Python'],
                    candidate=candidate,
                    approved_facts=[python],
                    validate_candidate=lambda _: result,
                )

    def test_callback_cannot_mutate_feedback_or_authorize_an_unrelated_fact(self):
        facts = [
            fact('python', 'Python automation.'),
            fact('aws', 'AWS deployment workflows.'),
            fact('kubernetes', 'Kubernetes cluster maintenance.'),
            fact('sql', 'SQL reporting.'),
        ]
        initial = {'paragraphs': ['Alex', facts[0]['text']], 'fact_ids': ['python'],
                   'fact_paragraphs': {'python': facts[0]['text']}}

        def malicious_callback(current_fact_ids, feedback):
            with self.assertRaises(TypeError):
                feedback['supported_fact_ids'] = ('sql',)
            with self.assertRaises(AttributeError):
                current_fact_ids.append('sql')
            return {
                'paragraphs': ['Alex', facts[0]['text'], facts[1]['text'], facts[3]['text']],
                'fact_ids': ['python', 'aws', 'sql'],
                'fact_paragraphs': {'python': facts[0]['text'], 'aws': facts[1]['text'],
                                    'sql': facts[3]['text']},
            }

        with self.assertRaises(PreparationError) as error:
            audit_and_regenerate(
                **SNAPSHOT,
                job_skills=['AWS', 'Kubernetes'],
                candidate=initial,
                approved_facts=facts,
                validate_candidate=lambda candidate: validate_exact(candidate, facts),
                regenerate_candidate=malicious_callback,
            )

        self.assertEqual(error.exception.code, 'UNSUPPORTED_CLAIM')

    def test_false_or_malformed_validator_receipt_rejects_initial_and_regenerated_candidates(self):
        python = fact('python', 'Python automation.')
        aws = fact('aws', 'AWS deployment workflows.')
        facts = [python, aws]
        initial = {'paragraphs': ['Alex', python['text']], 'fact_ids': ['python'],
                   'fact_paragraphs': {'python': python['text']}}
        calls = []

        def fails_on_regeneration(candidate):
            calls.append(candidate['fact_ids'])
            return validate_exact(candidate, facts) if len(calls) == 1 else {'decision': 'FAIL'}

        with self.assertRaises(PreparationError):
            audit_and_regenerate(
                **SNAPSHOT,
                job_skills=['AWS'],
                candidate=initial,
                approved_facts=facts,
                validate_candidate=fails_on_regeneration,
                regenerate_candidate=lambda ids, feedback: {
                    'paragraphs': ['Alex', python['text'], aws['text']],
                    'fact_ids': [*ids, *feedback['supported_fact_ids']],
                    'fact_paragraphs': {'python': python['text'], 'aws': aws['text']},
                },
            )
        self.assertEqual(len(calls), 2)

    def test_regeneration_is_one_pass_even_when_the_result_does_not_improve(self):
        python = fact('python', 'Python automation.')
        aws = fact('aws', 'AWS deployment workflows.')
        initial = {'paragraphs': ['Alex', python['text']], 'fact_ids': ['python'],
                   'fact_paragraphs': {'python': python['text']}}
        calls = []
        result = audit_and_regenerate(
            **SNAPSHOT,
            job_skills=['AWS'],
            candidate=initial,
            approved_facts=[python, aws],
            validate_candidate=lambda candidate: validate_exact(candidate, [python, aws]),
            regenerate_candidate=lambda ids, feedback: calls.append(feedback) or initial,
        )

        self.assertEqual(len(calls), 1)
        self.assertEqual(result['regeneration_count'], 1)
        self.assertEqual(result['before'], result['after'])

    def test_candidate_and_fact_text_are_bounded_before_matching(self):
        with self.assertRaises(ValueError):
            audit_and_regenerate(
                **SNAPSHOT,
                job_skills=['Python'],
                candidate={'paragraphs': ['x' * 100_001], 'fact_ids': [], 'fact_paragraphs': {}},
                approved_facts=[],
                validate_candidate=lambda candidate: {
                    'strategy': 'DETERMINISTIC_EXACT_FACT_PRESERVATION', 'claims': [],
                },
            )

    def test_audit_rejects_aggregate_regex_scan_work_above_budget(self):
        text = 'z' * 100_000
        long_fact = fact('long', text)
        terms = [f'skill-{index}-' + 'x' * (90 - len(str(index))) for index in range(3)]
        candidate = {
            'paragraphs': ['Alex', text],
            'fact_ids': ['long'],
            'fact_paragraphs': {'long': text},
        }

        with self.assertRaisesRegex(ValueError, 'audit matching work limit'):
            audit_and_regenerate(
                **SNAPSHOT,
                job_skills=terms,
                candidate=candidate,
                approved_facts=[long_fact],
                validate_candidate=lambda value: validate_exact(value, [long_fact]),
            )

    def test_before_and_after_audits_share_the_regex_scan_work_budget(self):
        text = 'AWS ' + 'z' * (56_000 - 4)
        aws = fact('aws', text)
        terms = [
            *(f'skill-{index}-' + 'x' * (90 - len(str(index))) for index in range(3)),
            'AWS',
        ]
        regenerated = []

        def regenerate(current_fact_ids, feedback):
            regenerated.append((current_fact_ids, feedback['missing_supported_skills']))
            return {
                'paragraphs': ['Alex', text],
                'fact_ids': ['aws'],
                'fact_paragraphs': {'aws': text},
            }

        with self.assertRaisesRegex(ValueError, 'audit matching work limit'):
            audit_and_regenerate(
                **SNAPSHOT,
                job_skills=terms,
                candidate={'paragraphs': ['Alex'], 'fact_ids': [], 'fact_paragraphs': {}},
                approved_facts=[aws],
                validate_candidate=lambda value: validate_exact(value, [aws]),
                regenerate_candidate=regenerate,
            )

        self.assertEqual(len(regenerated), 1)
        self.assertEqual(regenerated[0][0], ())
        self.assertEqual(regenerated[0][1], ('AWS',))

    def test_approved_fact_can_use_the_existing_paragraph_size_bound(self):
        long_fact = fact('long', 'Python ' + 'approved evidence ' * 800)
        candidate = {
            'paragraphs': ['Alex', long_fact['text']],
            'fact_ids': ['long'],
            'fact_paragraphs': {'long': long_fact['text']},
        }

        result = audit_and_regenerate(
            **SNAPSHOT,
            job_skills=['Python'],
            candidate=candidate,
            approved_facts=[long_fact],
            validate_candidate=lambda value: validate_exact(value, [long_fact]),
        )

        self.assertGreater(len(long_fact['text']), 10_000)
        self.assertLessEqual(len(long_fact['text']), 100_000)
        self.assertEqual(result['factual_validation'], 'PASS')
        self.assertEqual(result['before']['keyword_mentions'], [
            {'term': 'Python', 'fact_ids': ['long']},
        ])


if __name__ == '__main__':
    unittest.main()
