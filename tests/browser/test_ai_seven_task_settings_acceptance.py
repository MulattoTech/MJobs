"""MJ-REQ-109 connected acceptance: configure seven choices without inference."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from playwright.sync_api import expect, sync_playwright

from apps.api.main import create_app
from cli.ui_navigation import navigate_to_tab
from fixtures.browser_ports import bound_browser_socket
from packages.persistence.store import Store
from services.data_export import export_profile_backup
from tests.integration import test_ai_seven_task_settings_acceptance as contract

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless((ROOT / "apps/web/dist/index.html").is_file(),
                     "Build apps/web before browser acceptance")
class SevenTaskSettingsBrowserAcceptanceTests(unittest.TestCase):
    def _assert_fields(self, panel, selections):
        expect(panel.locator(".ai-task-settings fieldset")).to_have_count(7)
        for task, label in contract.TASK_LABELS:
            selection = selections[task]
            provider = panel.get_by_label(f"{label} provider", exact=True)
            model = panel.get_by_label(f"{label} model", exact=True)
            expect(provider).to_be_enabled()
            expect(provider).to_have_value(selection["provider"])
            expect(model).to_have_value(selection["model"] or "")
            if selection["provider"] == "disabled":
                expect(model).to_be_disabled()
            else:
                expect(model).to_be_enabled()

    def _fill_fields(self, panel, selections):
        for task, label in contract.TASK_LABELS:
            panel.get_by_label(f"{label} provider", exact=True).select_option("ollama")
            panel.get_by_label(f"{label} model", exact=True).fill(selections[task]["model"])

    def _save(self, page, panel, profile_id, selections, store):
        path = f"/profiles/{profile_id}/ai-task-settings"
        with page.expect_response(lambda response:
                urlsplit(response.url).path == path and response.request.method == "PUT") as saved:
            panel.get_by_role("button", name="Save AI task settings", exact=True).click()
        response = saved.value
        self.assertEqual(response.status, 200, response.text())
        self.assertEqual(response.json()["profile_id"], profile_id)
        self.assertEqual(response.json()["tasks"], selections)
        expect(page.get_by_role("status").filter(
            has_text="AI task settings saved for this profile.")).to_be_visible()
        self.assertEqual(store.ai_task_settings(profile_id), selections)

    def test_all_seven_choices_save_reload_and_stay_isolated_between_profiles(self):
        first = contract.model_selections("alpha")
        second = contract.model_selections("beta")
        with tempfile.TemporaryDirectory(prefix="mjobs-seven-task-browser-") as directory, \
                contract.forbid_provider_requests() as guards:
            root = Path(directory)
            database_url = f"sqlite:///{(root / 'settings.db').as_posix()}"
            store = Store(database_url)
            self.addCleanup(store.engine.dispose)
            store.migrate()
            store.bind_workspace_mode("PERSONAL")
            contract.seed_profiles(store)
            sock = bound_browser_socket()
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(
                create_app(store, "http://127.0.0.1:1", root,
                           "redis://127.0.0.1:1/0", operation_mode="PERSONAL"),
                log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Seven-task settings API did not start")
                    time.sleep(0.02)

                external, errors = [], []
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    try:
                        context = browser.new_context(viewport={"width": 1280, "height": 900})

                        def local_only(route):
                            if urlsplit(route.request.url).netloc != urlsplit(origin).netloc:
                                external.append(route.request.url)
                                route.abort()
                            else:
                                route.continue_()

                        context.route("**/*", local_only)
                        page = context.new_page()
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(origin, wait_until="domcontentloaded")
                        page.locator("#active-profile").select_option(contract.FIRST_PROFILE)
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        self._assert_fields(panel, contract.disabled_selections())
                        self._fill_fields(panel, first)
                        self._save(page, panel, contract.FIRST_PROFILE, first, store)

                        page.reload(wait_until="domcontentloaded")
                        expect(page.locator("#active-profile")).to_have_value(contract.FIRST_PROFILE)
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        self._assert_fields(panel, first)

                        page.locator("#active-profile").select_option(contract.SECOND_PROFILE)
                        self._assert_fields(panel, contract.disabled_selections())
                        self._fill_fields(panel, second)
                        self._save(page, panel, contract.SECOND_PROFILE, second, store)
                        self.assertEqual(store.ai_task_settings(contract.FIRST_PROFILE), first)

                        page.reload(wait_until="domcontentloaded")
                        expect(page.locator("#active-profile")).to_have_value(contract.SECOND_PROFILE)
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        self._assert_fields(panel, second)
                        page.locator("#active-profile").select_option(contract.FIRST_PROFILE)
                        self._assert_fields(panel, first)

                        # Every individual editor must preserve its six neighbors.
                        updates = contract.model_selections("alpha", revision=2)
                        for task, label in contract.TASK_LABELS:
                            panel.get_by_label(f"{label} model", exact=True).fill(updates[task]["model"])
                            first[task] = updates[task]
                            self._assert_fields(panel, first)
                        self._save(page, panel, contract.FIRST_PROFILE, first, store)
                        page.reload(wait_until="domcontentloaded")
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        self._assert_fields(panel, first)
                        page.locator("#active-profile").select_option(contract.SECOND_PROFILE)
                        self._assert_fields(panel, second)
                        self.assertEqual(errors, [])
                        self.assertEqual(external, [])
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                sock.close()
                self.assertFalse(thread.is_alive(), "Seven-task settings API must stop")

            # Read with another engine after the browser and server have stopped.
            reopened = Store(database_url)
            try:
                self.assertEqual(reopened.ai_task_settings(contract.FIRST_PROFILE), first)
                self.assertEqual(reopened.ai_task_settings(contract.SECOND_PROFILE), second)
            finally:
                reopened.engine.dispose()
                store.engine.dispose()
            for guard in guards:
                guard.assert_not_called()


    def test_failed_settings_load_preserves_saved_choices_until_successful_reload(self):
        first = contract.model_selections("alpha")
        second = contract.model_selections("beta")
        with tempfile.TemporaryDirectory(prefix="mjobs-settings-load-failure-") as directory, \
                contract.forbid_provider_requests() as guards:
            root = Path(directory)
            database_url = f"sqlite:///{(root / 'settings.db').as_posix()}"
            store = Store(database_url)
            self.addCleanup(store.engine.dispose)
            store.migrate()
            store.bind_workspace_mode("PERSONAL")
            contract.seed_profiles(store)
            store.save_ai_task_settings(contract.FIRST_PROFILE, first)
            store.save_ai_task_settings(contract.SECOND_PROFILE, second)
            sock = bound_browser_socket()
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(
                create_app(store, "http://127.0.0.1:1", root,
                           "redis://127.0.0.1:1/0", operation_mode="PERSONAL"),
                log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Settings-load failure API did not start")
                    time.sleep(0.02)

                external, errors, refused_reads, settings_writes = [], [], [], []
                first_path = f"/profiles/{contract.FIRST_PROFILE}/ai-task-settings"
                fail_settings_reads = True
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    try:
                        context = browser.new_context(viewport={"width": 1280, "height": 900})

                        def local_only(route):
                            parsed = urlsplit(route.request.url)
                            if parsed.netloc != urlsplit(origin).netloc:
                                external.append(route.request.url)
                                route.abort()
                            elif (parsed.path == first_path and route.request.method == "GET"
                                  and fail_settings_reads):
                                refused_reads.append(parsed.path)
                                route.fulfill(status=503, content_type="application/json",
                                              body='{"detail":{"code":"SYNTHETIC_SETTINGS_UNAVAILABLE"}}')
                            else:
                                if (parsed.path.endswith("/ai-task-settings")
                                        and route.request.method == "PUT"):
                                    settings_writes.append(parsed.path)
                                route.continue_()

                        context.route("**/*", local_only)
                        page = context.new_page()
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        page.goto(origin, wait_until="domcontentloaded")
                        page.locator("#active-profile").select_option(contract.FIRST_PROFILE)
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        expect(page.get_by_role("alert").filter(
                            has_text="Request rejected (503)")).to_be_visible()
                        expect(panel.get_by_text("Loading AI task settings…", exact=True)).not_to_be_visible()
                        self.assertTrue(refused_reads, "The existing profile's settings GET must fail")
                        save = panel.get_by_role("button", name="Save AI task settings", exact=True)
                        expect(save).to_be_disabled()
                        for _, label in contract.TASK_LABELS:
                            expect(panel.get_by_label(f"{label} provider", exact=True)).to_be_disabled()
                            expect(panel.get_by_label(f"{label} model", exact=True)).to_be_disabled()
                        self.assertEqual(settings_writes, [], "A failed load must not submit defaults")
                        self.assertEqual(store.ai_task_settings(contract.FIRST_PROFILE), first)
                        self.assertEqual(store.ai_task_settings(contract.SECOND_PROFILE), second)

                        # Recovery reads the original durable choices before saving is enabled.
                        fail_settings_reads = False
                        page.reload(wait_until="domcontentloaded")
                        expect(page.locator("#active-profile")).to_have_value(contract.FIRST_PROFILE)
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        self._assert_fields(panel, first)
                        expect(panel.get_by_role("button", name="Save AI task settings",
                                                 exact=True)).to_be_enabled()
                        self.assertEqual(settings_writes, [])

                        page.locator("#active-profile").select_option(contract.SECOND_PROFILE)
                        self._assert_fields(panel, second)
                        page.locator("#active-profile").select_option(contract.FIRST_PROFILE)
                        self._assert_fields(panel, first)
                        changed = contract.model_selections("alpha", revision=2)["job_scoring"]
                        panel.get_by_label("Job scoring model", exact=True).fill(changed["model"])
                        first["job_scoring"] = changed
                        self._save(page, panel, contract.FIRST_PROFILE, first, store)
                        self.assertEqual(settings_writes, [first_path])
                        self.assertEqual(store.ai_task_settings(contract.SECOND_PROFILE), second)
                        self.assertEqual(errors, [])
                        self.assertEqual(external, [])
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                sock.close()
                store.engine.dispose()
                self.assertFalse(thread.is_alive(), "Settings-load failure API must stop")

            reopened = Store(database_url)
            try:
                self.assertEqual(reopened.ai_task_settings(contract.FIRST_PROFILE), first)
                self.assertEqual(reopened.ai_task_settings(contract.SECOND_PROFILE), second)
            finally:
                reopened.engine.dispose()
                store.engine.dispose()
            for guard in guards:
                guard.assert_not_called()

    def test_late_save_response_cannot_replace_restored_profile_settings(self):
        first = contract.model_selections("alpha")
        second = contract.model_selections("beta")
        restored = contract.disabled_selections()
        with tempfile.TemporaryDirectory(prefix="mjobs-settings-restore-race-") as directory, \
                contract.forbid_provider_requests() as guards:
            root = Path(directory)
            database_url = f"sqlite:///{(root / 'settings.db').as_posix()}"
            store = Store(database_url)
            self.addCleanup(store.engine.dispose)
            store.migrate()
            store.bind_workspace_mode("PERSONAL")
            contract.seed_profiles(store)
            store.save_ai_task_settings(contract.FIRST_PROFILE, first)
            store.save_ai_task_settings(contract.SECOND_PROFILE, second)
            backup = export_profile_backup(store, contract.FIRST_PROFILE, output_dir=root)
            sock = bound_browser_socket()
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            server = uvicorn.Server(uvicorn.Config(
                create_app(store, "http://127.0.0.1:1", root,
                           "redis://127.0.0.1:1/0", operation_mode="PERSONAL"),
                log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Settings restore-race API did not start")
                    time.sleep(0.02)

                external, errors, settings_writes, held = [], [], [], {}
                first_path = f"/profiles/{contract.FIRST_PROFILE}/ai-task-settings"
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(headless=True)
                    try:
                        context = browser.new_context(viewport={"width": 1280, "height": 900})

                        def local_only(route):
                            parsed = urlsplit(route.request.url)
                            if parsed.netloc != urlsplit(origin).netloc:
                                external.append(route.request.url)
                                route.abort()
                                return
                            if parsed.path.endswith("/ai-task-settings") and route.request.method == "PUT":
                                settings_writes.append(parsed.path)
                            if parsed.path == "/profile-restores" and route.request.method == "POST":
                                response = route.fetch(timeout=10000, max_redirects=0)
                                held["restore"] = (route, response)
                            elif parsed.path == first_path and route.request.method == "PUT":
                                response = route.fetch(timeout=10000, max_redirects=0)
                                held["save"] = (route, response)
                            else:
                                route.continue_()

                        context.route("**/*", local_only)
                        page = context.new_page()
                        page.add_init_script(
                            f"localStorage.setItem('mjobs-profile', '{contract.FIRST_PROFILE}')")
                        page.on("pageerror", lambda error: errors.append(str(error)))

                        def retained_response(name):
                            deadline = time.monotonic() + 10
                            while name not in held and time.monotonic() < deadline:
                                # Pump browser events until the real server response is retained.
                                page.wait_for_timeout(20)
                            self.assertIn(name, held, f"The real {name} response must be retained")
                            return held[name]

                        page.goto(origin, wait_until="domcontentloaded")
                        navigate_to_tab(page, "Profile")
                        page.get_by_label("Choose a JSON backup file (maximum 5 MiB)",
                                          exact=True).set_input_files({
                            "name": "synthetic-settings-backup.json",
                            "mimeType": "application/json",
                            "buffer": json.dumps(backup).encode("utf-8"),
                        })
                        with page.expect_response(lambda response:
                                urlsplit(response.url).path == "/profile-restores/preview"
                                and response.request.method == "POST") as preview:
                            page.get_by_role("button", name="Preview backup", exact=True).click()
                        self.assertEqual(preview.value.status, 200, preview.value.text())
                        page.get_by_label(
                            "I understand this creates a new profile and imported information must be reviewed.",
                            exact=True).check()
                        page.get_by_role("button", name="Restore into a new profile", exact=True).click()
                        restore_route, restore_response = retained_response("restore")
                        self.assertEqual(restore_response.status, 201, restore_response.text())
                        restored_id = restore_response.json()["profile_id"]
                        self.assertNotIn(restored_id, {contract.FIRST_PROFILE, contract.SECOND_PROFILE})

                        # Sidebar navigation remains available while restore awaits its response.
                        navigate_to_tab(page, "AI Settings")
                        panel = page.get_by_role("region", name="AI task settings")
                        self._assert_fields(panel, first)
                        changed = contract.model_selections("alpha", revision=2)["job_scoring"]
                        panel.get_by_label("Job scoring model", exact=True).fill(changed["model"])
                        first["job_scoring"] = changed
                        panel.get_by_role("button", name="Save AI task settings", exact=True).click()
                        save_route, save_response = retained_response("save")
                        self.assertEqual(save_response.status, 200, save_response.text())
                        self.assertEqual(save_response.json()["profile_id"], contract.FIRST_PROFILE)
                        self.assertEqual(save_response.json()["tasks"], first)
                        self.assertEqual(store.ai_task_settings(contract.FIRST_PROFILE), first)
                        expect(page.locator("#active-profile")).to_be_disabled()

                        # The real restore callback switches profiles despite the pending save.
                        restored_path = f"/profiles/{restored_id}/ai-task-settings"
                        with page.expect_response(lambda response:
                                urlsplit(response.url).path == restored_path
                                and response.request.method == "GET") as loaded:
                            restore_route.fulfill(response=restore_response)
                        self.assertEqual(loaded.value.status, 200, loaded.value.text())
                        self.assertEqual(loaded.value.json()["profile_id"], restored_id)
                        self.assertEqual(loaded.value.json()["tasks"], restored)
                        expect(page.locator("#active-profile")).to_have_value(restored_id)
                        expect(panel.get_by_text("Loading AI task settings…", exact=True)).not_to_be_visible()
                        for task, label in contract.TASK_LABELS:
                            expect(panel.get_by_label(f"{label} provider", exact=True)).to_have_value(
                                restored[task]["provider"])
                            expect(panel.get_by_label(f"{label} model", exact=True)).to_have_value("")

                        with page.expect_response(lambda response:
                                urlsplit(response.url).path == first_path
                                and response.request.method == "PUT"):
                            save_route.fulfill(response=save_response)
                        expect(panel.get_by_role("button", name="Save AI task settings",
                                                 exact=True)).to_be_enabled()
                        self._assert_fields(panel, restored)
                        expect(page.get_by_role("status").filter(
                            has_text="AI task settings saved for this profile.")).not_to_be_visible()
                        self.assertEqual({**restored, **store.ai_task_settings(restored_id)}, restored)
                        self.assertEqual(store.ai_task_settings(contract.FIRST_PROFILE), first)
                        self.assertEqual(store.ai_task_settings(contract.SECOND_PROFILE), second)

                        # A subsequent ordinary save must retain the new profile's own choices.
                        self._save(page, panel, restored_id, restored, store)
                        self.assertEqual(settings_writes, [first_path, restored_path])
                        self.assertEqual(errors, [])
                        self.assertEqual(external, [])
                    finally:
                        browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                sock.close()
                store.engine.dispose()
                self.assertFalse(thread.is_alive(), "Settings restore-race API must stop")

            reopened = Store(database_url)
            try:
                self.assertEqual(reopened.ai_task_settings(restored_id), restored)
                self.assertEqual(reopened.ai_task_settings(contract.FIRST_PROFILE), first)
                self.assertEqual(reopened.ai_task_settings(contract.SECOND_PROFILE), second)
            finally:
                reopened.engine.dispose()
            for guard in guards:
                guard.assert_not_called()


if __name__ == "__main__":
    unittest.main()
