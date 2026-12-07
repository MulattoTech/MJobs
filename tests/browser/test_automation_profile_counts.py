"""Connected Automation counts retain their selected-profile attribution."""
import copy
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit

from fixtures.browser_ports import bound_browser_socket
from playwright.sync_api import expect, sync_playwright
import uvicorn

from apps.api.main import create_app
from packages.persistence import models as m
from packages.persistence.store import Store, now
from tests.integration.test_spine import PROFILE

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless((ROOT / "apps/web/dist/index.html").is_file(), "Build apps/web before browser acceptance")
class AutomationProfileCountsBrowserTests(unittest.TestCase):
    def test_delayed_failed_and_stale_profile_refreshes_do_not_relabel_counts(self):
        with tempfile.TemporaryDirectory(prefix="mjobs-automation-counts-") as directory:
            root = Path(directory)
            store = Store(f"sqlite:///{(root / 'counts.db').as_posix()}")
            store.migrate()
            store.bind_workspace_mode("FIXTURE")
            profiles = {}
            for profile_id, count in (("fixture", 1), ("other", 2)):
                store.save_profile({**copy.deepcopy(PROFILE), "id": profile_id,
                                    "email": f"{profile_id}@example.invalid"})
                profiles[profile_id] = (store.profile(profile_id)["version"], count)
            with store.engine.begin() as connection:
                connection.execute(m.companies.insert().values(
                    id="counts-company", name="Synthetic counts company", domain="example.invalid"))
                for profile_id, (version, count) in profiles.items():
                    for index in range(count):
                        identifier = f"{profile_id}-{index}"
                        connection.execute(m.jobs.insert().values(
                            id=identifier, company_id="counts-company", requisition=identifier,
                            title="Synthetic role", description="Synthetic fixture", skills=[],
                            location="Remote", remote_type="REMOTE", attributes={}))
                        connection.execute(m.routes.insert().values(
                            id=identifier, job_id=identifier, company_id="counts-company",
                            provider="greenhouse", tenant="synthetic", requisition=identifier,
                            url=f"https://example.invalid/apply/{identifier}"))
                        connection.execute(m.applications.insert().values(
                            id=identifier, job_id=identifier, route_id=identifier,
                            profile_id=profile_id, profile_version=version, state="PREPARED",
                            target="MOCK", fact_ids=[], trace=[], document_version=1, created_at=now()))
                    for index in range(count + 1):
                        connection.execute(m.operations.insert().values(
                            id=f"queue-{profile_id}-{index}", kind="DISCOVER", entity_id=profile_id,
                            params={}, state="QUEUED", error=None, updated_at=now()))

            app = create_app(store, "http://127.0.0.1:1", ROOT,
                             "redis://127.0.0.1:1/0", operation_mode="FIXTURE")
            sock = bound_browser_socket()
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Isolated Automation API did not start")
                    time.sleep(0.02)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    context = browser.new_context()
                    external = []

                    def local_only(route):
                        if urlsplit(route.request.url).netloc != urlsplit(origin).netloc:
                            external.append(route.request.url)
                            route.abort()
                        else:
                            route.continue_()

                    context.route("**/*", local_only)
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.goto(origin, wait_until="domcontentloaded")
                    page.get_by_label("Active profile", exact=True).select_option("fixture")
                    page.get_by_role("button", name="Automation", exact=True).click()
                    overview = page.get_by_role("region", name="Automation overview")
                    queue = overview.get_by_text("Durable queue depth", exact=True).locator("..").locator("dd")
                    pending = overview.get_by_text("Pending applications", exact=True).locator("..").locator("dd")
                    expect(queue).to_have_text("2 (2 queued, 0 running)")
                    expect(pending).to_have_text("1")

                    held = []

                    def hold_response(route):
                        held.append((route, route.fetch()))

                    other_url = f"{origin}/applications?profile_id=other"
                    context.route(other_url, hold_response)
                    with page.expect_request(lambda request: request.url == other_url):
                        page.get_by_label("Active profile", exact=True).select_option("other")
                    deadline = time.monotonic() + 5
                    while not held and time.monotonic() < deadline:
                        page.wait_for_timeout(10)
                    self.assertEqual(len(held), 1)
                    expect(queue).to_have_text("Unavailable")
                    expect(pending).to_have_text("Unavailable")

                    with page.expect_response(lambda response: response.url == other_url
                                               and response.status == 503):
                        held[0][0].fulfill(status=503, content_type="application/json",
                                           body='{"detail":"Synthetic refresh failure"}')
                    page.evaluate("() => new Promise(resolve => requestAnimationFrame("
                                  "() => requestAnimationFrame(resolve)))")
                    expect(queue).to_have_text("Unavailable")
                    expect(pending).to_have_text("Unavailable")
                    context.unroute(other_url, hold_response)
                    with page.expect_response(lambda response: response.url == other_url):
                        page.get_by_role("button", name="Refresh automation status", exact=True).click()
                    expect(queue).to_have_text("3 (3 queued, 0 running)")
                    expect(pending).to_have_text("2")

                    held.clear()
                    fixture_url = f"{origin}/applications?profile_id=fixture"
                    context.route(fixture_url, hold_response)
                    with page.expect_request(lambda request: request.url == fixture_url):
                        page.get_by_label("Active profile", exact=True).select_option("fixture")
                    deadline = time.monotonic() + 5
                    while not held and time.monotonic() < deadline:
                        page.wait_for_timeout(10)
                    self.assertEqual(len(held), 1)
                    expect(queue).to_have_text("Unavailable")
                    expect(pending).to_have_text("Unavailable")
                    with page.expect_response(lambda response: response.url == other_url):
                        page.get_by_label("Active profile", exact=True).select_option("other")
                    expect(queue).to_have_text("3 (3 queued, 0 running)")
                    expect(pending).to_have_text("2")
                    # Return to the original profile with a newer durable snapshot.
                    # Its first, still-pending response must not replace the newer read.
                    context.unroute(fixture_url, hold_response)
                    with store.engine.begin() as connection:
                        connection.execute(m.operations.update().where(
                            m.operations.c.entity_id == "fixture").values(state="CANCELLED"))
                    with page.expect_response(lambda response: response.url == fixture_url):
                        page.get_by_label("Active profile", exact=True).select_option("fixture")
                    expect(queue).to_have_text("0 (0 queued, 0 running)")
                    expect(pending).to_have_text("1")
                    with page.expect_response(lambda response: response.url == fixture_url):
                        held[0][0].fulfill(response=held[0][1])
                    page.evaluate("() => new Promise(resolve => requestAnimationFrame("
                                  "() => requestAnimationFrame(resolve)))")
                    expect(page.get_by_label("Active profile", exact=True)).to_have_value("fixture")
                    expect(queue).to_have_text("0 (0 queued, 0 running)")
                    expect(pending).to_have_text("1")
                    self.assertEqual(external, [])
                    context.close()
                    browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=5)
                sock.close()
                store.engine.dispose()
                self.assertFalse(thread.is_alive(), "Owned Automation API must stop")
