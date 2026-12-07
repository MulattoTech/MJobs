"""Connected saved-search deletion uses only an owned loopback fixture."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright
from sqlalchemy import select
import uvicorn

from apps.api.main import create_app
from fixtures.browser_ports import bound_browser_socket
from packages.persistence import models as m
from packages.persistence.store import Store, upsert
from services.discovery.search_profiles import save_search_profile
from services.discovery.sources.collect import configure_source
from tests.integration.test_spine import PROFILE

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless((ROOT / "apps/web/dist/index.html").is_file(),
                     "Build apps/web before browser acceptance")
class SavedSearchDeletionBrowserTests(unittest.TestCase):
    def test_delete_clears_selection_preserves_draft_and_cancels_only_owned_work(self):
        with tempfile.TemporaryDirectory(prefix="mjobs-search-delete-browser-") as directory:
            root = Path(directory)
            store = Store(f"sqlite:///{(root / 'browser.db').as_posix()}")
            store.migrate()
            store.bind_workspace_mode("FIXTURE")
            store.save_profile(dict(PROFILE))
            store.save_profile({**PROFILE, "id": "other", "name": "Other Fixture",
                                "email": "other@example.test"})
            source_id = configure_source(store, "delete-fixture-source")
            for search_id, profile_id, name in (
                ("delete-target", "fixture", "AAA deletion target"),
                ("delete-sibling", "fixture", "ZZZ sibling search"),
                ("foreign-search", "other", "Other profile search"),
            ):
                save_search_profile(store, {
                    "id": search_id, "profile_id": profile_id, "name": name,
                    "enabled": False, "include_titles": ["System Administrator"],
                    "source_ids": [source_id],
                })
            with store.engine.begin() as connection:
                for operation_id, search_id in (
                    ("delete-operation", "delete-target"),
                    ("sibling-operation", "delete-sibling"),
                ):
                    upsert(connection, m.operations, {
                        "id": operation_id, "kind": "DISCOVER", "entity_id": "fixture",
                        "params": {"source_id": source_id, "profile_ids": ["fixture"],
                                   "search_profile_id": search_id},
                        "state": "QUEUED", "updated_at": datetime.now(timezone.utc).isoformat(),
                    })
                store._audit(connection, "delete-target", "SEARCH_PROFILE_SCHEDULE_ENQUEUED",
                             {"profile_id": "fixture", "source_id": source_id})

            sock = bound_browser_socket()
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(
                create_app(store, "http://127.0.0.1:1", root,
                           "redis://127.0.0.1:1/0", operation_mode="FIXTURE"),
                log_level="error", timeout_graceful_shutdown=3))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            try:
                thread.start()
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Owned saved-search deletion fixture did not start")
                    time.sleep(0.02)

                external = []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    context = browser.new_context()

                    def local_only(route):
                        if urlsplit(route.request.url).netloc != urlsplit(origin).netloc:
                            external.append(route.request.url)
                            route.abort()
                        else:
                            route.continue_()

                    context.route("**/*", local_only)
                    page = context.new_page()
                    page.goto(origin, wait_until="domcontentloaded")
                    page.evaluate("""() => {
                        localStorage.setItem('mjobs-profile', 'fixture');
                        localStorage.setItem('mjobs-search-profile:fixture', 'delete-target');
                    }""")
                    page.reload(wait_until="domcontentloaded")
                    expect(page.get_by_label("Saved search profile", exact=True)).to_have_value("delete-target")
                    page.get_by_role("button", name="Sources", exact=True).click()
                    deletion = page.get_by_role("button", name="Delete saved search AAA deletion target", exact=True)
                    expect(deletion).to_be_enabled()
                    expect(page.get_by_role("button", name="Delete saved search Other profile search",
                                            exact=True)).to_have_count(0)
                    page.get_by_role("button", name="Edit search", exact=True).first.click()
                    expect(page.get_by_role("button", name="Update search", exact=True)).to_be_visible()
                    with page.expect_response(lambda response:
                            urlsplit(response.url).path == "/search-profiles/delete-target"
                            and response.request.method == "DELETE") as deleted:
                        deletion.click()
                    self.assertEqual(deleted.value.status, 200)
                    self.assertEqual(deleted.value.json(), {"deleted": True, "cancellation_pending": False})
                    expect(deletion).to_have_count(0)
                    expect(page.get_by_role("button", name="Delete saved search ZZZ sibling search",
                                            exact=True)).to_be_visible()
                    expect(page.get_by_role("button", name="Save search", exact=True)).to_be_visible()
                    expect(page.get_by_label("Search name", exact=True)).to_have_value("AAA deletion target")
                    expect(page.get_by_role("button", name="Update search", exact=True)).to_have_count(0)
                    self.assertEqual(page.evaluate(
                        "() => localStorage.getItem('mjobs-search-profile:fixture')"), "")
                    self.assertEqual(external, [])
                    page.reload(wait_until="domcontentloaded")
                    expect(page.get_by_label("Saved search profile", exact=True)).to_have_value("")
                    context.close()
                    browser.close()

                with store.engine.connect() as connection:
                    searches = set(connection.execute(select(m.search_profiles.c.id)).scalars())
                    operations = {row["id"]: row["state"] for row in connection.execute(
                        select(m.operations.c.id, m.operations.c.state)).mappings()}
                    receipt = connection.execute(select(m.audit.c.id).where(
                        m.audit.c.entity_id == "delete-target",
                        m.audit.c.action == "SEARCH_PROFILE_SCHEDULE_ENQUEUED")).first()
                self.assertEqual(searches, {"delete-sibling", "foreign-search"})
                self.assertEqual(operations["delete-operation"], "CANCELLED")
                self.assertEqual(operations["sibling-operation"], "QUEUED")
                self.assertIsNotNone(receipt)
            finally:
                server.should_exit = True
                thread.join(timeout=15)
                sock.close()
                store.engine.dispose()
            self.assertFalse(thread.is_alive(), "Owned saved-search deletion fixture did not stop")
