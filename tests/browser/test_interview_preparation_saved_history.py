"""Connected browser acceptance for profile/job-scoped saved prep history."""
from copy import deepcopy
from importlib.util import find_spec
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unittest
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
PROFILE_ID = "fixture"
OTHER_PROFILE_ID = "other"
JOB_ONE_ID = "interview-saved-history-job-one"
JOB_TWO_ID = "interview-saved-history-job-two"


def _module_available(name):
    try:
        return find_spec(name) is not None
    except ModuleNotFoundError:
        return False


try:
    from playwright.sync_api import expect, sync_playwright
except ModuleNotFoundError:
    expect = sync_playwright = None


@unittest.skipUnless(
    expect is not None
    and (ROOT / "apps/web/dist/index.html").is_file()
    and _module_available("apps.api.main")
    and _module_available("services.career_profile.interview_preparation"),
    "NOT_RUN: built web app, Playwright, and connected interview-preparation API/service are required",
)
class InterviewPreparationSavedHistoryBrowserTests(unittest.TestCase):
    def test_saved_versions_reload_provenance_switch_isolation_and_no_submission(self):
        import uvicorn

        from apps.api.main import create_app
        from fixtures.browser_ports import bound_browser_socket
        from packages.persistence import models as m
        from packages.persistence.store import Store, upsert
        from services.career_profile.interview_preparation import create_interview_prep_pack
        from services.career_profile.story_bank import create_story, review_story
        from tests.integration.test_spine import PROFILE
        from sqlalchemy import select

        with tempfile.TemporaryDirectory(prefix="mjobs-interview-prep-saved-history-") as directory:
            root = Path(directory)
            store = Store(f"sqlite:///{(root / 'interview-prep.sqlite').as_posix()}")
            store.migrate()
            store.bind_workspace_mode("FIXTURE")

            profile = deepcopy(PROFILE)
            profile["facts"] = [{
                "id": "saved-history-python-fact",
                "text": "Maintained synthetic Python support services and documented incident recovery.",
                "kind": "accomplishment",
                "source": "Synthetic reviewed fixture history",
                "verified": True,
                "user_approved": True,
                "confidence": 100,
            }]
            store.save_profile(profile)
            other_profile = deepcopy(PROFILE)
            other_profile.update({"id": OTHER_PROFILE_ID, "name": "Other Synthetic Profile"})
            other_profile["facts"] = [{
                "id": "saved-history-other-profile-fact",
                "text": "Maintained synthetic Linux support systems and documented service recovery.",
                "kind": "accomplishment",
                "source": "Synthetic second-profile fixture history",
                "verified": True,
                "user_approved": True,
                "confidence": 100,
            }]
            store.save_profile(other_profile)

            with store.engine.begin() as connection:
                upsert(connection, m.companies, {
                    "id": "interview-saved-history-company",
                    "name": "Synthetic Saved History Systems",
                    "domain": "saved-history.example.test",
                })
                for job_id, title, skills in (
                    (JOB_ONE_ID, "Synthetic Python Interview Engineer", ["Python", "Kubernetes", "PostgreSQL"]),
                    (JOB_TWO_ID, "Synthetic Linux Interview Engineer", ["Linux", "TCP/IP"]),
                ):
                    upsert(connection, m.jobs, {
                        "id": job_id,
                        "company_id": "interview-saved-history-company",
                        "requisition": job_id,
                        "title": title,
                        "description": f"Synthetic role requiring {', '.join(skills)} support.",
                        "skills": skills,
                        "location": "Remote",
                        "remote_type": "REMOTE",
                        "attributes": {},
                    })
                    upsert(connection, m.routes, {
                        "id": f"route-{job_id}",
                        "job_id": job_id,
                        "company_id": "interview-saved-history-company",
                        "provider": "fixture",
                        "tenant": "interview-saved-history",
                        "requisition": job_id,
                        "url": f"https://jobs.example.test/{job_id}",
                    })

            def approved_story(profile_id, title, text, fact_id, tags):
                story = create_story(store, profile_id, {
                    "kind": "STAR_STORY",
                    "title": title,
                    "text": text,
                    "fact_ids": [fact_id],
                    "tags": tags,
                    "allowed_uses": ["INTERVIEW_PREPARATION"],
                })
                return review_story(
                    store, profile_id, story["story_id"], True, None,
                    expected_revision=story["revision"],
                )

            story_one = approved_story(
                PROFILE_ID,
                "Synthetic Python recovery story",
                "User-authored synthetic example: restored Python support after a configuration regression.",
                "saved-history-python-fact",
                ["python", "support"],
            )
            story_two = approved_story(
                PROFILE_ID,
                "Synthetic Kubernetes handoff story",
                "User-authored synthetic example: documented a Kubernetes handoff for support engineers.",
                "saved-history-python-fact",
                ["kubernetes", "support"],
            )
            other_story = approved_story(
                OTHER_PROFILE_ID,
                "Synthetic other-profile Linux story",
                "User-authored synthetic example: documented Linux service recovery for a second profile.",
                "saved-history-other-profile-fact",
                ["linux", "support"],
            )

            pack_one = create_interview_prep_pack(
                store, PROFILE_ID, JOB_ONE_ID, [story_one["story_id"]],
            )
            pack_two = create_interview_prep_pack(
                store, PROFILE_ID, JOB_ONE_ID,
                [story_one["story_id"], story_two["story_id"]],
            )
            job_two_pack = create_interview_prep_pack(
                store, PROFILE_ID, JOB_TWO_ID, [story_one["story_id"]],
            )
            other_profile_pack = create_interview_prep_pack(
                store, OTHER_PROFILE_ID, JOB_TWO_ID, [other_story["story_id"]],
            )
            self.assertEqual((pack_one["pack_version"], pack_two["pack_version"]), (1, 2))
            self.assertEqual(job_two_pack["pack_version"], 1)
            self.assertEqual(other_profile_pack["pack_version"], 1)
            self.assertTrue(any(item["topic"] == "Kubernetes" for item in pack_one["missing_evidence"]))
            self.assertTrue(any(item["topic"] == "PostgreSQL" for item in pack_two["missing_evidence"]))

            def table_snapshot(table):
                with store.engine.connect() as connection:
                    return [dict(row) for row in connection.execute(select(table)).mappings()]

            packs_before = table_snapshot(m.interview_prep_packs)
            documents_before = table_snapshot(m.documents)
            applications_before = table_snapshot(m.applications)

            sock = bound_browser_socket()
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            app = create_app(
                store,
                "http://127.0.0.1:1",
                root,
                "redis://127.0.0.1:1/0",
                operation_mode="FIXTURE",
            )
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            external_requests = []
            submission_attempts = []
            prep_posts = []
            collection_reads = []
            detail_reads = []
            try:
                thread.start()
                deadline = time.monotonic() + 10
                while not server.started:
                    if not thread.is_alive() or time.monotonic() > deadline:
                        self.fail("Synthetic interview-preparation browser API did not start")
                    time.sleep(0.02)

                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    context = browser.new_context()
                    context.add_init_script(
                        f"localStorage.setItem('mjobs-profile', {json.dumps(PROFILE_ID)})"
                    )

                    def local_only(route):
                        request = route.request
                        parsed = urlsplit(request.url)
                        if parsed.netloc != urlsplit(origin).netloc:
                            external_requests.append(request.url)
                            route.abort()
                            return
                        path = parsed.path
                        if path.endswith("/interview-prep-packs"):
                            if request.method == "GET":
                                collection_reads.append(request.url)
                            elif request.method == "POST":
                                prep_posts.append(request.url)
                        elif "/interview-prep-packs/" in path and request.method == "GET":
                            detail_reads.append(request.url)
                        if request.method != "GET" and re.search(
                            r"submit|submission|application|\bats\b|documents?", path, re.IGNORECASE,
                        ):
                            submission_attempts.append((request.method, request.url))
                            route.abort()
                            return
                        route.continue_()

                    context.route("**/*", local_only)
                    page = context.new_page()
                    page.set_default_timeout(8000)
                    page.goto(origin, wait_until="domcontentloaded")
                    self._open_job(page, JOB_ONE_ID, "Synthetic Python Interview Engineer")
                    prep = page.get_by_role("region", name="Interview preparation", exact=True)
                    expect(prep).to_be_visible()
                    expect(prep.get_by_role("button", name=re.compile(r"^Version 1 ·"))).to_be_visible()
                    expect(prep.get_by_role("button", name=re.compile(r"^Version 2 ·"))).to_be_visible()

                    # The API supplies ascending history. Default to the newest immutable pack.
                    expect(prep.get_by_role("article", name="Interview prep pack version 2", exact=True)).to_be_visible()
                    prep.get_by_role("button", name=re.compile(r"^Version 1 ")).click()
                    expect(prep.get_by_role("article", name="Interview prep pack version 1", exact=True)).to_be_visible()
                    # Choose the newer persisted version explicitly. Both its
                    # selected story revision and linked fact must be visible.
                    with page.expect_response(
                        lambda response: response.request.method == "GET"
                        and response.url.endswith(f"/interview-prep-packs/{pack_two['pack_id']}"),
                    ) as version_two_read:
                        prep.get_by_role("button", name=re.compile(r"^Version 2 ·")).click()
                    self.assertEqual(version_two_read.value.status, 200)
                    article = prep.get_by_role("article", name="Interview prep pack version 2", exact=True)
                    expect(article).to_be_visible()
                    expect(article).to_contain_text(f"career_story_revision:{story_one['story_id']}")
                    expect(article).to_contain_text(f"career_story_revision:{story_two['story_id']}")
                    expect(article).to_contain_text("career_fact:saved-history-python-fact")
                    expect(article.get_by_role("region", name="Missing evidence", exact=True)).to_contain_text("PostgreSQL")

                    page.reload(wait_until="domcontentloaded")
                    self._open_job(page, JOB_ONE_ID, "Synthetic Python Interview Engineer")
                    prep = page.get_by_role("region", name="Interview preparation", exact=True)
                    expect(prep).to_be_visible()
                    expect(prep.get_by_role("article", name="Interview prep pack version 2", exact=True)).to_be_visible()
                    # Reload and a history read must restore the exact persisted
                    # version detail instead of any unsaved page-local draft.
                    with page.expect_response(
                        lambda response: response.request.method == "GET"
                        and response.url.endswith(f"/interview-prep-packs/{pack_two['pack_id']}"),
                    ) as reloaded_version_two:
                        prep.get_by_role("button", name=re.compile(r"^Version 2 ·")).click()
                    self.assertEqual(reloaded_version_two.value.json(), pack_two)
                    article = prep.get_by_role("article", name="Interview prep pack version 2", exact=True)
                    expect(article).to_contain_text(f"career_story_revision:{story_two['story_id']}")
                    expect(article.get_by_role("region", name="Missing evidence", exact=True)).to_contain_text("PostgreSQL")

                    # Changing jobs replaces the previous detail and its source
                    # references with the independently saved job-two content.
                    self._open_job(page, JOB_TWO_ID, "Synthetic Linux Interview Engineer")
                    prep = page.get_by_role("region", name="Interview preparation", exact=True)
                    job_two_article = prep.get_by_role("article", name="Interview prep pack version 1", exact=True)
                    expect(job_two_article).to_be_visible()
                    expect(prep).to_contain_text(f"Job ID: {JOB_TWO_ID}")
                    # An approved story is still available within this profile. It is neither
                    # selected nor evidence for the second job's immutable pack.
                    second_story = prep.get_by_role("checkbox", name=re.compile("Synthetic Kubernetes handoff story"))
                    expect(second_story).to_be_visible()
                    expect(second_story).not_to_be_checked()
                    expect(job_two_article).to_contain_text(f"career_story_revision:{story_one['story_id']}")
                    expect(job_two_article).not_to_contain_text(f"career_story_revision:{story_two['story_id']}")
                    expect(prep).not_to_contain_text(f"Job ID: {JOB_ONE_ID}")
                    expect(job_two_article.get_by_role("region", name="Missing evidence", exact=True)).to_contain_text("Linux")

                    # Same target job, second profile: the prior profile's
                    # story/fact provenance must not remain in visible content.
                    page.get_by_label("Active profile", exact=True).select_option(OTHER_PROFILE_ID)
                    expect(page.get_by_label("Active profile", exact=True)).to_have_value(OTHER_PROFILE_ID)
                    self._open_job(page, JOB_TWO_ID, "Synthetic Linux Interview Engineer")
                    prep = page.get_by_role("region", name="Interview preparation", exact=True)
                    expect(prep.get_by_role("article", name="Interview prep pack version 1", exact=True)).to_be_visible()
                    expect(prep).to_contain_text(f"career_story_revision:{other_story['story_id']}")
                    expect(prep).to_contain_text("career_fact:saved-history-other-profile-fact")
                    expect(prep).not_to_contain_text(f"career_story_revision:{story_one['story_id']}")
                    expect(prep).not_to_contain_text("career_fact:saved-history-python-fact")

                    self.assertTrue(collection_reads, "Browser must load profile/job-scoped saved history")
                    self.assertTrue(detail_reads, "Browser must read exact persisted pack details")
                    self.assertTrue(any(
                        f"/profiles/{PROFILE_ID}/jobs/{JOB_ONE_ID}/interview-prep-packs" in url
                        for url in collection_reads
                    ))
                    self.assertTrue(any(
                        f"/profiles/{PROFILE_ID}/jobs/{JOB_TWO_ID}/interview-prep-packs" in url
                        for url in collection_reads
                    ))
                    self.assertTrue(any(
                        f"/profiles/{OTHER_PROFILE_ID}/jobs/{JOB_TWO_ID}/interview-prep-packs" in url
                        for url in collection_reads
                    ))
                    self.assertEqual(prep_posts, [], "History browsing must not create or alter packs")
                    self.assertFalse(external_requests, "Interview prep attempted an external request")
                    self.assertEqual(submission_attempts, [], "Interview prep attempted submission or document writes")
                    context.close()
                    browser.close()
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                sock.close()
                self.assertFalse(thread.is_alive())
                self.assertEqual(table_snapshot(m.interview_prep_packs), packs_before)
                self.assertEqual(table_snapshot(m.documents), documents_before)
                self.assertEqual(table_snapshot(m.applications), applications_before)
                store.engine.dispose()

    @staticmethod
    def _open_job(page, job_id, title):
        page.get_by_role("navigation", name="Main navigation").get_by_role(
            "button", name=re.compile(r"^Jobs"),
        ).click()
        page.locator(".job-card").filter(has_text=title).first.click()
        workspace = page.get_by_role("region", name="Interview preparation", exact=True)
        expect(workspace).to_be_visible()
        target = workspace.get_by_role("region", name="Selected interview target", exact=True)
        expect(target).to_contain_text(title)
        expect(target).to_contain_text(f"Job ID: {job_id}")


if __name__ == "__main__":
    unittest.main()
