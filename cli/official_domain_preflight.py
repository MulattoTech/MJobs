"""Read-only employer-to-ATS link-chain preflight; not domain acceptance.

No database imports, application submission, or mutation of company records.
The existing guarded PublicCompanyClient owns all public network requests.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from services.company_discovery.public_client import PublicCompanyClient, PublicFetchError


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag not in {"a", "iframe"}:
            return
        values = dict(attrs)
        target = values.get("href") if tag == "a" else values.get("src")
        if target:
            self.links.append(target)


def _host(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.port not in (None, 443) or len(host) > 253
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*", host)):
        raise ValueError("HTTPS_ORIGIN_REQUIRED")
    return parts.hostname


def same_job_chain(job_url, job_html, apply_url, apply_html, ats_url, job_id):
    """Corroborate links only; this does not authorize company-domain promotion."""
    if not re.fullmatch(r"[0-9]{4,12}", job_id):
        raise ValueError("JOB_ID_INVALID")
    employer = _host(job_url)
    if _host(apply_url) != employer or _host(ats_url) != "job-boards.greenhouse.io":
        raise ValueError("ORIGIN_MISMATCH")
    if not re.search(r"(?:/|=)" + re.escape(job_id) + r"(?:[/?&#]|$)", job_url):
        raise ValueError("JOB_ID_MISMATCH")
    job_links = Links()
    job_links.feed(job_html)
    apply_links = Links()
    apply_links.feed(apply_html)
    resolved_job = {urljoin(job_url, target) for target in job_links.links}
    resolved_apply = {urljoin(apply_url, target) for target in apply_links.links}
    if apply_url not in resolved_job or ats_url not in resolved_apply:
        raise ValueError("RECIPROCAL_LINK_MISSING")
    ats = urlsplit(ats_url)
    if ats.path != "/embed/job_app" or ats.query != f"for=stripe&token={job_id}":
        raise ValueError("ATS_POSTING_MISMATCH")
    return {"employer_domain": employer, "job_id": job_id,
            "job_url": job_url, "apply_url": apply_url, "ats_url": ats_url}


def _read(url):
    client = PublicCompanyClient(url)
    try:
        response = client.get(url)
        return response.text, hashlib.sha256(response.content).hexdigest(), str(response.url)
    finally:
        client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-url", required=True)
    parser.add_argument("--apply-url", required=True)
    parser.add_argument("--ats-url", required=True)
    parser.add_argument("--job-id", required=True)
    parser.add_argument("--evidence-dir", required=True)
    args = parser.parse_args(argv)
    result = {"schema_version": 1, "kind": "READ_ONLY_CANDIDATE_CORROBORATION",
              "acceptance_status": "NOT_REVIEWED",
              "captured_at_utc": datetime.now(timezone.utc).isoformat(),
              "external_submission_enabled": False}
    try:
        job_html, job_sha, actual_job = _read(args.job_url)
        apply_html, apply_sha, actual_apply = _read(args.apply_url)
        if actual_job != args.job_url or actual_apply != args.apply_url:
            raise ValueError("REDIRECTED_ORIGIN_OR_PATH")
        chain = same_job_chain(args.job_url, job_html, args.apply_url, apply_html,
                               args.ats_url, args.job_id)
        result.update(state="CANDIDATE_CORROBORATED", chain=chain,
                      job_response_sha256=job_sha, apply_response_sha256=apply_sha)
    except (PublicFetchError, ValueError) as error:
        result.update(state="NOT_VERIFIED", reason=str(error))
    folder = Path(args.evidence_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "official-domain-preflight.json"
    # Supporting evidence must never replace a journey or an earlier receipt.
    with target.open("x", encoding="utf-8") as stream:
        stream.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(json.dumps({"state": result["state"], "evidence": str(target),
                      "acceptance_status": result["acceptance_status"]}))
    return 0 if result["state"] == "CANDIDATE_CORROBORATED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
