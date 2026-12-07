"""Profile-owned route preferences remain explicit, durable, and company-scoped."""
import copy
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy import update

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.dedupe.routes import plan_application_routes
from services.discovery.sources.collect import configure_source
from services.company_discovery.sources import upsert_company_job_source
from tests.integration.test_spine import PROFILE


class ApplicationRouteTrustTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(f"sqlite:///{(self.root / 'routes.db').as_posix()}")
        self.store.migrate()
        self.store.bind_workspace_mode("PERSONAL")
        self.profile = copy.deepcopy(PROFILE)
        self.store.save_profile(self.profile)
        with self.store.engine.begin() as connection:
            upsert(connection, m.companies, {
                "id": "company-a", "name": "Example Employer", "domain": "example.test",
            })
            upsert(connection, m.jobs, {
                "id": "job-a", "company_id": "company-a", "requisition": "req-a",
                "title": "Systems Engineer", "description": "Support systems.",
                "skills": [], "location": "Remote", "remote_type": "REMOTE", "attributes": {},
            })
            upsert(connection, m.companies, {
                "id": "company-b", "name": "Other Employer", "domain": "other.test",
            })
            upsert(connection, m.jobs, {
                "id": "job-b", "company_id": "company-b", "requisition": "req-other",
                "title": "Other Engineer", "description": "Support systems.",
                "skills": [], "location": "Remote", "remote_type": "REMOTE", "attributes": {},
            })
            for route_id, provider, tenant, req in (
                ("board-a", "integrated-board-a", "alpha", "req-a"),
                ("board-b", "integrated-board-b", "beta", "req-b"),
                ("other-company", "integrated-board-c", "other", "req-other"),
            ):
                upsert(connection, m.routes, {
                    "id": route_id,
                    "job_id": "job-b" if route_id == "other-company" else "job-a",
                    "company_id": "company-b" if route_id == "other-company" else "company-a",
                    "provider": provider, "tenant": tenant, "requisition": req,
                    "url": f"https://board.example/jobs/{route_id}",
                })
        self.board_source_id, self.company_board_source_id = self._register_board_route(
            provider="remotive", tenant="public", route_id="remotive-route",
            endpoint="https://remotive.com/api/remote-jobs",
            route_url="https://remotive.com/remote-jobs/example/1", requisition="req-a",
        )
        with self.store.engine.begin() as connection:
            connection.execute(update(m.jobs).where(m.jobs.c.id == "job-a").values(attributes={
                "source_id": self.board_source_id, "provider": "remotive", "tenant": "public",
            }))

    def _register_board_route(self, *, provider, tenant, route_id, endpoint, route_url, requisition):
        source_id = configure_source(self.store, tenant, provider=provider)
        company_source = upsert_company_job_source(
            self.store, company_id="company-a", provider=provider, tenant_identifier=tenant,
            public_api_url=endpoint, collection_strategy="PUBLIC_JSON",
        )
        with self.store.engine.begin() as connection:
            connection.execute(update(m.company_sources).where(
                m.company_sources.c.id == company_source["id"],
            ).values(collector_source_id=source_id))
            upsert(connection, m.routes, {
                "id": route_id, "job_id": "job-a", "company_id": "company-a",
                "provider": provider, "tenant": tenant, "requisition": requisition,
                "url": route_url,
            })
            upsert(connection, m.postings, {
                "id": f"posting-{route_id}", "job_id": "job-a", "source": endpoint,
                "source_job_id": requisition, "source_url": endpoint,
                "application_url": route_url, "raw": {}, "fetched_at": "2026-10-09T00:00:00Z",
            })
        return source_id, company_source["id"]

    def tearDown(self):
        self.store.engine.dispose()
        self.temp.cleanup()

    def client(self):
        return TestClient(create_app(
            self.store, "http://127.0.0.1:8090", self.root,
            "redis://127.0.0.1:1/0", operation_mode="PERSONAL",
        ))

    def test_trusted_board_authority_ranks_above_user_preference_but_explicit_route_choice_is_preserved(self):
        with self.client() as client:
            saved = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "board-a", "preferred": True, "request_id": "prefer-board-a"},
            )
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["preferred_route"]["provider"], "integrated-board-a")
            replay = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "board-a", "preferred": True, "request_id": "prefer-board-a"},
            )
            self.assertEqual(replay.status_code, 200, replay.text)
            self.assertEqual(replay.json(), saved.json())
            readback = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(readback.status_code, 200, readback.text)

        routes = [route for option in readback.json()["all_options"] for route in option["aliases"]]
        plan = plan_application_routes(routes, "DEFAULT")
        self.assertEqual(plan["selected"][0]["preferred_route"]["id"], "remotive-route")
        chosen = plan_application_routes(routes, "THIS_ROUTE", route_id="board-a")
        self.assertEqual(chosen["selected"][0]["preferred_route"]["id"], "board-a")

    def test_route_preference_is_not_visible_to_another_profile(self):
        other = copy.deepcopy(PROFILE)
        other["id"] = "other-profile"
        self.store.save_profile(other)
        with self.client() as client:
            saved = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "board-a", "preferred": True, "request_id": "profile-one"},
            )
            self.assertEqual(saved.status_code, 200, saved.text)
            readback = client.get(f"/jobs/job-a/routes?profile_id={other['id']}")
            self.assertEqual(readback.status_code, 200, readback.text)
        self.assertTrue(next(r for o in readback.json()["all_options"] for r in o["aliases"]
                             if r["id"] == "board-a")["preferred_by_profile"] is False)

    def test_user_can_clear_a_preferred_route_without_changing_other_route_preferences(self):
        with self.client() as client:
            for route_id, request_id, preferred in (
                ("board-a", "set-a", True), ("board-b", "set-b", True),
                ("board-a", "clear-a", False),
            ):
                response = client.put(
                    f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                    json={"route_id": route_id, "preferred": preferred, "request_id": request_id},
                )
                self.assertEqual(response.status_code, 200, response.text)
            readback = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(readback.status_code, 200, readback.text)
        preferred = {r["id"] for option in readback.json()["all_options"] for r in option["aliases"]
                     if r["preferred_by_profile"]}
        self.assertEqual(preferred, {"board-b"})

    def test_reusing_request_id_for_another_route_conflicts_without_changing_preference(self):
        with self.client() as client:
            first = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "board-a", "preferred": True, "request_id": "stable-request"},
            )
            self.assertEqual(first.status_code, 200, first.text)
            conflict = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "board-b", "preferred": True, "request_id": "stable-request"},
            )
            self.assertEqual(conflict.status_code, 409)
            readback = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(readback.status_code, 200, readback.text)
        with self.store.engine.connect() as connection:
            event_count = connection.execute(select(func.count()).select_from(m.audit).where(
                m.audit.c.entity_id == self.profile["id"],
                m.audit.c.action == "APPLICATION_ROUTE_PREFERENCE",
            )).scalar_one()
        self.assertEqual(event_count, 1)
        route = next(r for o in readback.json()["all_options"] for r in o["aliases"]
                     if r["id"] == "board-a")
        self.assertTrue(route["preferred_by_profile"])

    def test_route_from_another_company_cannot_be_saved_under_this_company(self):
        with self.client() as client:
            response = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "other-company", "preferred": True, "request_id": "wrong-company"},
            )
        self.assertEqual(response.status_code, 404)

    def test_preferred_aggregator_does_not_out_rank_verified_ats_evidence(self):
        with self.store.engine.begin() as connection:
            upsert(connection, m.routes, {
                "id": "verified-ats", "job_id": "job-a", "company_id": "company-a",
                "provider": "greenhouse", "tenant": "example", "requisition": "req-a",
                "url": "https://boards.greenhouse.io/example/jobs/1",
            })
            upsert(connection, m.company_ats_tenants, {
                "id": "tenant-evidence", "company_id": "company-a", "provider": "greenhouse",
                "tenant_identifier": "example", "organization_identifier": "", "board_identifier": "",
                "confidence": 0.95, "evidence": ["PUBLIC_API_BOARD"],
                "first_seen_at": "2026-10-09T00:00:00Z", "last_seen_at": "2026-10-09T00:00:00Z",
            })
        with self.client() as client:
            saved = client.put(
                f"/profiles/{self.profile['id']}/companies/company-a/preferred-application-route",
                json={"route_id": "board-a", "preferred": True, "request_id": "trust-aggregator"},
            )
            self.assertEqual(saved.status_code, 200, saved.text)
            readback = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(readback.status_code, 200, readback.text)
        routes = [route for option in readback.json()["all_options"] for route in option["aliases"]]
        plan = plan_application_routes(routes, "DEFAULT")
        self.assertEqual(plan["selected"][0]["preferred_route"]["id"], "verified-ats")

    def test_untrusted_provider_cannot_inherit_trusted_board_authority_from_a_shared_job(self):
        # A trusted route already exists for job-a. A second provider has the
        # same redirect capability and exact persisted posting/source linkage,
        # but is outside the reviewed integrated-board provider allowlist.
        with self.store.engine.begin() as connection:
            source = dict(connection.execute(select(m.job_sources).where(
                m.job_sources.c.id == self.board_source_id)).mappings().one())
            source.update(id="untrusted-source", provider="untrusted-board", tenant="feed")
            upsert(connection, m.job_sources, source)
            company_source = dict(connection.execute(select(m.company_sources).where(
                m.company_sources.c.id == self.company_board_source_id)).mappings().one())
            company_source.update(
                id="untrusted-company-source", provider="untrusted-board", tenant="feed",
                endpoint="https://untrusted.example/jobs",
                collector_source_id="untrusted-source",
            )
            upsert(connection, m.company_sources, company_source)
            upsert(connection, m.routes, {
                "id": "untrusted-route", "job_id": "job-a", "company_id": "company-a",
                "provider": "untrusted-board", "tenant": "feed", "requisition": "req-a",
                "url": "https://untrusted.example/jobs/1",
            })
            upsert(connection, m.postings, {
                "id": "untrusted-posting", "job_id": "job-a",
                "source": "https://untrusted.example/jobs", "source_job_id": "req-a",
                "source_url": "https://untrusted.example/jobs",
                "application_url": "https://untrusted.example/jobs/1", "raw": {},
                "fetched_at": "2026-10-09T00:00:00Z",
            })
        with self.client() as client:
            detail = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(detail.status_code, 200, detail.text)
            routes = {route["id"]: route for option in detail.json()["all_options"]
                      for route in option["aliases"]}
            self.assertEqual(routes["untrusted-route"]["authority"], "AGGREGATOR")
            self.assertEqual(routes["remotive-route"]["authority"], "TRUSTED_INTEGRATED_BOARD")
            listed = client.get("/jobs", params={"profile_id": self.profile["id"]})
            self.assertEqual(listed.status_code, 200, listed.text)
            card = next(job for job in listed.json()["jobs"] if job["id"] == "job-a")
            cards = {route["id"]: route for route in card["routes"]}
            self.assertEqual(cards["untrusted-route"]["authority"], "AGGREGATOR")
            self.assertEqual(cards["remotive-route"]["authority"], "TRUSTED_INTEGRATED_BOARD")

    def test_exact_supported_board_evidence_ranks_between_verified_ats_and_aggregator(self):
        with self.client() as client:
            response = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(response.status_code, 200, response.text)
        routes = response.json()["all_options"]
        route = next(route for option in routes for route in option["aliases"]
                     if route["id"] == "remotive-route")
        self.assertEqual(route["authority"], "TRUSTED_INTEGRATED_BOARD")
        with self.store.engine.begin() as connection:
            upsert(connection, m.routes, {
                "id": "generic-aggregator", "job_id": "job-a", "company_id": "company-a",
                "provider": "aggregator", "tenant": "feed", "requisition": "other-req",
                "url": "https://aggregator.example/jobs/1",
            })
        with self.client() as client:
            response = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(response.status_code, 200, response.text)
        board_and_aggregator = [route for option in response.json()["all_options"]
                                for route in option["aliases"]
                                if route["id"] in {"remotive-route", "generic-aggregator"}]
        board_plan = plan_application_routes(board_and_aggregator, "DEFAULT")
        self.assertEqual(board_plan["selected"][0]["preferred_route"]["id"], "remotive-route")

        with self.store.engine.begin() as connection:
            upsert(connection, m.routes, {
                "id": "verified-ats", "job_id": "job-a", "company_id": "company-a",
                "provider": "greenhouse", "tenant": "example", "requisition": "ats-req",
                "url": "https://boards.greenhouse.io/example/jobs/1",
            })
            upsert(connection, m.company_ats_tenants, {
                "id": "tenant-evidence", "company_id": "company-a", "provider": "greenhouse",
                "tenant_identifier": "example", "organization_identifier": "", "board_identifier": "",
                "confidence": 0.95, "evidence": ["PUBLIC_API_BOARD"],
                "first_seen_at": "2026-10-09T00:00:00Z", "last_seen_at": "2026-10-09T00:00:00Z",
            })
        with self.client() as client:
            response = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(response.status_code, 200, response.text)
        routes = [route for option in response.json()["all_options"] for route in option["aliases"]]
        plan = plan_application_routes(routes, "DEFAULT")
        self.assertEqual(plan["selected"][0]["preferred_route"]["id"], "verified-ats")

    def test_each_source_route_uses_its_own_captured_posting_evidence(self):
        remoteok_source_id, _ = self._register_board_route(
            provider="remoteok", tenant="public", route_id="remoteok-route",
            endpoint="https://remoteok.com/api", route_url="https://remoteok.com/remote-jobs/example/2",
            requisition="req-b",
        )
        with self.store.engine.begin() as connection:
            # The canonical summary reflects only one recent source. Route authority
            # must come from each route's own captured posting and configured source.
            connection.execute(update(m.jobs).where(m.jobs.c.id == "job-a").values(attributes={
                "source_id": self.board_source_id, "provider": "remotive", "tenant": "public",
            }))
        with self.client() as client:
            response = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(response.status_code, 200, response.text)
        routes = [route for option in response.json()["all_options"] for route in option["aliases"]]
        self.assertEqual(next(route for route in routes if route["id"] == "remotive-route")["authority"],
                         "TRUSTED_INTEGRATED_BOARD")
        self.assertEqual(next(route for route in routes if route["id"] == "remoteok-route")["authority"],
                         "TRUSTED_INTEGRATED_BOARD")
        self.assertNotEqual(remoteok_source_id, self.board_source_id)

    def test_board_authority_fails_closed_when_source_identity_or_capability_does_not_match(self):
        with self.client() as client:
            response = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
            self.assertEqual(response.status_code, 200, response.text)
        original = next(route for option in response.json()["all_options"] for route in option["aliases"]
                        if route["id"] == "remotive-route")
        self.assertEqual(original["authority"], "TRUSTED_INTEGRATED_BOARD")
        for mutate in (
            lambda c: c.execute(update(m.company_sources).where(
                m.company_sources.c.id == self.company_board_source_id,
            ).values(collector_source_id=None)),
            lambda c: c.execute(update(m.company_sources).where(
                m.company_sources.c.id == self.company_board_source_id,
            ).values(provider="remoteok")),
            lambda c: c.execute(update(m.company_sources).where(
                m.company_sources.c.id == self.company_board_source_id,
            ).values(tenant="different")),
            lambda c: c.execute(update(m.job_sources).where(
                m.job_sources.c.id == self.board_source_id,
            ).values(capabilities={"strategy": "PUBLIC_JSON", "capabilities": ["DISCOVERY"]})),
            lambda c: c.execute(update(m.postings).where(
                m.postings.c.id == "posting-remotive-route",
            ).values(application_url="https://elsewhere.example/job/1")),
        ):
            with self.store.engine.begin() as connection:
                mutate(connection)
            with self.client() as client:
                response = client.get(f"/jobs/job-a/routes?profile_id={self.profile['id']}")
                self.assertEqual(response.status_code, 200, response.text)
            routes = [route for option in response.json()["all_options"] for route in option["aliases"]]
            self.assertEqual(next(r for r in routes if r["id"] == "remotive-route")["authority"], "AGGREGATOR")
