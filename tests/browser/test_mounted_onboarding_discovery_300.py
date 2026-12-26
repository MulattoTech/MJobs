"""One PERSONAL first-run journey, including the mounted campaign opt-in.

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

from apps.api.main import create_app
from fixtures.browser_ports import bound_browser_socket
from packages.persistence.store import Store
from services.discovery.scheduler import scheduler_tick
from tests.integration.test_scheduled_continuous_pipeline_156 import consume
from tests.unit.test_lever_source import posting


@contextmanager
def _mounted(browser, url, root, blocked, *, fresh=False):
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
                    page = context.new_page()
                    page.set_default_timeout(10000)

                    def read(path, **params):
                        response = page.request.get(origin + path, params=params, max_redirects=0)
                        assert response.status == 200, response.status
                        return response.json()

                    assert read("/settings")["external_submission_enabled"] is False
                    page.goto(origin, wait_until="domcontentloaded")
                    yield page, read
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
        with _mounted(browser, url, tmp_path, blocked, fresh=True) as (page, read):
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
            profile = save("Save profile", "/profiles")
            expect(page.get_by_label("Active profile", exact=True)).to_have_value(profile)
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
            tick = scheduler_tick(store, Mock())
            assert tick["scheduled"] == []
            [run] = tick["saved_searches"]["scheduled"]
            assert (run["source_id"], run["search_profile_id"]) == (source, search)
            operation = run["operation_id"]
            consume(store, operation)
        finally:
            store.engine.dispose()

        with _mounted(browser, url, tmp_path, blocked) as (page, read):
            assert read(f"/profiles/{profile}")["email"] == "avery@example.test"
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
            expect(page.locator(".job-card").filter(has_text=listing["text"])).to_be_visible()
    assert requests == [("GET", inventory)]
    assert blocked == []
