"""One PERSONAL first-run journey through review of a worker-calculated match.

Redis heartbeat and RQ transport use the scheduled-pipeline fixture boundary.
Only the Lever inventory response is synthetic in the discovery worker.
"""
import re
import socket
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select

from apps.api.main import create_app
from fixtures.browser_ports import bound_browser_socket
from packages.persistence import models as m
from packages.persistence.store import Store
from services.discovery.scheduler import scheduler_tick
from tests.integration.test_scheduled_continuous_pipeline_156 import consume
from tests.unit.test_lever_source import posting


@contextmanager
def _mounted(browser, url, root, blocked, *, post_path, fresh=False):
    store = Store(url)
    try:
        if fresh:
            store.migrate()
        with bound_browser_socket() as sock:
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            app = create_app(store, "", root, "redis://127.0.0.1:1/0", operation_mode="PERSONAL")
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", timeout_graceful_shutdown=3))
            thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    assert thread.is_alive() and time.monotonic() < deadline
                    time.sleep(0.02)
                with browser.new_context(service_workers="block") as context:
                    def local_only(route):
                        request = route.request
                        path = urlsplit(request.url).path
                        if request.url.startswith(origin + "/") and (
                            request.method == "GET" or
                            (fresh and request.method == "PUT" and path in {
                                "/profiles", "/sources", "/search-profiles",
                            })
                        ):
                            return route.continue_()
                        blocked.append((request.method, path))
                        route.abort()

                    context.route("**/*", local_only)
                    # One automatic refresh on profile save, then only the exact
                    # local visit receipt when opening the discovered job after restart.
                    context.route(origin + post_path, lambda route: (
                        route.continue_() if route.request.method == "POST" else route.fallback()
                    ), times=1)
                    page = context.new_page()
                    page.set_default_timeout(10000)

                    def read(path, **params):
                        response = page.request.get(origin + path, params=params, max_redirects=0)
                        assert response.status == 200, response.status
                        return response.json()

                    assert read("/settings")["external_submission_enabled"] is False
                    page.goto(origin, wait_until="domcontentloaded")
                    yield page, read, store
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                assert not thread.is_alive()
    finally:
        store.engine.dispose()


@pytest.mark.skipif(not (Path(__file__).resolve().parents[2] / "apps/web/dist/index.html").is_file(),
                    reason="Build apps/web before browser acceptance")
def test_onboard_and_reopen_scheduled_job(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'personal.db').as_posix()}"
    monkeypatch.setenv("MJOBS_DATABASE_URL", url)
    monkeypatch.setenv("MJOBS_OPERATION_MODE", "PERSONAL")
    monkeypatch.setenv("MJOBS_OUTPUT_DIR", str(tmp_path))
    monkeypatch.setenv("MJOBS_REDIS_URL", "redis://127.0.0.1:1/0")
    blocked = []
    connect = socket.socket.connect

    def loopback(sock, address):
        if address[0] != "127.0.0.1":
            blocked.append("nonlocal connection")
            raise AssertionError("Nonlocal connection")
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", loopback)
    listing = posting(site="fictional-labs")
    inventory = "https://api.lever.co/v0/postings/fictional-labs?mode=json&skip=0&limit=100"
    requests = []

    def offline(_transport, request):
        requests.append((request.method, str(request.url)))
        assert requests == [("GET", inventory)]
        return httpx.Response(200, json=[listing])

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", offline)
    with sync_playwright() as playwright, playwright.chromium.launch(headless=True) as browser:
        with _mounted(browser, url, tmp_path, blocked, fresh=True, post_path="/matches") as (page, read, workspace):
            assert read("/profiles")["profiles"] == []
            assert read("/sources")["sources"] == []

            def save(button, path):
                with page.expect_response(lambda r: r.request.method == "PUT"
                                          and urlsplit(r.url).path == path) as saved:
                    page.get_by_role("button", name=button, exact=True).click()
                assert saved.value.status == 200, saved.value.status
                return saved.value.json()["id"]

            wizard = page.get_by_role("region", name="First-run setup")
            wizard.get_by_role("button", name="Open profile", exact=True).click()
            page.get_by_label("Full name", exact=True).fill("Avery Example")
            page.get_by_label("Email", exact=True).fill("avery@example.test")
            page.get_by_role("button", name="Add fact", exact=True).click()
            fact = page.locator("fieldset.fact").last
            fact.get_by_role("combobox").select_option("skill")
            fact.get_by_label("Fact text", exact=True).fill("Python")
            fact.get_by_label("Evidence / source", exact=True).fill("Fictional project history")
            fact.get_by_label("I verified this fact", exact=True).check()
            fact.get_by_label("I approve its use in documents", exact=True).check()
            with page.expect_response("**/matches") as refresh:
                profile = save("Save profile", "/profiles")
            assert refresh.value.status == 202
            refresh_id = refresh.value.json()["operation_id"]
            consume(workspace, refresh_id)
            expect(page.get_by_role("status").filter(has_text="Profile saved")).to_be_visible()
            expect(page.get_by_label("Active profile", exact=True)).to_have_value(profile)
            version = read(f"/profiles/{profile}")["version"]
            initial = read(f"/operations/{refresh_id}")
            assert initial["entity_id"] == profile and initial["state"] == "COMPLETED"
            assert initial["params"]["rescore_only"] is True
            assert initial["params"]["profile_version"] == version
            page.get_by_role("button", name="Sources", exact=True).click()
            page.get_by_label("Source provider", exact=True).select_option("lever")
            page.get_by_label("Lever site", exact=True).fill("fictional-labs")
            source = save("Add board", "/sources")
            form = page.locator("form").filter(has=page.get_by_label("Search name", exact=True))
            form.locator("label").filter(has_text="Source").locator("select").select_option(source)
            page.get_by_label("Search name", exact=True).fill("Python roles")
            page.get_by_label("Include titles", exact=True).fill("Python Engineer")
            page.get_by_label("Allow scheduled discovery for this campaign", exact=True).check()
            search = save("Save search", "/search-profiles")
            schedule = page.get_by_role("region", name="Schedule “Python roles”")
            enabled = schedule.get_by_label("Enable scheduled discovery", exact=True)
            expect(enabled).not_to_be_checked()
            enabled.check()
            schedule.get_by_label("Interval (seconds)", exact=True).fill("900")
            assert save("Save schedule", "/search-profiles") == search
            expect(page.get_by_role("button", name="Save schedule", exact=True)).to_have_count(0)
            assert read(f"/profiles/{profile}/search-history")["items"] == []

        assert requests == [] and blocked == []
        store = Store(url)
        try:
            with store.engine.connect() as connection:
                assert connection.execute(select(m.matches.c.id)).first() is None
            tick = scheduler_tick(store, Mock())
            assert tick["scheduled"] == []
            [run] = tick["saved_searches"]["scheduled"]
            assert (run["source_id"], run["search_profile_id"]) == (source, search)
            operation = run["operation_id"]
            consume(store, operation)
            # Observe the worker's committed result before any Jobs UI read.
            with store.engine.connect() as connection:
                match = dict(connection.execute(select(m.matches)).mappings().one())
            assert (match["profile_id"], match["profile_version"]) == (profile, version)
            assert match["score"] == 100
            [skill] = match["components"]["requirements"]
            assert (skill["skill"], skill["evidence_reason"]) == ("Python", "APPROVED_POSITIVE_EVIDENCE")
            assert skill["covered_weight"] == skill["weight"] > 0
        finally:
            store.engine.dispose()

        job_id = match["job_id"]
        visit = f"/profiles/{profile}/jobs/{job_id}/view"
        with _mounted(browser, url, tmp_path, blocked, post_path=visit) as (page, read, _):
            reopened = read(f"/profiles/{profile}")
            assert reopened["email"] == "avery@example.test"
            assert reopened["version"] == version
            [approved] = reopened["facts"]
            assert (approved["kind"], approved["text"]) == ("skill", "Python")
            assert approved["verified"] is True and approved["user_approved"] is True
            saved = read(f"/search-profiles/{search}")
            assert saved["profile_id"] == profile and saved["source_ids"] == [source]
            assert saved["criteria"]["scheduler"] == {"enabled": True, "interval_seconds": 900}
            policy = saved["criteria"]["campaign_configuration"]["automation_policy"]
            assert policy["allow_scheduled_discovery"] is True
            assert policy["external_submission_enabled"] is False
            [history] = read(f"/profiles/{profile}/search-history")["items"]
            assert history["id"] == f"{operation}:1"
            assert history["search_profile_id"] == search
            assert (history["status"], history["new_jobs"]) == ("COMPLETED", 1)
            page.get_by_label("Active profile", exact=True).select_option(profile)
            page.get_by_role("button", name=re.compile(r"^Jobs")).click()

            def scoped_jobs(response):
                target = urlsplit(response.url)
                query = parse_qs(target.query)
                return (target.path == "/jobs" and query.get("profile_id") == [profile]
                        and query.get("search_profile_id") == [search])

            with page.expect_response(scoped_jobs) as filtered:
                page.get_by_label("Saved search profile", exact=True).select_option(search)
            assert filtered.value.status == 200
            [job] = filtered.value.json()["jobs"]
            assert job["attributes"]["native_posting_id"] == listing["id"]
            assert job["id"] == job_id and job["match_score"] == match["score"]
            card = page.locator(".job-card").filter(has_text=listing["text"])
            expect(card).to_be_visible()
            with page.expect_response(f"**/jobs/{job_id}?profile_id={profile}") as detail, \
                    page.expect_response(f"**{visit}") as viewed:
                card.click()
            assert viewed.value.status == 201
            assert detail.value.status == 200
            assert detail.value.json()["match"] == match
            explanation = page.get_by_role("region", name="Match explanation", exact=True)
            expect(explanation.locator(".big-score")).to_have_text("100/100 — Exceptional Match")
            skills = explanation.get_by_role("list", name="Skill match explanation")
            expect(skills.get_by_role("listitem")).to_contain_text("Python")
            expect(skills.get_by_role("listitem")).to_contain_text("supported by an approved fact")
    assert requests == [("GET", inventory)]
    assert blocked == []
