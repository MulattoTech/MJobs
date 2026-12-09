"""Owned static dashboard regression tests; every API response is synthetic."""
from copy import deepcopy
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

from tests.integration.mission_refresh_browser_smoke import run

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def static_browser():
    class Handler(SimpleHTTPRequestHandler):
        def translate_path(self, path):
            target = "/index.html" if path == "/" else path.removeprefix("/static")
            return super().translate_path(target)

        def log_message(self, *_args):
            pass

    static = ROOT / "tools/agent_dashboard/static"
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=static)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = f"http://127.0.0.1:{server.server_port}/"
        forbidden = []

        class GuardedBrowser:
            def __init__(self, browser):
                self.browser = browser

            def new_context(self, **kwargs):
                context = self.browser.new_context(**kwargs)

                def local_only(route):
                    request = route.request
                    if (request.method != "GET"
                            or urlsplit(request.url).netloc != urlsplit(origin).netloc):
                        forbidden.append((request.method, request.url))
                        route.abort()
                    elif urlsplit(request.url).path.startswith("/api/"):
                        route.fulfill(status=503, json={})
                    else:
                        route.continue_()

                context.route("**/*", local_only)
                return context

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                try:
                    yield origin, GuardedBrowser(browser)
                finally:
                    browser.close()
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()
            assert forbidden == []


def progress_fixture(page):
    original = {"pass": 191, "partial": 79, "not_run": 96, "total": 366, "accepted_percent": 52.2}
    reference = {"pass": 20, "partial": 4, "not_run": 35, "total": 59, "accepted_percent": 33.9}
    revision = "a" * 40
    requirement = {"id": "MJ-REQ-292", "area": "workflow", "priority": "P0", "status": "PASS"}
    data = {
        "available": True, "original": original, "reference": reference,
        "release_readiness": "PARTIAL", "areas": [{"name": "workflow", **original}],
        "priorities": [{"name": "P0", **original}], "history_capture": {"snapshot_id": 3},
        "source_root": "Synthetic fixture", "publication": {
            "status": "current", "revision": revision, "refresh_seconds": 60,
            "confirmed_at": "2026-12-05T16:00:00Z",
        },
    }
    campaign = {
        "available": True, "schema_version": 1, "publication": {"revision": revision},
        "requirements": [{**requirement, "title": "Synthetic workflow"}],
        "campaigns": [{"requirement_id": requirement["id"], "source_revision": revision,
                      "scoreboard": {"verified_pass": 1}, "phases": [
                          {"id": "F", "label": "Recovery", "steps": [
                              {"number": 1, "title": "Synthetic step", "status": "PASS",
                               "observed_result": "Sanitized synthetic receipt"}]}]}],
    }
    points = [{"id": i, "at": f"2026-12-0{i}T16:00:00Z", "original": original, "reference": reference}
              for i in (1, 2, 3)]
    captures = {i: {"id": i, "data": {"requirements": {
        requirement["id"]: {**requirement, "status": "FAIL" if i == 2 else "PASS"}}}}
        for i in (1, 2, 3)}
    page.route("**/api/launcher/options", lambda route: route.fulfill(json={"lanes": []}))
    page.route("**/api/progress/campaigns", lambda route: route.fulfill(json=campaign))
    page.route("**/api/progress/history?**", lambda route: route.fulfill(json={"points": points}))
    page.route("**/api/progress/history/*",
               lambda route: route.fulfill(json=captures[int(urlsplit(route.request.url).path.rsplit("/", 1)[1])]))
    page.route("**/api/progress", lambda route: route.fulfill(json=data))
    return data, captures


def wait_until(page, predicate, message):
    for _ in range(120):
        if predicate():
            return
        page.wait_for_timeout(100)
    raise AssertionError(message)


def test_historical_refresh_preserves_disclosures_scroll_and_focus(static_browser):
    origin, browser = static_browser
    run(origin, browser)


def test_unchanged_polled_timestamps_keep_disclosure_node(static_browser):
    origin, browser = static_browser
    context = browser.new_context()
    try:
        page = context.new_page()
        data, _ = progress_fixture(page)
        polls = []

        def progress(route):
            polls.append(len(polls) + 1)
            current = deepcopy(data)
            stamp = f"2026-12-08T16:00:{polls[-1]:02d}Z"
            current.update(observed_at=stamp, checkpoint={
                "current": True, "checkout_head_sha": "a" * 40, "checked_at": stamp})
            route.fulfill(json=current)

        page.route("**/api/progress", progress)
        page.goto(origin, wait_until="domcontentloaded")
        summary = page.locator('details[data-key="priorities:P0"] > summary')
        expect(summary).to_be_visible()
        summary.click()
        summary.focus()
        summary.evaluate("el => window.savedDisclosure = el")
        count = len(polls)
        wait_until(page, lambda: len(polls) > count, "No unchanged progress poll")
        page.wait_for_timeout(100)
        assert summary.evaluate("el => el === window.savedDisclosure")
        assert summary.evaluate("el => document.activeElement === el")
        expect(page.locator("#releaseContent")).to_contain_text(
            "Local card checkpoint CURRENT for checkout aaaaaaaaaa.")
        stamp = f"2026-12-08T16:00:{polls[-1]:02d}Z"
        rendered_time = page.evaluate("value => new Date(value).toLocaleString()", stamp)
        expect(page.locator("#releaseRefreshTime")).to_contain_text(
            "local card checked " + rendered_time)
    finally:
        context.close()


def test_paginated_ledger_survives_poll_tab_return_and_failed_refresh(static_browser):
    origin, browser = static_browser
    context = browser.new_context()
    try:
        page = context.new_page()
        page.add_init_script("""() => {
            window.ledgerPolls = [];
            const original = window.setInterval.bind(window);
            window.setInterval = (callback, ms, ...args) => {
                if (ms === 120000) window.ledgerPolls.push(callback);
                return original(callback, ms, ...args);
            };
        }""".removeprefix("() => ").strip())
        calls, offline = [], [False]

        def ledger(route):
            query = parse_qs(urlsplit(route.request.url).query)
            offset = int(query["offset"][0])
            kind = query["kind"][0]
            calls.append((kind, offset))
            if offline[0]:
                route.fulfill(status=503, json={})
                return
            ids = [] if kind == "pass" else range(offset, min(offset + 60, 63))
            route.fulfill(json={
                "available": True, "observed_at": "2026-12-08T16:00:00Z",
                "events": [{"id": f"event-{i}", "kind": "issue", "title": f"Synthetic event {i}",
                            "source": "Synthetic fixture"} for i in ids],
                "coverage": {}, "total_recorded": 63, "total_matching": 63,
                "has_more": kind != "pass" and offset == 0,
            })

        page.route("**/api/delivery-ledger?**", ledger)
        page.goto(origin, wait_until="domcontentloaded")
        feed = page.locator("#ledgerFeed")
        expect(feed.locator(".ledger-record")).to_have_count(60)
        expect(page.locator("#ledgerOlder")).to_be_enabled()
        page.locator("#ledgerOlder").click()
        expect(feed.locator(".ledger-record")).to_have_count(63)
        details = feed.locator(".ledger-record").first.locator("details")
        details.locator("summary").click()
        details.evaluate("el => window.savedLedger = el")
        before = list(calls)
        page.evaluate("""() => {
            window.ledgerPolls.forEach(callback => callback());
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
        page.wait_for_timeout(150)
        assert calls == before
        expect(feed.locator(".ledger-record")).to_have_count(63)
        assert details.evaluate("el => el === window.savedLedger && el.open")
        offline[0] = True
        page.locator("#ledgerRefresh").click()
        expect(page.locator("#ledgerStatus")).to_have_text("Activity history unavailable")
        expect(feed.locator(".ledger-record")).to_have_count(63)
        assert details.evaluate("el => el === window.savedLedger && el.open")
        offline[0] = False
        page.locator("#ledgerRefresh").click()
        expect(feed.locator(".ledger-record")).to_have_count(60)
        page.locator("#ledgerOlder").click()
        expect(feed.locator(".ledger-record")).to_have_count(63)
        assert ("all", 60) == calls[-1]
    finally:
        context.close()


@pytest.mark.parametrize("late_status", [200, 503])
def test_history_selection_ignores_late_success_and_error(static_browser, late_status):
    origin, browser = static_browser
    context = browser.new_context()
    try:
        page = context.new_page()
        data, captures = progress_fixture(page)
        held = []
        page.route("**/api/progress/history/2", lambda route: held.append(route))
        page.goto(origin, wait_until="domcontentloaded")
        select = page.locator("#progressHistorySelect")
        expect(select).to_have_value("1")
        select.select_option("2")
        wait_until(page, lambda: bool(held), "No delayed history request")
        select.select_option("3")
        expected_stamp = page.evaluate("new Date('2026-12-03T16:00:00Z').toLocaleString()")
        expect(page.locator("#progressHistoryStatus")).to_contain_text("Comparing with " + expected_stamp)
        expect(select).to_have_value("3")
        held.pop().fulfill(status=late_status, json=captures[2] if late_status == 200 else {})
        data["original"]["pass"] = 192
        expect(page.locator(".release-main-metric .release-big")).to_contain_text("192 / 366", timeout=15000)
        expect(select).to_have_value("3")
        expect(page.locator("#progressHistoryStatus")).not_to_contain_text("unavailable")
        expect(page.locator('[data-view-key="MJ-REQ-292"] .progress-transition')).to_have_count(0)
    finally:
        context.close()
