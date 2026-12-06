"""Prepared resumes persist the local JD audit with their fact provenance."""
import unittest

from sqlalchemy import select, update

from fixtures.mock_server import fixture_server
from packages.persistence import models as m
from services.discovery.pipeline import discover
from services.documents.generate import prepare
from services.documents.history import application_documents
from services.documents.tailor import target_fingerprint
from tests.integration import test_document_provenance as fixtures


class JDQualityAuditIntegrationTests(unittest.TestCase):
    setUp = fixtures.DocumentProvenanceTests.setUp
    tearDown = fixtures.DocumentProvenanceTests.tearDown

    def test_prepared_resume_persists_versioned_audit_and_receipt_binding(self):
        with fixture_server() as origin:
            discover(self.store, origin, 'fixture')
            job = self.store.jobs()[0]
            with self.store.engine.begin() as connection:
                connection.execute(update(m.jobs).where(m.jobs.c.id == job['id']).values(
                    skills=['Python', 'SQL', 'Kubernetes']))

            application_id = prepare(
                self.store, job['id'], 'fixture', self.root, tailor_resume=True)

        resume = next(row for row in application_documents(self.store, application_id)
                      if row['kind'] == 'resume')
        audit = resume['generation_context']['jd_quality_audit']
        saved_job = self.store.job(job['id'])
        self.assertEqual(audit['schema_version'], 1)
        self.assertEqual(audit['max_regenerations'], 1)
        self.assertEqual(audit['regeneration_count'], 0)
        self.assertEqual(audit['factual_validation'], 'PASS')
        self.assertEqual(audit['job_id'], job['id'])
        self.assertEqual(audit['job_fingerprint'], target_fingerprint(saved_job))
        self.assertEqual(audit['profile_version'], self.store.profile('fixture')['version'])
        self.assertEqual(audit['application_id'], application_id)
        self.assertEqual(audit['document_id'], resume['id'])
        self.assertEqual(audit['document_version'], resume['version'])
        self.assertEqual(audit['artifact_sha256'], resume['sha256'])
        self.assertEqual(audit['before']['keyword_mentions'], [
            {'term': 'Python', 'fact_ids': ['python']},
            {'term': 'SQL', 'fact_ids': ['sql']},
        ])
        self.assertEqual(audit['before']['unsupported_gaps'], ['Kubernetes'])
        self.assertEqual(audit['after'], audit['before'])
        self.assertNotIn('facts_used', audit)

        with self.store.engine.connect() as connection:
            receipt = connection.execute(select(m.audit).where(
                m.audit.c.entity_id == application_id,
                m.audit.c.action == 'DOCUMENTS_VALIDATED')).mappings().one()
        resume_receipt = next(row for row in receipt['payload']['documents']
                              if row['id'] == resume['id'])
        self.assertEqual(resume_receipt['jd_quality_audit'], audit)
        self.assertEqual(resume_receipt['sha256'], resume['sha256'])

        reopened = type(self.store)(self.store.url)
        try:
            reopened_resume = next(row for row in application_documents(reopened, application_id)
                                   if row['id'] == resume['id'])
            self.assertEqual(reopened_resume['generation_context']['jd_quality_audit'], audit)
        finally:
            reopened.engine.dispose()


if __name__ == '__main__':
    unittest.main()
