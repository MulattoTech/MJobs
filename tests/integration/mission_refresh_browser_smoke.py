"""Check refresh behavior in Chrome with browser-only responses and no campaign writes."""
from __future__ import annotations

import argparse
from copy import deepcopy
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]


def run(url, browser):
    context = browser.new_context(viewport={"width": 1280, "height": 820})
    page = context.new_page()
    errors = []
    writes = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("request", lambda request: writes.append(request.url) if request.method != "GET" else None)
    revision = "a" * 40
    original = {"pass": 191, "partial": 79, "not_run": 96, "total": 366, "accepted_percent": 52.2}
    reference = {"pass": 20, "partial": 4, "not_run": 35, "total": 59, "accepted_percent": 33.9}
    progress = {
        "available": True, "original": original, "reference": reference, "release_readiness": "PARTIAL",
        "areas": [{"name": "workflow", **original}], "priorities": [{"name": "P0", **original}],
        "history_capture": {"snapshot_id": 1}, "source_root": "Fixture main", "publication": {
            "status": "current", "revision": revision, "refresh_seconds": 60,
            "confirmed_at": "2026-12-05T16:00:00Z",
        },
    }
    requirement = {"id": "MJ-REQ-292", "area": "workflow", "priority": "P0", "status": "PASS"}
    capture = {"id": 1, "data": {"requirements": {"MJ-REQ-292": requirement}}}
    campaign = {
        "available": True, "schema_version": 1, "publication": {"revision": revision},
        "requirements": [{**requirement, "title": "Connected user journey"}],
        "campaigns": [{"requirement_id": "MJ-REQ-292", "source_revision": revision,
                       "scoreboard": {"verified_pass": 60}, "phases": [{"id": "F", "label": "Recovery",
                           "steps": [{"number": n, "title": f"Check step {n}", "status": "PASS",
                                      "observed_result": "Sanitized receipt"} for n in range(1, 61)]}]}],
    }
    activity = {
        "available": True, "observation": "RECENT_ACTIVITY", "sessions": [],
        "workspaces": [{"workspace": "Fixture workspace", "branch": "main", "changed_count": 1,
                        "changed_files": ["README.md"]}],
    }
    delivered = {"available": True, "events": [{"id": "fixture-review", "kind": "issue", "title": "Review evidence"}],
                 "coverage": {}, "total_recorded": 1, "total_matching": 1}
    progress_polls = 0
    offline = False

    def get_progress(route):
        nonlocal progress_polls
        progress_polls += 1
        if offline:
            route.fulfill(status=503, json={})
        else:
            route.fulfill(json=progress)

    page.route("**/api/**", lambda route: route.fulfill(status=503, json={}))
    page.route("**/api/launcher/options", lambda route: route.fulfill(json={"lanes": []}))
    page.route("**/api/progress", get_progress)
    page.route("**/api/progress/campaigns", lambda route: route.fulfill(json=campaign))
    page.route("**/api/progress/history?**", lambda route: route.fulfill(json={"points": [{
        "id": 1, "at": "2026-12-05T16:00:00Z", "original": original, "reference": reference,
    }]}))
    page.route("**/api/progress/history/1", lambda route: route.fulfill(json=capture))
    page.route("**/api/sprints/active", lambda route: route.fulfill(json=activity))
    page.route("**/api/delivery-ledger?**", lambda route: route.fulfill(json=delivered))
    page.goto(url, wait_until="domcontentloaded")

    priority = page.locator('details[data-key="priorities:P0"]')
    priority.locator(":scope > summary").click()
    ledger = priority.locator('details[data-key="campaign:MJ-REQ-292"]')
    ledger.locator(":scope > summary").click()
    phase = ledger.locator('details[data-key="campaign:MJ-REQ-292:phase:F"]')
    phase.locator(":scope > summary").click()
    step = phase.locator('details[data-key="campaign:MJ-REQ-292:step:41"]')
    summary = step.locator(":scope > summary")
    summary.click()
    summary.focus()
    summary.evaluate("el => { window.testSummary = el; el.scrollIntoView({block:'center'}); }")
    before = summary.evaluate("el => el.getBoundingClientRect().top")
    polls = progress_polls
    for _ in range(100):
        if progress_polls > polls:
            break
        page.wait_for_timeout(100)
    assert progress_polls > polls
    assert summary.evaluate("el => window.testSummary === el")
    assert abs(summary.evaluate("el => el.getBoundingClientRect().top") - before) <= 2

    progress = deepcopy(progress)
    progress["original"]["pass"] = 192
    progress["publication"]["revision"] = "b" * 40
    campaign["publication"]["revision"] = "b" * 40
    campaign["campaigns"][0]["source_revision"] = "b" * 40
    expect(page.locator(".release-main-metric .release-big")).to_contain_text("192 / 366", timeout=15000)
    for expanded in (priority, ledger, phase, step):
        assert expanded.evaluate("el => el.open")
    assert summary.evaluate("el => document.activeElement === el")
    assert abs(summary.evaluate("el => el.getBoundingClientRect().top") - before) <= 2

    offline = True
    expect(page.locator("#releaseRefreshTime")).to_contain_text("refresh failed", timeout=12000)
    assert step.evaluate("el => el.open")
    expect(page.locator(".release-main-metric .release-big")).to_contain_text("192 / 366")
    assert not errors, errors
    assert not writes, writes
    context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", help="Use this page instead of serving the worktree static files")
    args = parser.parse_args()

    class StaticHandler(SimpleHTTPRequestHandler):
        def translate_path(self, path):
            target = "/index.html" if path == "/" else path.removeprefix("/static")
            return super().translate_path(target)

        def log_message(self, *_args):
            pass

    static = ROOT / "tools" / "agent_dashboard" / "static"
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(StaticHandler, directory=static)) as server:
        url = args.url or f"http://127.0.0.1:{server.server_port}/"
        Thread(target=server.serve_forever, daemon=True).start()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome", headless=True)
            try:
                run(url, browser)
            finally:
                browser.close()
        server.shutdown()
    print("PASS: unchanged polls hold the DOM; changed evidence and outages preserve open details, scroll and focus")
