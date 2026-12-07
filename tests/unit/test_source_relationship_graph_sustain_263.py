"""Sustained fixture contract for durable source relationship lineage."""

from collections import deque
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from packages.persistence import models as m
from packages.persistence.store import Store
from services.company_discovery.sources import (
    link_company_parent,
    register_ats_tenant,
    set_company_source_enabled,
    upsert_company_job_source,
)
from services.operations.source_relationship_graph import read_source_relationship_graph
from tests.integration.test_spine import PROFILE


TIMESTAMP = "2026-10-24T12:00:00Z"


class SourceRelationshipGraphSustainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mjobs-source-graph-sustain-")
        self.addCleanup(self.temp.cleanup)
        self.database_url = f"sqlite:///{(Path(self.temp.name) / 'graph.db').as_posix()}"
        self.store = Store(self.database_url)
        self.addCleanup(self.store.engine.dispose)
        self.store.migrate()
        self.store.bind_workspace_mode("FIXTURE")
        for profile_id in ("fixture", "missing-node"):
            self.store.save_profile({
                **deepcopy(PROFILE),
                "id": profile_id,
                "email": f"{profile_id}@example.test",
            })

        with self.store.engine.begin() as connection:
            for company_id in ("company-a", "company-b", "company-c"):
                connection.execute(m.companies.insert().values(
                    id=company_id,
                    name=f"{company_id.title()} Systems",
                    domain=f"{company_id}.example.test",
                ))

        self.tenant_a = register_ats_tenant(
            self.store,
            "company-a",
            provider="greenhouse",
            tenant_identifier="tenant-a",
            confidence=0.95,
            evidence=["controlled fixture ownership"],
        )
        self.tenant_b = register_ats_tenant(
            self.store,
            "company-b",
            provider="greenhouse",
            tenant_identifier="tenant-a",
            confidence=0.95,
            evidence=["separate controlled fixture ownership"],
        )
        self.source_a = upsert_company_job_source(
            self.store,
            company_id="company-a",
            provider="greenhouse",
            tenant_identifier="tenant-a",
            career_url="https://company-a.example.test/careers",
            collection_strategy="FIXTURE",
            confidence=0.95,
            ats_tenant_id=self.tenant_a["id"],
            profile_id="fixture",
        )
        self.source_b = upsert_company_job_source(
            self.store,
            company_id="company-b",
            provider="greenhouse",
            tenant_identifier="tenant-a",
            career_url="https://company-b.example.test/careers",
            collection_strategy="FIXTURE",
            confidence=0.95,
            ats_tenant_id=self.tenant_b["id"],
        )
        self._seed_job_lineage()

        link_company_parent(self.store, "company-a", "company-b", "SUBSIDIARY")
        link_company_parent(self.store, "company-b", "company-c", "SUBSIDIARY")

    def _seed_job_lineage(self):
        with self.store.engine.begin() as connection:
            connection.execute(m.jobs.insert().values(
                id="job-a",
                company_id="company-a",
                requisition="REQ-A",
                title="Fixture Engineer",
                description="Controlled fixture description",
                skills=[],
                location="Remote",
                remote_type="REMOTE",
                attributes={},
            ))
            connection.execute(m.matches.insert().values(
                id="match-a",
                job_id="job-a",
                profile_id="fixture",
                profile_version="v1",
                score=100,
                missing=[],
                components={},
            ))
            connection.execute(m.postings.insert().values(
                id="posting-a",
                job_id="job-a",
                source="fixture-feed",
                source_job_id="posting-a",
                source_url="https://company-a.example.test/jobs/a",
                application_url="https://company-a.example.test/apply/a",
                raw={},
                fetched_at=TIMESTAMP,
            ))
            connection.execute(m.routes.insert().values(
                id="route-a",
                job_id="job-a",
                company_id="company-a",
                provider="greenhouse",
                tenant="tenant-a",
                requisition="REQ-A",
                url="https://company-a.example.test/apply/a",
            ))
            connection.execute(m.applications.insert().values(
                id="application-a",
                job_id="job-a",
                route_id="route-a",
                profile_id="fixture",
                profile_version="v1",
                state="DRAFT",
                target="MOCK",
                fact_ids=[],
                trace={},
                document_version=1,
                confirmation=None,
                created_at=TIMESTAMP,
                submitted_at=None,
            ))
            for suffix, source_id in (
                ("primary-1", self.source_a["id"]),
                ("primary-2", self.source_a["id"]),
                ("cross-company", self.source_b["id"]),
            ):
                snapshot_id = f"snapshot-{suffix}"
                quality_id = f"quality-{suffix}"
                connection.execute(m.posting_snapshots.insert().values(
                    id=snapshot_id,
                    posting_id="posting-a",
                    raw={},
                    sha256=(suffix[0] * 64),
                    retrieved_at=TIMESTAMP,
                ))
                connection.execute(m.source_quality_observations.insert().values(
                    id=quality_id,
                    company_source_id=source_id,
                    observed_at=TIMESTAMP,
                    succeeded=True,
                ))
                connection.execute(m.posting_value_candidates.insert().values(
                    id=f"candidate-{suffix}",
                    posting_id="posting-a",
                    posting_snapshot_id=snapshot_id,
                    company_source_id=source_id,
                    quality_observation_id=quality_id,
                    observed_at=TIMESTAMP,
                    normalized={},
                    application_url="https://company-a.example.test/apply/a",
                ))

            # Audit payloads are not foreign keys. A stale reference must not
            # manufacture graph nodes when its durable target is absent.
            connection.execute(m.audit.insert().values(
                id="missing-node-event",
                entity_id="missing-node",
                action="COMPANY_SOURCE_ENROLLED",
                payload={"company_id": "ghost-company", "company_source_id": "ghost-source"},
                timestamp=TIMESTAMP,
            ))

    def _durable_snapshot(self):
        tables = (
            m.companies,
            m.company_ats_tenants,
            m.company_sources,
            m.jobs,
            m.postings,
            m.posting_snapshots,
            m.source_quality_observations,
            m.posting_value_candidates,
            m.matches,
            m.routes,
            m.applications,
            m.audit,
        )
        with self.store.engine.connect() as connection:
            snapshot = {
                table.name: [dict(row) for row in connection.execute(
                    select(table).order_by(table.c.id)
                ).mappings()]
                for table in tables
            }
        return json.dumps(snapshot, sort_keys=True, default=str)

    @staticmethod
    def _distance(graph, start, target, *, limit):
        adjacency = {}
        for edge in graph["edges"]:
            adjacency.setdefault(edge["source"], set()).add(edge["target"])
        queue = deque([(start, 0)])
        visited = {start}
        while queue:
            node, distance = queue.popleft()
            if node == target:
                return distance
            if distance == limit:
                continue
            for neighbor in adjacency.get(node, set()):
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, distance + 1))
        return None

    @staticmethod
    def _assert_acyclic(test_case, graph):
        adjacency = {}
        for edge in graph["edges"]:
            adjacency.setdefault(edge["source"], set()).add(edge["target"])

        def visit(node, active, complete):
            test_case.assertNotIn(node, active, f"cycle reached through {node}")
            if node in complete:
                return
            active.add(node)
            for neighbor in adjacency.get(node, set()):
                visit(neighbor, active, complete)
            active.remove(node)
            complete.add(node)

        complete = set()
        for node in {item["id"] for item in graph["nodes"]}:
            visit(node, set(), complete)

    def test_corroborated_edges_are_stable_deduplicated_and_reopenable(self):
        graph = read_source_relationship_graph(self.store, "fixture")
        source_node_id = f"company_job_source:{self.source_a['id']}"
        expected_edges = {
            ("company_source", "company:company-a", source_node_id),
            ("source_posting", source_node_id, "job_posting:posting-a"),
            ("job_posting", "canonical_job:job-a", "job_posting:posting-a"),
            ("job_route", "canonical_job:job-a", "application_route:route-a"),
            ("route_application", "application_route:route-a", "application:application-a"),
        }
        edge_tuples = {
            (edge["type"], edge["source"], edge["target"])
            for edge in graph["edges"]
        }

        self.assertEqual(edge_tuples, expected_edges)
        self.assertEqual(len(graph["edges"]), len({edge["id"] for edge in graph["edges"]}))
        self.assertEqual(
            {edge["id"] for edge in graph["edges"]},
            {f"{kind}:{source}>{target}" for kind, source, target in expected_edges},
        )
        source_node = next(node for node in graph["nodes"] if node["id"] == source_node_id)
        self.assertEqual(source_node["metadata"]["provider"], self.tenant_a["provider"])
        self.assertEqual(source_node["metadata"]["tenant"], self.tenant_a["tenant_identifier"])
        self.assertNotIn(f"company_job_source:{self.source_b['id']}", {
            node["id"] for node in graph["nodes"]
        })

        with self.store.engine.connect() as connection:
            persisted_source = connection.execute(select(m.company_sources).where(
                m.company_sources.c.id == self.source_a["id"]
            )).mappings().one()
        self.assertEqual(persisted_source["company_id"], self.tenant_a["company_id"])
        self.assertEqual(persisted_source["ats_tenant_id"], self.tenant_a["id"])
        self.assertEqual(persisted_source["provider"], self.tenant_a["provider"])
        self.assertEqual(persisted_source["tenant"], self.tenant_a["tenant_identifier"])

        duplicate = upsert_company_job_source(
            self.store,
            company_id="company-a",
            provider="greenhouse",
            tenant_identifier="tenant-a",
            career_url="https://company-a.example.test/careers",
            collection_strategy="FIXTURE",
            confidence=0.95,
            ats_tenant_id=self.tenant_a["id"],
            profile_id="fixture",
        )
        self.assertEqual(duplicate["id"], self.source_a["id"])
        self.assertEqual(self.store.count("company_job_sources"), 2)
        self.assertEqual(read_source_relationship_graph(self.store, "fixture"), graph)

        reopened = Store(self.database_url)
        try:
            self.assertEqual(read_source_relationship_graph(reopened, "fixture"), graph)
        finally:
            reopened.engine.dispose()

    def test_traversal_is_bounded_and_stale_missing_nodes_fail_closed(self):
        graph = read_source_relationship_graph(self.store, "fixture")
        source_node_id = f"company_job_source:{self.source_a['id']}"

        self.assertEqual(self._distance(
            graph, "company:company-a", "job_posting:posting-a", limit=2
        ), 2)
        self.assertEqual(self._distance(
            graph, "canonical_job:job-a", "application:application-a", limit=2
        ), 2)
        self._assert_acyclic(self, graph)
        self.assertIn(source_node_id, {node["id"] for node in graph["nodes"]})
        self.assertEqual(read_source_relationship_graph(self.store, "missing-node"), {
            "nodes": [],
            "edges": [],
        })

    def test_ambiguous_cross_company_cyclic_and_missing_inputs_do_not_mutate_state(self):
        before = self._durable_snapshot()

        with self.assertRaisesRegex(ValueError, "COMPANY_SOURCE_COMPANY_NOT_FOUND"):
            register_ats_tenant(
                self.store,
                "missing-company",
                provider="greenhouse",
                tenant_identifier="missing",
            )
        for provider, tenant, tenant_id in (
            ("greenhouse", "tenant-a", self.tenant_b["id"]),
            ("lever", "tenant-a", self.tenant_a["id"]),
            ("greenhouse", "ambiguous-tenant", self.tenant_a["id"]),
            ("greenhouse", "tenant-a", "missing-tenant"),
        ):
            with self.subTest(provider=provider, tenant=tenant, tenant_id=tenant_id):
                with self.assertRaisesRegex(ValueError, "COMPANY_SOURCE_ATS_TENANT_MISMATCH"):
                    upsert_company_job_source(
                        self.store,
                        company_id="company-a",
                        provider=provider,
                        tenant_identifier=tenant,
                        career_url=f"https://company-a.example.test/{provider}/{tenant}",
                        collection_strategy="FIXTURE",
                        ats_tenant_id=tenant_id,
                    )
        with self.assertRaisesRegex(ValueError, "COMPANY_SOURCE_NOT_FOUND"):
            set_company_source_enabled(self.store, "missing-source", enabled=False)
        with self.assertRaisesRegex(ValueError, "COMPANY_PARENT_RELATIONSHIP_INVALID"):
            link_company_parent(self.store, "company-c", "company-a", "SUBSIDIARY")
        with self.assertRaises(IntegrityError):
            with self.store.engine.begin() as connection:
                connection.execute(m.postings.insert().values(
                    id="missing-job-posting",
                    job_id="missing-job",
                    source="fixture",
                    source_job_id="missing-job",
                    source_url="https://fixture.example.test/missing",
                    application_url="https://fixture.example.test/missing/apply",
                    raw={},
                    fetched_at=TIMESTAMP,
                ))

        self.assertEqual(self._durable_snapshot(), before)
        graph = read_source_relationship_graph(self.store, "fixture")
        self.assertNotIn("canonical_job:missing-job", {node["id"] for node in graph["nodes"]})
        self.assertFalse(any(self.source_b["id"] in edge["id"] for edge in graph["edges"]))


if __name__ == "__main__":
    unittest.main()
