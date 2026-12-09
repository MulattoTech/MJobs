"""Synthetic campaign presentation checks; all API routes are intercepted."""
from collections import Counter

import pytest
from playwright.sync_api import expect

from tests.integration.test_mission_refresh_browser import progress_fixture, static_browser


def campaign_fixture(revision, statuses, source_kind):
    counts = Counter(statuses)
    phases = []
    for phase, start, end in (("A", 1, 8), ("B", 9, 22), ("C", 23, 31),
                              ("D", 32, 35), ("E", 36, 53), ("F", 54, 60)):
        phases.append({
            "id": phase, "label": f"Phase {phase}",
            "steps": [{"number": number, "title": f"Synthetic step {number}",
                       "status": statuses[number - 1]} for number in range(start, end + 1)],
        })
    return {
        "available": True, "schema_version": 1,
        "publication": {"revision": revision},
        "requirements": [{"id": "MJ-REQ-292", "title": "Synthetic workflow"}],
        "campaigns": [{
            "requirement_id": "MJ-REQ-292",
            "source_revision": revision,
            "evidence_revision": "e" * 40,
            "source_kind": source_kind,
            "updated_at_utc": "2026-11-06T10:00:00-06:00",
            "scoreboard": {"total": 60, "verified_pass": counts["PASS"],
                          **{key: counts[key] for key in ("PARTIAL", "NOT_RUN", "FAIL", "BLOCKED")}},
            "phases": phases,
        }],
    }


@pytest.mark.parametrize("source_kind,source_label", [
    ("working_checkpoint", "Current checkout revision"),
    ("published_main", "Published source revision"),
])
def test_campaign_full_denominator_utc_and_distinct_revisions(static_browser, source_kind, source_label):
    origin, browser = static_browser
    context = browser.new_context(timezone_id="America/Chicago")
    try:
        page = context.new_page()
        data, _ = progress_fixture(page)
        revision = data["publication"]["revision"]
        payload = campaign_fixture(revision, ["PARTIAL"] * 53 + ["NOT_RUN"] * 7, source_kind)
        page.route("**/api/progress/campaigns", lambda route: route.fulfill(json=payload))
        page.goto(origin, wait_until="domcontentloaded")
        group = page.locator('details[data-key="priorities:P0"]')
        group.locator(":scope > summary").click()
        row = group.locator('[data-view-key="MJ-REQ-292"]')
        expected = ("0 VERIFIED PASS (0.0%) · 53 PARTIAL (88.3%) · "
                    "7 NOT_RUN (11.7%) · 60 total")
        expect(row.locator(".campaign-row-score")).to_have_text(expected)
        campaign = row.locator(".campaign-details")
        campaign.locator(":scope > summary").click()
        expect(campaign.locator(".campaign-scoreboard")).to_have_text(expected)
        expect(campaign.locator(".campaign-checkpoint")).to_contain_text(
            "2026-11-06T16:00:00.000Z UTC")
        expect(campaign.locator(".campaign-checkpoint")).to_contain_text(
            "evidence revision " + "e" * 40)
        source = campaign.locator(".campaign-source")
        source.locator(":scope > summary").click()
        expect(source).to_contain_text("Ledger evidence revision: " + "e" * 40)
        expect(source).to_contain_text(source_label + ": " + revision)
        other_label = "Published source revision" if source_kind == "working_checkpoint" else "Current checkout revision"
        expect(source).not_to_contain_text(other_label)
        phases = campaign.locator(".campaign-phase")
        expect(phases).to_have_count(6)
        for index, total in enumerate((8, 14, 9, 4, 18, 7)):
            expected_phase = (
                f"0 VERIFIED PASS (0.0%) · {total} PARTIAL (100.0%) · 0 NOT_RUN (0.0%) · {total} total"
                if index < 5 else
                f"0 VERIFIED PASS (0.0%) · 0 PARTIAL (0.0%) · {total} NOT_RUN (100.0%) · {total} total"
            )
            expect(phases.nth(index).locator(".campaign-phase-counts")).to_have_text(expected_phase)
        expect(campaign.locator(".campaign-step")).to_have_count(60)
    finally:
        context.close()


def test_campaign_fail_blocked_and_phase_percentages_use_all_steps(static_browser):
    origin, browser = static_browser
    context = browser.new_context()
    try:
        page = context.new_page()
        data, _ = progress_fixture(page)
        statuses = ["PASS", "PARTIAL"] + ["NOT_RUN"] * 56 + ["FAIL", "BLOCKED"]
        payload = campaign_fixture(data["publication"]["revision"], statuses, "working_checkpoint")
        page.route("**/api/progress/campaigns", lambda route: route.fulfill(json=payload))
        page.goto(origin, wait_until="domcontentloaded")
        group = page.locator('details[data-key="priorities:P0"]')
        group.locator(":scope > summary").click()
        row = group.locator('[data-view-key="MJ-REQ-292"]')
        expected = ("1 VERIFIED PASS (1.7%) · 1 PARTIAL (1.7%) · 56 NOT_RUN (93.3%) · "
                    "1 FAIL (1.7%) · 1 BLOCKED (1.7%) · 60 total")
        expect(row.locator(".campaign-row-score")).to_have_text(expected)
        campaign = row.locator(".campaign-details")
        campaign.locator(":scope > summary").click()
        expect(campaign.locator(".campaign-scoreboard")).to_have_text(expected)
        expect(campaign.locator('[data-key="campaign:MJ-REQ-292:phase:A"] .campaign-phase-counts')).to_have_text(
            "1 VERIFIED PASS (12.5%) · 1 PARTIAL (12.5%) · 6 NOT_RUN (75.0%) · 8 total")
        expect(campaign.locator('[data-key="campaign:MJ-REQ-292:phase:F"] .campaign-phase-counts')).to_have_text(
            "0 VERIFIED PASS (0.0%) · 0 PARTIAL (0.0%) · 5 NOT_RUN (71.4%) · "
            "1 FAIL (14.3%) · 1 BLOCKED (14.3%) · 7 total")
    finally:
        context.close()
