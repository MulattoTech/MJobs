"""Bounded executable acceptance matrix for MJ-REQ-291.

This module intentionally does not turn a broad checklist into a false whole-
product PASS.  It exercises local public APIs and deterministic service
boundaries with synthetic data.  Rows that need a source server, worker,
browser, or real submission stay explicitly PARTIAL or NOT_RUN.
"""
from __future__ import annotations

from io import BytesIO

from docx import Document
from fastapi.testclient import TestClient
import pytest

from apps.api.main import create_app
from packages.domain.operation_errors import source_collection_error_category
from packages.domain.safety import Fact, Policy, SubmissionContext, evaluate_submission, select_verified_facts
from packages.persistence.store import Store
from services.ats_detection.detector import detect_ats
from services.dedupe.signals import (
    canonical_application_url,
    company_identity_signals,
    dedupe_title_key,
    description_hash,
)
from services.normalization.jobs import canonical_job_view, normalize_company_name


PASS = "PASS"
PARTIAL = "PARTIAL"
NOT_RUN = "NOT_RUN"

# Every literal row from MJ-REQ-291 is present.  PASS is reserved for rows with
# a live assertion below; narrower boundary evidence remains PARTIAL.
MATRIX = {
    "career_profile": {
        "PDF import": PASS,
        "DOCX import": PASS,
        "fact review": PASS,
        "skills": PASS,
        "experience": PASS,
        "education": PASS,
    },
    "search_profiles": {
        "create": PASS,
        "edit": PASS,
        "delete": NOT_RUN,
        "include/exclude": PASS,
        "location": PASS,
        "salary": PASS,
        "remote": PASS,
    },
    "global_sources": {
        "successful run": NOT_RUN,
        "empty run": NOT_RUN,
        "timeout": PARTIAL,
        "rate limit": PARTIAL,
        "malformed listing": NOT_RUN,
        "duplicate listing": NOT_RUN,
    },
    "company_discovery": {
        "new company": NOT_RUN,
        "known company": NOT_RUN,
        "alias": PARTIAL,
        "official domain": PARTIAL,
        "career page": NOT_RUN,
        "custom ATS domain": NOT_RUN,
        "multiple ATS portals": NOT_RUN,
        "failure": NOT_RUN,
        "rediscovery": NOT_RUN,
    },
    "ats_detection": {
        "Greenhouse": PASS,
        "Lever": PASS,
        "Ashby": PASS,
        "unknown": PASS,
        "ambiguous": PASS,
    },
    "job_model": {
        "normalize": PASS,
        "dedupe": PASS,
        "description changes": PASS,
        "closed job": NOT_RUN,
    },
    "matching": {
        "excellent": NOT_RUN,
        "strong": NOT_RUN,
        "weak": NOT_RUN,
        "required missing": NOT_RUN,
        "preferred missing": NOT_RUN,
        "remote mismatch": NOT_RUN,
        "salary mismatch": NOT_RUN,
    },
    "documents": {
        "resume generated": NOT_RUN,
        "cover letter generated": NOT_RUN,
        "unsupported claim detected": PASS,
        "version saved": PASS,
    },
    "applications": {
        "form fill": NOT_RUN,
        "upload": NOT_RUN,
        "question": NOT_RUN,
        "conditional field": NOT_RUN,
        "validation": PARTIAL,
        "review pause": PARTIAL,
        "CAPTCHA pause": PARTIAL,
        "submission": NOT_RUN,
        "confirmation": NOT_RUN,
        "uncertain submission": PARTIAL,
    },
    "idempotency": {
        "duplicate source run": NOT_RUN,
        "duplicate company discovery": NOT_RUN,
        "duplicate application queue": NOT_RUN,
        "concurrent submission": NOT_RUN,
    },
    "recovery": {
        "worker crash": NOT_RUN,
        "browser crash": NOT_RUN,
        "scheduler restart": NOT_RUN,
        "submission uncertainty": PARTIAL,
    },
    "security": {
        "XSS": PARTIAL,
        "SSRF": PARTIAL,
        "malicious URL": PASS,
        "path traversal": PASS,
        "malicious filename": PASS,
        "injection-like text": PARTIAL,
    },
}


EXPECTED_ROWS = {
    "career_profile": {"PDF import", "DOCX import", "fact review", "skills", "experience", "education"},
    "search_profiles": {"create", "edit", "delete", "include/exclude", "location", "salary", "remote"},
    "global_sources": {"successful run", "empty run", "timeout", "rate limit", "malformed listing", "duplicate listing"},
    "company_discovery": {"new company", "known company", "alias", "official domain", "career page", "custom ATS domain", "multiple ATS portals", "failure", "rediscovery"},
    "ats_detection": {"Greenhouse", "Lever", "Ashby", "unknown", "ambiguous"},
    "job_model": {"normalize", "dedupe", "description changes", "closed job"},
    "matching": {"excellent", "strong", "weak", "required missing", "preferred missing", "remote mismatch", "salary mismatch"},
    "documents": {"resume generated", "cover letter generated", "unsupported claim detected", "version saved"},
    "applications": {"form fill", "upload", "question", "conditional field", "validation", "review pause", "CAPTCHA pause", "submission", "confirmation", "uncertain submission"},
    "idempotency": {"duplicate source run", "duplicate company discovery", "duplicate application queue", "concurrent submission"},
    "recovery": {"worker crash", "browser crash", "scheduler restart", "submission uncertainty"},
    "security": {"XSS", "SSRF", "malicious URL", "path traversal", "malicious filename", "injection-like text"},
}


@pytest.fixture
def local_api(tmp_path):
    database_url = f"sqlite:///{(tmp_path / 'matrix.db').as_posix()}"
    store = Store(database_url)
    store.migrate()
    store.bind_workspace_mode("PERSONAL")
    client = TestClient(create_app(store, "http://127.0.0.1:1", tmp_path, operation_mode="PERSONAL"))
    try:
        yield client, store, database_url
    finally:
        client.close()
        store.engine.dispose()


def _profile():
    fact = lambda identifier, text, kind: {
        "id": identifier,
        "text": text,
        "kind": kind,
        "source": "synthetic-matrix-fixture",
        "verified": True,
        "user_approved": True,
        "confidence": 100,
    }
    return {
        "id": "matrix-profile",
        "name": "Synthetic Matrix Applicant",
        "email": "matrix@example.test",
        "facts": [
            fact("python", "Python", "skill"),
            fact("experience", "Built deterministic local fixtures", "experience"),
            fact("education", "Synthetic Bachelor of Science", "education"),
        ],
        "answers": [],
    }


def _search(name="Initial matrix search"):
    return {
        "id": "matrix-search",
        "profile_id": "matrix-profile",
        "name": name,
        "enabled": True,
        "include_titles": ["Python Engineer"],
        "exclude_titles": ["Principal"],
        "cities": ["Tulsa"],
        "remote": "REQUIRED",
        "salary_min": 90000,
        "salary_max": 150000,
        "salary_period": "YEAR",
    }


def test_matrix_is_complete_and_cannot_claim_aggregate_pass():
    assert set(MATRIX) == set(EXPECTED_ROWS)
    for domain, rows in EXPECTED_ROWS.items():
        assert set(MATRIX[domain]) == rows
        assert set(MATRIX[domain].values()) <= {PASS, PARTIAL, NOT_RUN}
    statuses = [status for rows in MATRIX.values() for status in rows.values()]
    assert PASS in statuses
    assert PARTIAL in statuses
    assert NOT_RUN in statuses
    assert not all(status == PASS for status in statuses)


def test_profile_import_review_search_filters_and_versions_survive_reopen(local_api, tmp_path):
    client, store, database_url = local_api
    created = client.put("/profiles", json=_profile())
    assert created.status_code == 200, created.text

    pdf = b"%PDF-1.4\n%%EOF"
    uploaded_pdf = client.post(
        "/profiles/matrix-profile/resumes",
        content=pdf,
        headers={"X-Filename": "matrix.pdf", "Content-Type": "application/pdf"},
    )
    assert uploaded_pdf.status_code == 201, uploaded_pdf.text
    assert uploaded_pdf.json()["status"] == "STORED_UNREVIEWED"

    document = Document()
    document.add_paragraph("Synthetic reviewed career record")
    stream = BytesIO()
    document.save(stream)
    uploaded_docx = client.post(
        "/profiles/matrix-profile/resumes",
        content=stream.getvalue(),
        headers={
            "X-Filename": "matrix.docx",
            "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "X-Resume-Series": uploaded_pdf.json()["series_id"],
        },
    )
    assert uploaded_docx.status_code == 201, uploaded_docx.text
    assert uploaded_docx.json()["id"] != uploaded_pdf.json()["id"]
    assert uploaded_docx.json()["series_id"] == uploaded_pdf.json()["series_id"]
    assert (uploaded_pdf.json()["version"], uploaded_docx.json()["version"]) == (1, 2)

    saved = client.put("/search-profiles", json=_search())
    assert saved.status_code == 200, saved.text
    edited = client.put("/search-profiles", json=_search("Edited matrix search"))
    assert edited.status_code == 200, edited.text

    store.engine.dispose()
    reopened = Store(database_url)
    try:
        profile = reopened.profile("matrix-profile")
        assert {(row["kind"], row["text"]) for row in profile["facts"]} == {
            ("skill", "Python"),
            ("experience", "Built deterministic local fixtures"),
            ("education", "Synthetic Bachelor of Science"),
        }
        with TestClient(create_app(reopened, "http://127.0.0.1:1", tmp_path, operation_mode="PERSONAL")) as after:
            resumes = after.get("/profiles/matrix-profile/resumes").json()["resumes"]
            assert {row["format"] for row in resumes} == {"pdf", "docx"}
            assert {(row["series_id"], row["version"]) for row in resumes} == {
                (uploaded_pdf.json()["series_id"], 1),
                (uploaded_pdf.json()["series_id"], 2),
            }
            search = after.get("/search-profiles/matrix-search")
            assert search.status_code == 200, search.text
            readback = search.json()
            criteria = readback["criteria"]
            assert readback["name"] == "Edited matrix search"
            assert criteria["include_titles"] == ["Python Engineer"]
            assert criteria["exclude_titles"] == ["Principal"]
            assert criteria["cities"] == ["Tulsa"]
            assert criteria["remote"] == "REQUIRED"
            assert criteria["salary_min"] == 90000
            assert criteria["salary_max"] == 150000
    finally:
        reopened.engine.dispose()


def test_local_classification_normalization_and_detection_oracles():
    assert source_collection_error_category("SOURCE_TIMEOUT") == "NETWORK_ERROR"
    assert source_collection_error_category("SOURCE_HTTP_429") == "RATE_LIMITED"
    assert source_collection_error_category("<malformed-provider-error>") is None

    assert normalize_company_name(" Example, Inc. ") == "example"
    assert dedupe_title_key("Senior Python Engineer") == dedupe_title_key("Senior Python Engineer!")
    assert description_hash("Build APIs https://tracking.invalid") == description_hash("Build APIs")
    view = canonical_job_view({"id": "job-1", "title": "Engineer", "company": "Example LLC", "description": "Build APIs"})
    assert view["normalized_company_name"] == "example"
    assert view["description_text"] == "Build APIs"

    assert detect_ats("https://boards.greenhouse.io/example").provider == "greenhouse"
    assert detect_ats("https://jobs.lever.co/example").provider == "lever"
    assert detect_ats("https://jobs.ashbyhq.com/example").provider == "ashby"
    assert detect_ats("https://careers.example.test/jobs").status == "NO_MATCH"
    ambiguous = detect_ats(
        "https://careers.example.test/jobs",
        '<div data-ats-provider="Lever"></div>'
        '<div data-ats-provider="Greenhouse"></div>',
    )
    assert ambiguous.status == "AMBIGUOUS"
    assert {candidate.provider for candidate in ambiguous.candidates} >= {"greenhouse", "lever"}

    alias_only = company_identity_signals({"name": "Example"}, {"name": "Example, Inc."})
    assert alias_only["name_overlap_only"] is True
    assert alias_only["same_company"] is False
    domain_match = company_identity_signals(
        {"name": "Example", "domains": ["example.test"]},
        {"name": "Example Holdings", "domains": ["example.test"]},
    )
    assert domain_match["same_company"] is True
    assert "DOMAIN" in domain_match["signals"]


def test_truthfulness_submission_and_security_boundaries(local_api):
    client, _, _ = local_api
    profile = _profile()
    assert client.put("/profiles", json=profile).status_code == 200

    facts = tuple(Fact(**{key: value for key, value in row.items() if key != "kind"}) for row in profile["facts"])
    assert [fact.id for fact in select_verified_facts(facts, ["python"])] == ["python"]
    with pytest.raises(ValueError, match="Missing verified approved fact"):
        select_verified_facts(facts, ["invented-qualification"])

    ready = dict(
        target="MOCK",
        state="READY_TO_SUBMIT",
        user_enabled=False,
        match_score=100,
        confidence=100,
        quality_approved=True,
        facts_verified=True,
        source_allowed=True,
        sensitive_answers_approved=True,
    )
    captcha = evaluate_submission(SubmissionContext(**ready, barrier="CAPTCHA"), Policy())
    assert captcha.allowed is False
    assert captcha.reasons == ("USER_INTERVENTION_REQUIRED",)
    uncertain = evaluate_submission(SubmissionContext(**{**ready, "state": "SUBMISSION_UNCONFIRMED"}), Policy())
    assert uncertain.allowed is False
    assert "SUBMISSION_UNCONFIRMED" in uncertain.reasons
    external = evaluate_submission(SubmissionContext(**{**ready, "target": "EXTERNAL"}), Policy())
    assert external.allowed is False
    assert "EXTERNAL_SUBMISSION_DISABLED" in external.reasons

    assert canonical_application_url("javascript:alert(1)") == ""
    assert canonical_application_url("https://example.test:bad-port/job") == ""
    for filename in ("../escape.pdf", "..\\escape.pdf", "evil.exe"):
        rejected = client.post(
            "/profiles/matrix-profile/resumes",
            content=b"%PDF-1.4\n%%EOF",
            headers={"X-Filename": filename, "Content-Type": "application/pdf"},
        )
        assert rejected.status_code in {409, 422}, rejected.text

    injected = client.put("/search-profiles", json={**_search(), "name": "<script>alert('matrix')</script>"})
    assert injected.status_code == 200, injected.text
    readback = client.get("/search-profiles/matrix-search").json()
    assert readback["name"] == "<script>alert('matrix')</script>"
    assert client.get("/search-profiles/matrix-search").headers["content-security-policy"].startswith("default-src 'self'")
