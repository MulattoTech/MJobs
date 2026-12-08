"""Bounded read-only Lever candidate transport; never enrolls or writes proof.

Only an already-authorized worker may supply the check callback and durable
source bindings. This module performs no authorization or database writes.
"""
from contextlib import ExitStack
import time

from services.company_discovery.aggregator_bootstrap import (
    BootstrapBudget, BudgetedPublicClient, _Budget, _ReadPolicy,
)
from services.company_discovery.fetch_policy import bounded_get
from services.company_discovery.lever_native_proof import (
    candidate_evidence_chain, candidate_read_plan,
)
from services.company_discovery.public_client import PublicFetchError


def fetch_lever_candidate_chain(pointer_url, employer_url, *, source_sha256,
                                expected_title, company_name, check, check_target,
                                rate_limit, request_timeout, total_timeout=30,
                                client_factory=None):
    """Read two exact origins under one deadline/rate/request/byte budget.

    A future worker must supply a fresh owner-bound check_target(role, url)
    before each document. Generic check continues to guard internal requests,
    deadline and cancellation. Result remains CANDIDATE_ONLY.
    """
    if (not callable(check) or not callable(check_target)
            or type(rate_limit) is not int
            or not 1 <= rate_limit <= 600
            or type(request_timeout) is not int
            or not 2 <= request_timeout <= 60
            or type(total_timeout) not in (int, float)
            or not 2 <= total_timeout <= 30
            or not isinstance(source_sha256, str)
            or len(source_sha256) != 64
            or any(ch not in '0123456789abcdef' for ch in source_sha256)
            or not isinstance(expected_title, str)
            or not 0 < len(expected_title.strip()) <= 512
            or not isinstance(company_name, str)
            or not company_name.strip()):
        raise PublicFetchError('LEVER_CANDIDATE_POLICY_INVALID')
    check()
    plan = candidate_read_plan(pointer_url, employer_url)
    if plan is None:
        return None
    limits = BootstrapBudget(max_document_requests=2, max_http_requests=4,
                             max_bytes=8 * 1024 * 1024,
                             timeout_seconds=total_timeout)
    tracker = _Budget(limits, check)
    read_policy = _ReadPolicy(min(request_timeout, 10), min(rate_limit, 60))
    tracker.require_rate_window(read_policy)
    factory = client_factory or BudgetedPublicClient
    responses = {}
    with ExitStack() as stack:
        for role in ('native', 'employer'):
            tracker.guard()
            url = plan[role + '_url']
            check_target(role, url)
            tracker.guard()
            remaining = tracker.deadline - time.monotonic()
            if remaining < 2:
                raise PublicFetchError('BOOTSTRAP_DEADLINE')
            client = factory(url, budget=tracker, check=tracker.guard,
                             total_timeout=remaining, policy=read_policy,
                             reserve_rate=tracker.reserve_rate)
            if (not isinstance(client, BudgetedPublicClient)
                    or client.item_budget is not tracker):
                raise PublicFetchError('LEVER_CANDIDATE_TRANSPORT_INVALID')
            stack.callback(client.close)
            if tracker.documents >= limits.max_document_requests:
                raise PublicFetchError('BOOTSTRAP_DOCUMENT_LIMIT')
            tracker.documents += 1
            response = bounded_get(client, url, expected_origin=plan[role + '_origin'])
            tracker.guard()
            if response.status_code != 200:
                return None
            responses[role] = response
        result = candidate_evidence_chain(pointer_url, responses['native'],
            responses['employer'], source_sha256=source_sha256,
            expected_title=expected_title, employer_url=employer_url,
            company_name=company_name)
        tracker.guard()
        return result
