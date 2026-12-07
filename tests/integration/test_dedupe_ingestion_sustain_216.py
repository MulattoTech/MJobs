import tempfile
import unittest
from pathlib import Path

from sqlalchemy import select, update

from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.company_discovery.sources import upsert_company_job_source
from services.discovery.company_feed import import_company_feed_jobs
from services.dedupe.ingestion_identity import (
    canonical_ingestion_decision, canonical_ingestion_job, lock_company_ingestion,
)


class DedupeIngestionSustain216Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.url = f"sqlite:///{(self.root / 'dedupe.db').as_posix()}"
        self.store = Store(self.url)
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "company",
                "name": "Synthetic Employer",
                "domain": "example.test",
            })

    def tearDown(self):
        self.store.engine.dispose()
        self.temp.cleanup()

    def source(self, provider, tenant, origin):
        return upsert_company_job_source(
            self.store,
            company_id="company",
            provider=provider,
            tenant_identifier=tenant,
            feed_url=f"{origin}/jobs.xml",
            collection_strategy="RSS",
            discovered_automatically=True,
        )

    def ingest(self, source, *, requisition, application_url, title="Platform Engineer",
               description="Build and operate synthetic platform services.", location="Dallas, TX"):
        return import_company_feed_jobs(
            self.store,
            company_id="company",
            source_id=source["id"],
            provider=source["provider"],
            tenant=source["tenant"],
            endpoint=source["endpoint"],
            strategy="RSS",
            items=[{
                "guid": requisition,
                "title": title,
                "description": description,
                "location": location,
                "link": application_url,
            }],
            fetch_available=True,
        )

    def persisted_identity(self):
        with self.store.engine.connect() as connection:
            jobs = [dict(row) for row in connection.execute(
                select(m.jobs).order_by(m.jobs.c.id)
            ).mappings()]
            postings = [dict(row) for row in connection.execute(
                select(m.postings).order_by(m.postings.c.id)
            ).mappings()]
        return jobs, postings

    def reopen(self):
        self.store.engine.dispose()
        self.store = Store(self.url)

    def test_exact_replay_and_same_ats_requisition_keep_durable_posting_identity(self):
        first = self.source("rss", "acme", "https://one.example.test")
        second = self.source("rss", "acme", "https://two.example.test")
        application_url = "https://apply.example.test/jobs/REQ-100"

        self.assertEqual(self.ingest(
            first, requisition="REQ-100", application_url=application_url), 1)
        self.assertEqual(self.ingest(
            first, requisition="REQ-100", application_url=application_url), 1)
        self.assertEqual(self.ingest(
            second, requisition="REQ-100", application_url=application_url), 1)

        jobs_before, postings_before = self.persisted_identity()
        self.assertEqual(len(jobs_before), 1)
        self.assertEqual(len(postings_before), 2)
        self.assertEqual({row["job_id"] for row in postings_before}, {jobs_before[0]["id"]})
        self.assertEqual(len({row["source"] for row in postings_before}), 2)
        self.assertEqual(len({row["source_job_id"] for row in postings_before}), 2)

        self.reopen()
        jobs_after, postings_after = self.persisted_identity()
        self.assertEqual(jobs_after, jobs_before)
        self.assertEqual(postings_after, postings_before)

    def test_cross_provider_exact_route_attaches_to_one_canonical_job_after_reopen(self):
        employer = self.source("rss", "employer", "https://employer.example.test")
        aggregator = self.source("feed", "aggregator", "https://board.example.test")
        application_url = "https://apply.example.test/jobs/REQ-200"

        self.ingest(employer, requisition="REQ-200", application_url=application_url)
        self.ingest(
            aggregator,
            requisition="listing-999",
            application_url=application_url,
            title="Platform Systems Engineer",
            description="Build and operate synthetic platform systems.",
        )

        jobs_before, postings_before = self.persisted_identity()
        self.assertEqual(len(jobs_before), 1)
        self.assertEqual(len(postings_before), 2)
        self.assertEqual({row["job_id"] for row in postings_before}, {jobs_before[0]["id"]})
        self.assertEqual(len({row["source"] for row in postings_before}), 2)

        self.reopen()
        jobs_after, postings_after = self.persisted_identity()
        self.assertEqual(jobs_after, jobs_before)
        self.assertEqual(postings_after, postings_before)

    def test_distinct_application_routes_remain_distinct_after_reopen(self):
        source = self.source("rss", "acme", "https://employer.example.test")

        self.ingest(
            source,
            requisition="REQ-DALLAS",
            application_url="https://apply.example.test/jobs/REQ-DALLAS",
            location="Dallas, TX",
        )
        self.ingest(
            source,
            requisition="REQ-AUSTIN",
            application_url="https://apply.example.test/jobs/REQ-AUSTIN",
            location="Austin, TX",
        )

        jobs_before, postings_before = self.persisted_identity()
        self.assertEqual(len(jobs_before), 2)
        self.assertEqual(len(postings_before), 2)
        self.assertEqual(len({row["job_id"] for row in postings_before}), 2)

        self.reopen()
        jobs_after, postings_after = self.persisted_identity()
        self.assertEqual(jobs_after, jobs_before)
        self.assertEqual(postings_after, postings_before)


    def select_identity(self, **overrides):
        arguments = {
            "company_id": "company",
            "proposed_id": "unseen-job",
            "posting_id": "unseen-posting",
            "application_url": "https://apply.example.test/jobs/UNSEEN",
            "provider": "feed",
            "tenant": "other-board",
            "requisition": "UNSEEN",
            "batch_identities": {},
        }
        arguments.update(overrides)
        with self.store.engine.begin() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            lock_company_ingestion(connection, [arguments["company_id"]])
            decision = canonical_ingestion_decision(connection, **arguments)
            self.assertEqual(
                canonical_ingestion_job(connection, **arguments), decision.job)
        return decision

    def test_decision_distinguishes_posting_binding_from_existing_proposed_job(self):
        source = self.source("rss", "acme", "https://employer.example.test")
        for requisition in ("REQ-FIRST", "REQ-SECOND"):
            self.ingest(
                source, requisition=requisition,
                application_url=f"https://apply.example.test/jobs/{requisition}")
        jobs_before, postings_before = self.persisted_identity()
        first = next(job for job in jobs_before if job["requisition"] == "REQ-FIRST")
        second = next(job for job in jobs_before if job["requisition"] == "REQ-SECOND")
        posting = next(row for row in postings_before if row["job_id"] == first["id"])
        self.reopen()

        bound = self.select_identity(
            posting_id=posting["id"], proposed_id=second["id"])
        self.assertEqual(bound.reason, "EXISTING_POSTING_BINDING")
        self.assertIsInstance(bound.job, dict)
        self.assertEqual(bound.job, first)

        proposed = self.select_identity(proposed_id=second["id"])
        self.assertEqual(proposed.reason, "EXISTING_PROPOSED_JOB")
        self.assertEqual(proposed.job, second)
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))

    def test_decision_reports_ats_identity_despite_changed_application_url(self):
        source = self.source("rss", "acme", "https://employer.example.test")
        self.ingest(
            source, requisition="REQ-ATS",
            application_url="https://apply.example.test/jobs/REQ-ATS")
        jobs_before, postings_before = self.persisted_identity()
        self.reopen()

        decision = self.select_identity(
            provider="rss", tenant="acme", requisition="REQ-ATS",
            application_url="https://new-apply.example.test/positions/CHANGED")
        self.assertEqual(decision.reason, "UNIQUE_ATS_IDENTITY")
        self.assertEqual(decision.job, jobs_before[0])
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))

    def test_decision_reports_specific_route_for_a_different_incoming_identity(self):
        source = self.source("rss", "employer", "https://employer.example.test")
        application_url = "https://apply.example.test/jobs/REQ-ROUTE"
        self.ingest(source, requisition="REQ-ROUTE", application_url=application_url)
        jobs_before, postings_before = self.persisted_identity()
        self.reopen()

        decision = self.select_identity(application_url=application_url)
        self.assertEqual(decision.reason, "UNIQUE_SPECIFIC_APPLICATION_ROUTE")
        self.assertEqual(decision.job, jobs_before[0])
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))

    def test_decision_refuses_unsafe_unmatched_and_conflicting_routes(self):
        empty = self.persisted_identity()
        decision = self.select_identity()
        self.assertEqual(decision.reason, "NO_SAFE_TARGET")
        self.assertIsNone(decision.job)
        self.reopen()
        self.assertEqual(self.persisted_identity(), empty)

        source = self.source("rss", "acme", "https://employer.example.test")
        application_url = "https://apply.example.test/jobs/REQ-GUARD"
        self.ingest(source, requisition="REQ-GUARD", application_url=application_url)
        jobs_before, postings_before = self.persisted_identity()
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "other-company", "name": "Other Synthetic Employer",
                "domain": "other.example.test",
            })
        cases = (
            ("landing", {"application_url": "https://apply.example.test/jobs"}),
            ("unmatched", {"application_url": "https://apply.example.test/jobs/OTHER"}),
            ("credentials", {
                "application_url": "https://user:password@apply.example.test/jobs/REQ-GUARD"}),
            ("company_scope", {
                "company_id": "other-company", "application_url": application_url}),
            ("native_requisition_conflict", {
                "provider": "rss", "tenant": "acme", "requisition": "OTHER",
                "application_url": application_url}),
            ("batch_requisition_conflict", {
                "application_url": application_url,
                "batch_identities": {
                    jobs_before[0]["id"]: [("feed", "other-board", "OTHER")],
                }}),
        )
        for boundary, arguments in cases:
            with self.subTest(boundary=boundary):
                decision = self.select_identity(**arguments)
                self.assertEqual(decision.reason, "NO_SAFE_TARGET")
                self.assertIsNone(decision.job)
        self.reopen()
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))

    def test_decision_refuses_one_specific_route_shared_by_distinct_jobs(self):
        source = self.source("rss", "acme", "https://employer.example.test")
        for requisition in ("REQ-ONE", "REQ-TWO"):
            self.ingest(
                source, requisition=requisition,
                application_url=f"https://apply.example.test/jobs/{requisition}")
        jobs_before, postings_before = self.persisted_identity()
        self.assertEqual(len(jobs_before), 2)
        shared_url = "https://apply.example.test/jobs/SHARED"
        with self.store.engine.begin() as connection:
            connection.execute(update(m.routes).where(
                m.routes.c.company_id == "company").values(url=shared_url))
            routes = connection.execute(select(m.routes).where(
                m.routes.c.company_id == "company")).mappings().all()
            self.assertEqual({row["job_id"] for row in routes},
                             {job["id"] for job in jobs_before})
            self.assertEqual({row["url"] for row in routes}, {shared_url})
        self.reopen()

        decision = self.select_identity(application_url=shared_url)
        self.assertEqual(decision.reason, "NO_SAFE_TARGET")
        self.assertIsNone(decision.job)
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))

    def test_decision_and_legacy_api_preserve_cross_company_identity_errors(self):
        source = self.source("rss", "acme", "https://employer.example.test")
        self.ingest(
            source, requisition="REQ-OWNER",
            application_url="https://apply.example.test/jobs/REQ-OWNER")
        jobs_before, postings_before = self.persisted_identity()
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "other-company", "name": "Other Synthetic Employer",
                "domain": "other.example.test",
            })
        for identity, posting_id, proposed_id in (
            ("posting", postings_before[0]["id"], "unseen-job"),
            ("proposed", "unseen-posting", jobs_before[0]["id"]),
        ):
            for api in (canonical_ingestion_decision, canonical_ingestion_job):
                with self.subTest(identity=identity, api=api.__name__):
                    with self.store.engine.begin() as connection:
                        connection.exec_driver_sql("BEGIN IMMEDIATE")
                        lock_company_ingestion(connection, ["other-company"])
                        with self.assertRaisesRegex(
                                ValueError, "^SOURCE_VALUE_CANONICAL_IDENTITY_MISMATCH$"):
                            api(
                                connection, company_id="other-company",
                                proposed_id=proposed_id, posting_id=posting_id,
                                application_url="https://apply.example.test/jobs/REQ-OWNER",
                                provider="feed", tenant="other-board", requisition="UNSEEN",
                                batch_identities={})
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))

    def test_decision_does_not_commit_the_callers_transaction(self):
        source = self.source("rss", "acme", "https://employer.example.test")
        self.ingest(
            source, requisition="REQ-ROLLBACK",
            application_url="https://apply.example.test/jobs/REQ-ROLLBACK")
        jobs_before, postings_before = self.persisted_identity()
        arguments = {
            "company_id": "company",
            "proposed_id": "unseen-job",
            "posting_id": postings_before[0]["id"],
            "application_url": "https://apply.example.test/jobs/REQ-ROLLBACK",
            "provider": "rss", "tenant": "acme", "requisition": "REQ-ROLLBACK",
            "batch_identities": {},
        }
        pending = {**jobs_before[0], "title": "Uncommitted selection title"}
        with self.assertRaisesRegex(RuntimeError, "^ROLL_BACK_SELECTION$"):
            with self.store.engine.begin() as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                lock_company_ingestion(connection, ["company"])
                connection.execute(update(m.jobs).where(
                    m.jobs.c.id == pending["id"]).values(title=pending["title"]))
                decision = canonical_ingestion_decision(connection, **arguments)
                self.assertEqual(decision.reason, "EXISTING_POSTING_BINDING")
                self.assertEqual(decision.job, pending)
                self.assertEqual(canonical_ingestion_job(connection, **arguments), pending)
                raise RuntimeError("ROLL_BACK_SELECTION")
        self.reopen()
        self.assertEqual(self.persisted_identity(), (jobs_before, postings_before))


if __name__ == "__main__":
    unittest.main()
