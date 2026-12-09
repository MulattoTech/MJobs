"""Controlled transport proofs for the aggregator bootstrap boundary."""
import copy
import json
import threading
import time
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import pytest

from services.company_discovery import aggregator_bootstrap as subject
from services.company_discovery import aggregator_workflow as workflow
from services.company_discovery import public_client
from services.company_discovery.public_client import PublicCompanyClient, PublicFetchError


LISTING = 'https://weworkremotely.com/remote-jobs/example-engineer'
EMPLOYER = 'https://example.com/jobs/123'
NATIVE = 'https://boards-api.greenhouse.io/v1/boards/example/jobs/123'
BOARD = 'https://boards.greenhouse.io/example/jobs/123'


def inputs(description=None):
    raw = {'title': 'Example: Engineer', 'link': LISTING, 'guid': LISTING,
           'description': description or f'<a href="{BOARD}">Apply</a>'}
    normalized = {'requisition': 'example-engineer', 'title': 'Engineer',
                  'description': 'An engineering position', 'application_url': LISTING,
                  'attributes': {'provider': 'wwr', 'tenant': 'default', 'company_name': 'Example'}}
    source = {'company_id': 'company-1', 'provider': 'wwr', 'tenant': 'default',
              'endpoint': 'https://weworkremotely.com/remote-jobs.rss', 'collector_source_id': 'source-1'}
    policy = {'id': 'source-1', 'provider': 'wwr', 'tenant': 'default', 'strategy': 'API',
              'capabilities': {}, 'enabled': True, 'request_timeout': 10,
              'rate_limit': 60, 'concurrency': 1}
    profile = {'id': 'profile-1', 'version': 'b' * 64, 'preferences': {}}
    return raw, normalized, source, policy, profile


def employer_html(**changes):
    node = {'@type': 'JobPosting', 'title': 'Engineer', 'identifier': '123',
            'url': EMPLOYER, 'hiringOrganization': {'name': 'Example', 'url': 'https://example.com'}}
    node.update(changes)
    return '<script type="application/ld+json">' + json.dumps(node) + '</script>' + f'<a href="{BOARD}">Apply</a>'


def pages():
    return {NATIVE: httpx.Response(200, json={'id': 123, 'title': 'Engineer', 'absolute_url': EMPLOYER},
                                  request=httpx.Request('GET', NATIVE)),
            EMPLOYER: httpx.Response(200, text=employer_html(), request=httpx.Request('GET', EMPLOYER))}


def resolve(values=None, responses=None, **kwargs):
    raw, normalized, source, policy, profile = values or inputs()
    responses = responses or pages()
    seen = []
    def wire(client, url, deadline):
        seen.append(url)
        if url.endswith('/robots.txt') and url not in responses:
            return httpx.Response(200, text='User-agent: *\nAllow: /', request=httpx.Request('GET', url))
        return responses[url]
    # Use the production client's robots/redirect/deadline policy and replace only
    # its socket read; the resolver explicitly marks injected clients controlled.
    with patch.object(PublicCompanyClient, '_request_once', wire), patch.object(PublicCompanyClient, '_wait'):
        result = subject.corroborate_aggregator_job(raw, normalized, source, profile,
            source_policy=policy, check=kwargs.pop('check', lambda: None),
            client_factory=subject.BudgetedPublicClient, **kwargs)
    return result, seen


class _RateClock:
    def __init__(self):
        self.current = 100.0

    def monotonic(self):
        return self.current

    def sleep(self, seconds):
        self.current += seconds


def resolve_with_real_rate_gate(values, *, budget=None, check=None, clock=None, trace=None,
                                responses=None, verification_policy=None, pending_sha256=None,
                                diagnostic=None):
    """Replace socket reads and time, retaining production rate reservations/waits."""
    raw, normalized, source, policy, profile = values
    clock = clock or _RateClock()
    trace = trace if trace is not None else {}
    trace.update(clients=[], requests=[])
    responses = responses or pages()

    def factory(url, **kwargs):
        trace['clients'].append(url)
        return subject.BudgetedPublicClient(url, **kwargs)

    def wire(client, url, deadline):
        client._check()
        client._wait(deadline)
        client._budget()
        trace['requests'].append((url, clock.monotonic()))
        if url.endswith('/robots.txt') and url not in responses:
            return httpx.Response(200, text='User-agent: *\nAllow: /', request=httpx.Request('GET', url))
        return responses[url]

    # Replace each consumer's module binding, never the shared time module:
    # dashboard monitor threads must retain their real sleeps and deadlines.
    with patch.object(subject, 'time', clock), \
         patch.object(public_client, 'time', clock), \
         patch.object(PublicCompanyClient, '_request_once', wire):
        return subject.corroborate_aggregator_job(raw, normalized, source, profile,
            source_policy=policy, check=check or (lambda: None),
            client_factory=factory, budget=budget,
            verification_policy=verification_policy, pending_sha256=pending_sha256,
            diagnostic=diagnostic)


@pytest.mark.parametrize('host', ['jobs.lever.co', 'jobs.eu.lever.co', 'api.lever.co', 'api.eu.lever.co'])
def test_lever_host_is_not_independent_employer(host):
    markup = f'<a href="https://{host}/example/00000000-0000-0000-0000-000000000001">Apply</a>'
    assert subject._links(markup, LISTING) is None
    raw, normalized, *_ = inputs(markup)
    hint = subject.extract_bootstrap_hint(raw, normalized)
    assert hint['candidate_kind'] == 'AGGREGATOR_LISTING'


@pytest.mark.parametrize('host', ['jobs.lever.co', 'jobs.eu.lever.co',
                                  'api.lever.co', 'api.eu.lever.co'])
def test_native_greenhouse_cannot_name_lever_as_employer(host):
    employer = f'https://{host}/example/jobs/123'
    responses = pages()
    responses[NATIVE] = httpx.Response(200, json={'id': 123, 'title': 'Engineer',
        'absolute_url': employer}, request=httpx.Request('GET', NATIVE))
    receipt, seen = resolve(responses=responses)
    assert receipt is None
    assert employer not in seen
    assert host in subject.NON_EMPLOYER_HOSTS


@pytest.mark.parametrize('native', [None, {}, {'provider': 'lever'},
                                    {'provider': 'unknown'}])
def test_verified_bootstrap_rechecks_greenhouse_provider_before_domain_mutation(native):
    receipt = {'native': native} if native is not None else {'schema': 'LEVER_NATIVE_POSTING_CANDIDATE_V1'}
    authorization = {'authorization': workflow.AGGREGATOR_BOOTSTRAP_VERIFIED,
                     'aggregator_bootstrap_receipt': receipt,
                     'aggregator_bootstrap_domain': None}
    operation = {'kind': 'COMPANY_DISCOVER',
                 'params': {'fetch_mode': 'PUBLIC_HTTPS', 'discovery_request_id': 'r1'}}
    with patch.object(workflow, 'authorize_discovery_request', return_value=authorization), \
         patch.object(workflow, 'acquire_official_domain_from_aggregator_bootstrap') as acquire:
        with pytest.raises(PublicFetchError, match='DISCOVERY_BOOTSTRAP_PROOF_CHANGED'):
            workflow.execute_aggregator_bootstrap(object(), operation,
                                                  check=lambda: None, total_timeout=10)
        acquire.assert_not_called()


@pytest.mark.parametrize('rate,seconds', [(1, 30), (6, 30), (15, 12)])
def test_impossible_rate_window_is_explicit_before_any_client_or_egress(rate, seconds):
    values = inputs()
    values[3]['rate_limit'] = rate
    trace = {}
    with pytest.raises(PublicFetchError, match='^BOOTSTRAP_RATE_BUDGET_INCOMPATIBLE$'):
        resolve_with_real_rate_gate(values, budget=subject.BootstrapBudget(timeout_seconds=seconds), trace=trace)
    assert trace == {'clients': [], 'requests': []}


@pytest.mark.parametrize('rate', [7, 15, 60])
def test_compatible_rate_window_keeps_real_cross_origin_waits(rate):
    values = inputs()
    values[3]['rate_limit'] = rate
    trace = {}
    proof = resolve_with_real_rate_gate(values, trace=trace)
    assert proof['execution_scope'] == 'CONTROLLED_TRANSPORT'
    assert proof['source_policy_sha256'] == subject.canonical_digest(values[3])
    assert len(trace['clients']) == 2 and len(trace['requests']) == 4
    assert [url for url, _ in trace['requests']] == [
        'https://boards-api.greenhouse.io/robots.txt', NATIVE,
        'https://example.com/robots.txt', EMPLOYER]
    stamps = [stamp for _, stamp in trace['requests']]
    assert all(second - first >= 60.0 / rate - 1e-9 for first, second in zip(stamps, stamps[1:]))
    assert stamps[-1] - stamps[0] < proof['budget']['timeout_seconds']


def test_rate_clock_does_not_replace_time_used_by_unrelated_threads():
    """A background monitor must not consume this proof's synthetic deadline."""
    original_monotonic, original_sleep = time.monotonic, time.sleep
    active, finished = threading.Event(), threading.Event()
    main_thread = threading.get_ident()
    observed, foreign_fake_sleeps = [], []

    class Clock(_RateClock):
        released = False

        def sleep(self, seconds):
            if threading.get_ident() != main_thread:
                foreign_fake_sleeps.append(seconds)
            elif not self.released:
                self.released = True
                active.set()
                assert finished.wait(2), 'Unrelated thread did not observe the active rate wait'
            super().sleep(seconds)

    def unrelated_thread():
        try:
            if active.wait(2):
                observed.append((time.monotonic is original_monotonic, time.sleep is original_sleep))
                time.sleep(0)
        finally:
            finished.set()

    worker = threading.Thread(target=unrelated_thread, name='bootstrap-clock-isolation')
    worker.start()
    try:
        values, trace = inputs(), {}
        values[3]['rate_limit'] = 7
        proof = resolve_with_real_rate_gate(values, clock=Clock(), trace=trace)
    finally:
        active.set()
        worker.join(2)
    assert not worker.is_alive()
    assert observed == [(True, True)]
    assert foreign_fake_sleeps == []
    assert proof is not None and len(trace['requests']) == 4


def test_authorization_time_consumes_the_rate_window_without_restarting_deadline():
    values = inputs()
    values[3]['rate_limit'] = 15
    clock, trace = _RateClock(), {}
    checks = 0

    def check():
        nonlocal checks
        checks += 1
        if checks == 1:
            clock.sleep(18)

    with pytest.raises(PublicFetchError, match='^BOOTSTRAP_RATE_BUDGET_INCOMPATIBLE$'):
        resolve_with_real_rate_gate(values, clock=clock, check=check, trace=trace)
    assert trace == {'clients': [], 'requests': []}


@pytest.mark.parametrize('invalid', ['disabled_profile', 'source_binding', 'malformed_hint'])
def test_invalid_inputs_keep_precedence_over_rate_diagnostic(invalid):
    values = inputs()
    values[3]['rate_limit'] = 1
    if invalid == 'disabled_profile':
        values[4]['preferences'] = {'company_discovery': {'company_discovery_enabled': False}}
    elif invalid == 'source_binding':
        values[2]['collector_source_id'] = 'different-source'
    else:
        values[0]['link'] = 'https://other.example/job'
    trace = {}
    assert resolve_with_real_rate_gate(values, trace=trace) is None
    assert trace == {'clients': [], 'requests': []}


def test_authorization_loss_takes_precedence_over_impossible_rate_window():
    values = inputs()
    values[3]['rate_limit'] = 1
    trace, checks = {}, 0
    failure = PublicFetchError('DISCOVERY_AUTHORIZATION_CHANGED')

    def check():
        nonlocal checks
        checks += 1
        if checks == 2:
            raise failure

    with pytest.raises(PublicFetchError) as observed:
        resolve_with_real_rate_gate(values, check=check, trace=trace)
    assert observed.value is failure
    assert trace == {'clients': [], 'requests': []}


def test_exact_native_response_and_reciprocal_employer_produce_bound_receipt():
    values = inputs()
    original = copy.deepcopy(values)
    proof, seen = resolve(values)
    assert proof['schema'] == 'AGGREGATOR_NATIVE_BOOTSTRAP_V1'
    assert proof['execution_scope'] == 'CONTROLLED_TRANSPORT'
    assert proof['native']['job_id'] == '123'
    assert proof['employer_url'] == EMPLOYER
    assert proof['raw_sha256'] == subject.canonical_digest(values[0])
    assert proof['sha256'] == subject.canonical_digest({k: v for k, v in proof.items() if k != 'sha256'})
    assert NATIVE in seen and EMPLOYER in seen
    assert values == original


@pytest.mark.parametrize('field,value', [('id', 124), ('id', True), ('title', 'Other role'),
                                      ('absolute_url', 'https://boards.greenhouse.io/example/jobs/123')])
def test_mismatched_native_identity_never_produces_proof(field, value):
    responses = pages()
    native = responses[NATIVE].json()
    native[field] = value
    responses[NATIVE] = httpx.Response(200, json=native, request=httpx.Request('GET', NATIVE))
    proof, _ = resolve(responses=responses)
    assert proof is None


@pytest.mark.parametrize('changes', [{'title': 'Other role'}, {'identifier': '999'},
    {'hiringOrganization': {'name': 'Other company', 'url': 'https://example.com'}},
    {'hiringOrganization': {'name': 'Example', 'url': 'https://attacker.com'}}])
def test_employer_identity_requires_independent_structured_reciprocity(changes):
    responses = pages()
    responses[EMPLOYER] = httpx.Response(200, text=employer_html(**changes), request=httpx.Request('GET', EMPLOYER))
    assert resolve(responses=responses)[0] is None


def test_ambiguous_native_links_are_rejected_without_network():
    values = inputs(f'<a href="{BOARD}">Apply</a><a href="https://boards.greenhouse.io/other/jobs/123">Apply</a>')
    assert subject.extract_bootstrap_hint(values[0], values[1]) is None
    assert resolve(values)[1] == []


def test_pure_listing_fallback_is_only_an_untrusted_pointer():
    raw, normalized, *_ = inputs('<p>No external job links</p>')
    hint = subject.extract_bootstrap_hint(raw, normalized)
    assert hint['schema'] == 'AGGREGATOR_BOOTSTRAP_HINT_V1'
    assert hint['candidate_url'] == LISTING
    assert hint['candidate_kind'] == 'AGGREGATOR_LISTING'
    assert 'native' not in hint and 'employer_url' not in hint


def test_listing_apply_anchor_is_joined_to_native_absolute_url():
    values = inputs('<p>No external job links</p>')
    responses = pages()
    responses[LISTING] = httpx.Response(200, text=f'<a href="{EMPLOYER}">Apply for this position</a>',
                                      request=httpx.Request('GET', LISTING))
    proof, seen = resolve(values, responses)
    assert proof and seen.count(EMPLOYER) == 1
    assert proof['discovery_chain'][0]['url'] == LISTING


def test_missing_native_link_does_not_trigger_a_search_or_guess():
    values = inputs(f'<a href="{EMPLOYER}">Apply</a>')
    responses = pages()
    responses[EMPLOYER] = httpx.Response(200, text='No ATS evidence', request=httpx.Request('GET', EMPLOYER))
    proof, seen = resolve(values, responses)
    assert proof is None and NATIVE not in seen


@pytest.mark.parametrize('bad', ['http://example.com/jobs/123', 'https://127.0.0.1/jobs/123',
    'https://localhost/jobs/123', 'https://example.com:444/jobs/123', 'https://u:p@example.com/jobs/123'])
def test_unsafe_candidate_is_rejected_without_network(bad):
    values = inputs(f'<a href="{bad}">Apply</a>')
    assert resolve(values)[1] == []


def test_cancellation_exception_is_preserved():
    class Cancelled(RuntimeError): pass
    def check(): raise Cancelled('cancelled')
    with pytest.raises(Cancelled):
        resolve(check=check)


def test_request_budget_counts_robots_and_document_reads():
    proof, seen = resolve(budget=subject.BootstrapBudget(max_http_requests=3))
    assert proof is None
    assert len(seen) == 3


def test_total_deadline_is_not_restarted_for_a_new_origin():
    with patch.object(subject, 'time') as clock:
        clock.monotonic.side_effect = [0., 0., 31., 31., 31.]
        assert resolve()[0] is None


def test_cross_origin_redirect_remains_fail_closed():
    values = inputs()
    responses = pages()
    responses[NATIVE] = httpx.Response(302, headers={'location': 'https://other.example/123'},
                                     request=httpx.Request('GET', NATIVE))
    assert resolve(values, responses)[0] is None


@pytest.mark.parametrize('origin,blocked', [('https://boards-api.greenhouse.io', NATIVE),
                                          ('https://example.com', EMPLOYER)])
def test_robots_denial_stops_the_integrated_traversal(origin, blocked):
    responses = pages()
    robots = origin + '/robots.txt'
    responses[robots] = httpx.Response(200, text='User-agent: *\nDisallow: /', request=httpx.Request('GET', robots))
    proof, seen = resolve(responses=responses)
    assert proof is None and robots in seen and blocked not in seen


def test_byte_budget_refuses_even_the_first_socket_when_reservation_cannot_fit():
    assert resolve(budget=subject.BootstrapBudget(max_bytes=1024))[1] == []


def test_profile_policy_mutation_during_reads_cannot_create_receipt():
    values = inputs()
    calls = 0
    def check():
        nonlocal calls
        calls += 1
        if calls > 8:
            values[4]['preferences'] = {'company_discovery': {'company_discovery_enabled': False}}
    assert resolve(values, check=check)[0] is None


@pytest.mark.parametrize('mutation', ['disabled', 'profile', 'provider', 'collector'])
def test_source_profile_policy_conflicts_rejected_before_network(mutation):
    values = inputs()
    if mutation == 'disabled': values[3]['enabled'] = False
    if mutation == 'profile': values[4]['preferences'] = {'company_discovery': {'company_discovery_enabled': False}}
    if mutation == 'provider': values[3]['provider'] = 'greenhouse'
    if mutation == 'collector': values[2]['collector_source_id'] = 'other'
    assert resolve(values)[1] == []


def test_policy_hash_ignores_collection_telemetry_but_not_policy_changes():
    policy = inputs()[3]
    original = subject.canonical_digest(subject.source_policy_projection(policy))
    policy['last_attempt'] = 'later'
    assert subject.canonical_digest(subject.source_policy_projection(policy)) == original
    policy['rate_limit'] = 2
    assert subject.canonical_digest(subject.source_policy_projection(policy)) != original


def test_stricter_source_limits_are_applied_to_every_origin():
    values = inputs()
    values[3].update(request_timeout=3, rate_limit=15)
    observed = []
    original = subject.BudgetedPublicClient.__init__
    def record(client, *args, **kwargs):
        observed.append(kwargs.get('policy'))
        original(client, *args, **kwargs)
    with patch.object(subject.BudgetedPublicClient, '__init__', record):
        assert resolve(values)[0] is not None
    assert len(observed) == 2
    assert all(policy and policy.request_timeout == 3 and policy.rate_limit == 15
               and policy.concurrency == 1 for policy in observed)


def test_duplicate_json_native_keys_are_not_accepted():
    responses = pages()
    responses[NATIVE] = httpx.Response(200, content=b'{"id":123,"id":124,"title":"Engineer"}',
                                     request=httpx.Request('GET', NATIVE))
    assert resolve(responses=responses)[0] is None


def v2_inputs(description=None):
    from packages.domain.employer_verification import verification_policy_snapshot

    values = inputs(description)
    values[3]['rate_limit'] = 1
    values[4]['preferences'] = {'company_discovery': {'company_discovery_enabled': True,
        'employer_verification': {'version': 1, 'mode': 'GREENHOUSE_RECIPROCAL_V1',
                                  'activation_id': 'a' * 32}}}
    return values, verification_policy_snapshot(values[4])


def v2_binding(values, policy):
    return dict(profile_id=values[4]['id'], profile_version=values[4]['version'],
        verification_policy=policy, verification_policy_sha256=subject.canonical_digest(policy),
        source_snapshot=values[2], source_policy_sha256=subject.canonical_digest(values[3]))


def test_v2_direct_hint_keeps_collector_one_per_minute_and_shared_verification_spacing():
    values, policy = v2_inputs()
    original, trace = copy.deepcopy(values), {}
    observed_policies = []
    initialize = subject.BudgetedPublicClient.__init__
    def record(client, *args, **kwargs):
        observed_policies.append(kwargs['policy'])
        initialize(client, *args, **kwargs)
    with patch.object(subject.BudgetedPublicClient, '__init__', record):
        proof = resolve_with_real_rate_gate(values, verification_policy=policy,
            pending_sha256='c' * 64, trace=trace)
    assert proof['version'] == 2 and proof['schema'] == 'AGGREGATOR_NATIVE_BOOTSTRAP_V2'
    assert proof['execution_scope'] == 'CONTROLLED_TRANSPORT'
    assert proof['pending_sha256'] == 'c' * 64
    assert proof['source_policy_sha256'] == subject.canonical_digest(values[3])
    assert values == original and values[3]['rate_limit'] == 1
    assert len(observed_policies) == 2
    assert all((p.request_timeout, p.rate_limit, p.concurrency) == (10, 30, 1) for p in observed_policies)
    assert [row['role'] for row in proof['origin_policies']] == ['NATIVE_GREENHOUSE', 'EMPLOYER']
    assert [row['http_requests'] for row in proof['origin_policies']] == [2, 2]
    assert not any(urlsplit(url).hostname == 'weworkremotely.com'
                   for url, _ in trace['requests'])
    stamps = [stamp for _, stamp in trace['requests']]
    assert len(stamps) == 4 and all(b - a >= 2 - 1e-9 for a, b in zip(stamps, stamps[1:]))
    assert stamps[-1] - stamps[0] < 30
    assert subject.validate_v2_observations(proof, v2_binding(values, policy),
                                           subject.extract_bootstrap_hint(values[0], values[1]))


def test_v2_listing_first_one_per_minute_is_blocked_before_client_creation():
    values, policy = v2_inputs('<p>No direct employer or native link.</p>')
    trace = {}
    with pytest.raises(subject.BootstrapRateBudgetIncompatible):
        resolve_with_real_rate_gate(values, verification_policy=policy, pending_sha256='c' * 64, trace=trace)
    assert trace == {'clients': [], 'requests': []}


def test_v2_employer_first_hint_keeps_reciprocity_and_shared_verification_spacing():
    values, policy = v2_inputs(f'<a href="{EMPLOYER}">Apply for this job</a>')
    original, trace = copy.deepcopy(values), {}
    hint = subject.extract_bootstrap_hint(values[0], values[1])
    assert (hint['candidate_kind'], hint['candidate_url']) == ('EMPLOYER_PAGE', EMPLOYER)
    proof = resolve_with_real_rate_gate(values, verification_policy=policy,
                                       pending_sha256='c' * 64, trace=trace)
    assert (proof['schema'], proof['version']) == ('AGGREGATOR_NATIVE_BOOTSTRAP_V2', 2)
    assert proof['execution_scope'] == 'CONTROLLED_TRANSPORT'
    assert proof['pending_sha256'] == 'c' * 64
    assert proof['employer_url'] == proof['native']['absolute_url'] == EMPLOYER
    assert (proof['native']['tenant'], proof['native']['job_id']) == ('example', '123')
    assert proof['source_policy_sha256'] == subject.canonical_digest(values[3])
    assert proof['verification_policy_sha256'] == subject.canonical_digest(policy)
    assert values == original and values[3]['rate_limit'] == 1
    assert trace['clients'] == [EMPLOYER, NATIVE]
    assert [url for url, _ in trace['requests']] == [
        'https://example.com/robots.txt', EMPLOYER,
        'https://boards-api.greenhouse.io/robots.txt', NATIVE]
    assert [row['url'] for row in proof['discovery_chain']] == [EMPLOYER, NATIVE]
    assert [row['role'] for row in proof['origin_policies']] == ['NATIVE_GREENHOUSE', 'EMPLOYER']
    assert [row['http_requests'] for row in proof['origin_policies']] == [2, 2]
    assert all(row['policy_sha256'] == subject.canonical_digest(policy)
               for row in proof['origin_policies'])
    assert (proof['budget']['document_requests'], proof['budget']['http_requests']) == (2, 4)
    stamps = [stamp for _, stamp in trace['requests']]
    assert all(b - a >= 2 - 1e-9 for a, b in zip(stamps, stamps[1:]))
    assert stamps[-1] - stamps[0] < 30
    assert subject.validate_v2_observations(proof, v2_binding(values, policy), hint)


@pytest.mark.parametrize('failure', ['missing_native_link', 'wrong_native_job', 'different_employer'])
def test_v2_employer_first_reciprocity_failure_never_falls_back_to_listing(failure):
    values, policy = v2_inputs(f'<a href="{EMPLOYER}">Apply for this job</a>')
    responses, trace = pages(), {}
    if failure == 'missing_native_link':
        responses[EMPLOYER] = httpx.Response(200, text='<p>No native application link.</p>',
                                             request=httpx.Request('GET', EMPLOYER))
    else:
        native = responses[NATIVE].json()
        if failure == 'wrong_native_job':
            native['id'] = 124
        else:
            native['absolute_url'] = 'https://other-employer.example/jobs/123'
        responses[NATIVE] = httpx.Response(200, json=native, request=httpx.Request('GET', NATIVE))
    assert resolve_with_real_rate_gate(values, responses=responses, verification_policy=policy,
                                      pending_sha256='c' * 64, trace=trace) is None
    expected = ['https://example.com/robots.txt', EMPLOYER]
    if failure != 'missing_native_link':
        expected += ['https://boards-api.greenhouse.io/robots.txt', NATIVE]
    assert [url for url, _ in trace['requests']] == expected
    assert trace['clients'] == ([EMPLOYER] if failure == 'missing_native_link' else [EMPLOYER, NATIVE])
    assert values[3]['rate_limit'] == 1


@pytest.mark.parametrize("source_rate", [5, 15])
def test_v2_compatible_listing_keeps_source_lane_and_shared_native_employer_lane(source_rate):
    values, policy = v2_inputs('<p>No direct link.</p>')
    values[3]['rate_limit'] = source_rate
    responses, trace = pages(), {}
    responses[LISTING] = httpx.Response(200, text=f'<a href="{BOARD}">Apply</a>', request=httpx.Request('GET', LISTING))
    proof = resolve_with_real_rate_gate(values, responses=responses, verification_policy=policy,
                                       pending_sha256='c' * 64, trace=trace)
    assert proof['budget']['timeout_seconds'] == 30
    assert trace['requests'][-1][1] - trace['requests'][0][1] < 30
    assert proof['version'] == 2 and len(proof['origin_policies']) == 3
    source_stamps = [stamp for url, stamp in trace['requests']
                     if urlsplit(url).hostname == 'weworkremotely.com']
    verification_stamps = [stamp for url, stamp in trace['requests']
                           if urlsplit(url).hostname != 'weworkremotely.com']
    assert len(source_stamps) == 2 and source_stamps[1] - source_stamps[0] >= 60 / source_rate - 1e-9
    assert len(verification_stamps) == 4
    assert all(b - a >= 2 - 1e-9 for a, b in zip(verification_stamps, verification_stamps[1:]))
    assert proof['source_policy_sha256'] == subject.canonical_digest(values[3])
    assert subject.validate_v2_observations(proof, v2_binding(values, policy),
                                           subject.extract_bootstrap_hint(values[0], values[1]))


def test_v2_same_origin_redirect_counts_actual_http_without_resetting_lane():
    values, policy = v2_inputs()
    responses, trace = pages(), {}
    redirected = NATIVE + '?view=public'
    responses[NATIVE] = httpx.Response(302, headers={'Location': redirected}, request=httpx.Request('GET', NATIVE))
    responses[redirected] = httpx.Response(200, json={'id': 123, 'title': 'Engineer', 'absolute_url': EMPLOYER},
                                          request=httpx.Request('GET', redirected))
    proof = resolve_with_real_rate_gate(values, responses=responses, verification_policy=policy,
                                       pending_sha256='c' * 64, trace=trace)
    assert proof['budget']['http_requests'] == 5 and proof['budget']['document_requests'] == 2
    assert proof['origin_policies'][0]['http_requests'] == 3
    stamps = [stamp for _, stamp in trace['requests']]
    assert all(b - a >= 2 - 1e-9 for a, b in zip(stamps, stamps[1:]))
    assert subject.validate_v2_observations(proof, v2_binding(values, policy),
                                           subject.extract_bootstrap_hint(values[0], values[1]))


@pytest.mark.parametrize('host', ['weworkremotely.com', 'remotive.com', 'boards.greenhouse.io',
    'job-boards.greenhouse.io', 'boards-api.greenhouse.io', 'jobs.lever.co',
    'api.yubhub.co', 'yubhub.co', 'feeds.yubhub.co'])
@pytest.mark.parametrize('alias', ['{host}.', '{host_upper}.:443', '{host}:443', '{host_upper}'])
def test_v2_reserved_employer_hint_aliases_cannot_create_any_public_client(host, alias):
    authority = alias.format(host=host, host_upper=host.upper())
    candidate = 'https://' + authority + '/careers/example'
    values, policy = v2_inputs(f'<a href="{candidate}">Apply for this job</a>')
    trace = {}
    try:
        proof = resolve_with_real_rate_gate(values, verification_policy=policy,
                                           pending_sha256='c' * 64, trace=trace)
    except subject.BootstrapRateBudgetIncompatible:
        # Literal known-aggregator links may be discarded by the V1 extractor,
        # leaving the unchanged infeasible listing-first hint. Neither route
        # grants an EMPLOYER lane or opens a client.
        proof = None
    assert proof is None
    assert trace == {'clients': [], 'requests': []}


@pytest.mark.parametrize('host', ['weworkremotely.com', 'remotive.com', 'boards.greenhouse.io',
    'job-boards.greenhouse.io', 'boards-api.greenhouse.io', 'jobs.lever.co',
    'api.yubhub.co', 'yubhub.co', 'feeds.yubhub.co'])
@pytest.mark.parametrize('alias', ['{host}.', '{host_upper}.:443', '{host}:443', '{host_upper}'])
def test_v2_reserved_native_absolute_url_never_creates_an_employer_client(host, alias):
    values, policy = v2_inputs()
    website = 'https://' + alias.format(host=host, host_upper=host.upper()) + '/careers/example'
    responses, trace = pages(), {}
    responses[NATIVE] = httpx.Response(200,
        json={'id': 123, 'title': 'Engineer', 'absolute_url': website}, request=httpx.Request('GET', NATIVE))
    assert resolve_with_real_rate_gate(values, responses=responses, verification_policy=policy,
                                      pending_sha256='c' * 64, trace=trace) is None
    assert trace['clients'] == [NATIVE]
    assert [url for url, _ in trace['requests']] == ['https://boards-api.greenhouse.io/robots.txt', NATIVE]


@pytest.mark.parametrize('field,value', [('version', True), ('version', '1'),
    ('rate_limit', 60), ('rate_limit', True), ('request_timeout', 20), ('concurrency', 2),
    ('profile_id', 'another-profile'), ('profile_version', 'd' * 64),
    ('activation_id', 'd' * 32), ('mode', 'DISABLED'), ('native_provider', 'lever')])
def test_v2_changed_policy_cannot_create_a_client(field, value):
    values, policy = v2_inputs()
    policy[field] = value
    trace = {}
    assert resolve_with_real_rate_gate(values, verification_policy=policy,
        pending_sha256='c' * 64, trace=trace) is None
    assert trace == {'clients': [], 'requests': []}


@pytest.mark.parametrize('pending', [None, True, 2, 'x', 'c' * 63])
def test_v2_requires_the_exact_pending_digest(pending):
    values, policy = v2_inputs()
    trace = {}
    assert resolve_with_real_rate_gate(values, verification_policy=policy,
        pending_sha256=pending, trace=trace) is None
    assert trace == {'clients': [], 'requests': []}


@pytest.mark.parametrize('status,code', [(429, 'HTTP_STATUS_BLOCKED'), (503, 'HTTP_STATUS_ERROR')])
def test_v2_http_denial_retains_fixed_stop_without_another_origin_read(status, code):
    values, policy = v2_inputs()
    responses, trace = pages(), {}
    responses[NATIVE] = httpx.Response(status, headers={'Retry-After': '120'}, request=httpx.Request('GET', NATIVE))
    with pytest.raises(PublicFetchError, match='^' + code + '$'):
        resolve_with_real_rate_gate(values, responses=responses, verification_policy=policy,
                                   pending_sha256='c' * 64, trace=trace)
    assert [url for url, _ in trace['requests']] == ['https://boards-api.greenhouse.io/robots.txt', NATIVE]
    assert trace['clients'] == [NATIVE]


@pytest.mark.parametrize('robots,code', [('User-agent: *\nDisallow: /', 'ROBOTS_DENIED'),
                                       ('User-agent: *\nCrawl-delay: 31', 'BOOTSTRAP_DEADLINE')])
def test_v2_robots_rules_still_override_the_local_maximum(robots, code):
    values, policy = v2_inputs()
    responses, trace = pages(), {}
    url = 'https://boards-api.greenhouse.io/robots.txt'
    responses[url] = httpx.Response(200, text=robots, request=httpx.Request('GET', url))
    with pytest.raises(PublicFetchError, match='^' + code + '$'):
        resolve_with_real_rate_gate(values, responses=responses, verification_policy=policy,
                                   pending_sha256='c' * 64, trace=trace)
    assert [url for url, _ in trace['requests']] == [url]


@pytest.mark.parametrize('change', ['extra_origin', 'wrong_role', 'bool_count', 'missing_robots',
    'wrong_policy', 'foreign_final_url', 'bool_budget', 'expanded_timeout', 'extra_budget', 'wrong_profile'])
def test_v2_origin_and_budget_metadata_require_exact_typed_bindings(change):
    values, policy = v2_inputs()
    proof = resolve_with_real_rate_gate(values, verification_policy=policy, pending_sha256='c' * 64)
    binding = v2_binding(values, policy)
    if change == 'extra_origin':
        proof['origin_policies'].append(dict(proof['origin_policies'][0], origin='https://foreign.example'))
    elif change == 'wrong_role': proof['origin_policies'][0]['role'] = 'SOURCE_LISTING'
    elif change == 'bool_count': proof['origin_policies'][0]['http_requests'] = True
    elif change == 'missing_robots': proof['origin_policies'][0]['http_requests'] = 1
    elif change == 'wrong_policy': proof['origin_policies'][0]['policy_sha256'] = 'd' * 64
    elif change == 'foreign_final_url': proof['discovery_chain'][0]['final_url'] = 'https://foreign.example/job'
    elif change == 'bool_budget': proof['budget']['max_document_requests'] = True
    elif change == 'expanded_timeout': proof['budget']['timeout_seconds'] = 31
    elif change == 'extra_budget': proof['budget']['elapsed_seconds'] = 1
    elif change == 'wrong_profile': binding['profile_id'] = 'foreign'
    assert not subject.validate_v2_observations(proof, binding,
                                               subject.extract_bootstrap_hint(values[0], values[1]))


@pytest.mark.parametrize('version', [True, False, '1', '2', 0, 3, None])
def test_bootstrap_schema_selection_is_exact_and_cannot_downgrade(version):
    with pytest.raises(ValueError, match='DISCOVERY_BOOTSTRAP_PROOF_CHANGED'):
        subject.bootstrap_schemas(version)


def test_disabled_preference_preserves_the_exact_v1_receipt_shape_and_digest():
    from packages.domain.employer_verification import disabled_preference
    values = inputs()
    old = resolve(values)[0]
    values[4]['preferences'] = {'company_discovery': {'employer_verification': disabled_preference()}}
    disabled = resolve(values)[0]
    assert disabled == old and disabled['version'] == 1
    assert not {'pending_sha256', 'verification_policy_sha256', 'origin_policies'} & set(disabled)


def test_v2_five_per_minute_listing_still_refuses_consumed_authorization_window():
    values, policy = v2_inputs('<p>No direct link.</p>')
    values[3]['rate_limit'] = 5
    clock, trace = _RateClock(), {}
    checks = 0
    def check():
        nonlocal checks
        checks += 1
        if checks == 1:
            clock.sleep(13)
    with pytest.raises(subject.BootstrapRateBudgetIncompatible):
        resolve_with_real_rate_gate(values, clock=clock, check=check, trace=trace,
                                   verification_policy=policy, pending_sha256='c' * 64)
    assert trace == {'clients': [], 'requests': []}


def yubhub_inputs():
    raw, normalized, source, policy, profile = inputs()
    native_url = 'https://job-boards.greenhouse.io/example/jobs/123'
    raw = {'id': 'job_325efb42-19c', 'title': 'Engineer', 'company': 'Example',
           'source_url': native_url}
    normalized.update(requisition=raw['id'], application_url=native_url)
    normalized['attributes']['provider'] = 'yubhub'
    source.update(provider='yubhub', endpoint=(
        'https://api.yubhub.co/search?q=Backend+Engineer&perPage=10&country=US&arrangement=remote'))
    policy.update(provider='yubhub', strategy='PUBLIC_JSON')
    return raw, normalized, source, policy, profile


def test_yubhub_source_link_starts_a_reciprocally_corroborated_read():
    values = yubhub_inputs()
    raw, normalized, _, _, _ = values
    hint = subject.extract_bootstrap_hint(raw, normalized)
    assert hint is not None
    assert hint['listing_url'] == 'https://api.yubhub.co/stats/job/job_325efb42-19c'
    assert hint['candidate_url'] == raw['source_url']
    assert hint['candidate_kind'] == 'NATIVE_GREENHOUSE'
    receipt, seen = resolve(values)
    assert receipt is not None
    assert receipt['native']['job_id'] == '123'
    assert receipt['employer_url'] == EMPLOYER
    assert not any('yubhub.co' in url for url in seen)


@pytest.mark.parametrize('mutation', ['substituted_link', 'other_provider', 'wrong_endpoint'])
def test_yubhub_does_not_authorize_mismatched_source_identity(mutation):
    values = yubhub_inputs()
    raw, normalized, source, _, _ = values
    if mutation == 'substituted_link':
        normalized['application_url'] = 'https://boards.greenhouse.io/example/jobs/999'
    if mutation == 'other_provider':
        raw['source_url'] = normalized['application_url'] = 'https://jobs.lever.co/example/123'
    if mutation == 'wrong_endpoint':
        source['endpoint'] = 'https://api.yubhub.co/search?q=Unrelated'
    receipt, seen = resolve(values)
    assert receipt is None
    assert seen == []


def test_v2_malformed_policy_reports_validation_stage_without_transport():
    values, policy = v2_inputs()
    policy['request_timeout'] += 1
    diagnostic, trace = {}, {}

    assert resolve_with_real_rate_gate(values, verification_policy=policy,
        pending_sha256='c' * 64, diagnostic=diagnostic, trace=trace) is None

    assert diagnostic == {'stop_code': 'VERIFICATION_POLICY_INVALID'}
    assert trace == {'clients': [], 'requests': []}


def test_opt_in_diagnostics_report_success_without_changing_receipt():
    baseline, _ = resolve()
    diagnostic = {}
    observed, _ = resolve(diagnostic=diagnostic)
    assert observed == baseline
    assert diagnostic == {'stop_code': 'CORROBORATED'}
    assert 'stop_code' not in observed


@pytest.mark.parametrize('reject', [False, True], ids=['linked-proof', 'native-mismatch'])
@pytest.mark.parametrize('cleanup_fails', [False, True], ids=['clean-close', 'failed-close'])
def test_v2_diagnostic_is_published_only_after_client_cleanup(reject, cleanup_fails):
    values, policy = v2_inputs()
    responses = pages()
    if reject:
        responses[NATIVE] = httpx.Response(200,
            json={'id': 123, 'title': 'Unrelated role', 'absolute_url': EMPLOYER},
            request=httpx.Request('GET', NATIVE))
    options = dict(responses=responses, verification_policy=policy, pending_sha256='c' * 64)
    baseline = resolve_with_real_rate_gate(values, **options)
    diagnostic = {'stop_code': 'STALE', 'owner_marker': 'retained'}
    snapshots = []
    failure = PublicFetchError('CLIENT_CLEANUP_FAILED')
    close = subject.BudgetedPublicClient.close

    def observe_close(client):
        snapshots.append(dict(diagnostic))
        close(client)
        if cleanup_fails and len(snapshots) == 1:
            raise failure

    with patch.object(subject.BudgetedPublicClient, 'close', observe_close):
        if cleanup_fails:
            with pytest.raises(PublicFetchError) as raised:
                resolve_with_real_rate_gate(values, diagnostic=diagnostic, **options)
            assert raised.value is failure
            assert diagnostic == {'owner_marker': 'retained'}
        else:
            observed = resolve_with_real_rate_gate(values, diagnostic=diagnostic, **options)
            assert observed == baseline
            if reject:
                assert observed is None
                expected_code = 'NATIVE_JOB_MISMATCH'
            else:
                assert subject.validate_v2_observations(observed, v2_binding(values, policy),
                    subject.extract_bootstrap_hint(values[0], values[1]))
                expected_code = 'CORROBORATED'
            assert diagnostic == {'owner_marker': 'retained', 'stop_code': expected_code}

    assert snapshots == [{'owner_marker': 'retained'}] * (1 if reject else 2)


def test_opt_in_diagnostics_clear_stale_outcome_on_propagated_cancellation():
    diagnostic = {'stop_code': 'CORROBORATED', 'owner_marker': 'retained'}

    def cancelled():
        raise PublicFetchError('DISCOVERY_AUTHORIZATION_CHANGED')

    with pytest.raises(PublicFetchError, match='DISCOVERY_AUTHORIZATION_CHANGED'):
        resolve(diagnostic=diagnostic, check=cancelled)
    assert diagnostic == {'owner_marker': 'retained'}


def test_v2_terminal_http_error_clears_reused_diagnostic_without_changing_denial():
    values, policy = v2_inputs()
    responses, trace = pages(), {}
    responses[NATIVE] = httpx.Response(503, text='private-marker-v2',
        request=httpx.Request('GET', NATIVE))
    diagnostic = {'stop_code': 'CORROBORATED', 'owner_marker': 'retained'}

    with pytest.raises(PublicFetchError, match='^HTTP_STATUS_ERROR$'):
        resolve_with_real_rate_gate(values, responses=responses, trace=trace,
            verification_policy=policy, pending_sha256='c' * 64,
            diagnostic=diagnostic)

    assert diagnostic == {'owner_marker': 'retained'}
    assert [url for url, _ in trace['requests']] == [
        'https://boards-api.greenhouse.io/robots.txt', NATIVE]
    assert trace['clients'] == [NATIVE]


def test_opt_in_diagnostics_report_invalid_source_policy_without_egress():
    values = inputs()
    values[3]['rate_limit'] = True
    diagnostic = {'stop_code': 'CORROBORATED'}
    observed, seen = resolve(values, diagnostic=diagnostic)
    assert observed is None and seen == []
    assert diagnostic == {'stop_code': 'SOURCE_POLICY_INVALID'}


def test_opt_in_diagnostics_report_rejected_fetch_without_private_exception():
    diagnostic = {}
    observed, _ = resolve(responses={NATIVE: httpx.Response(503, text='private-marker-fetch',
        request=httpx.Request('GET', NATIVE))}, diagnostic=diagnostic)
    assert observed is None
    assert diagnostic == {'stop_code': 'FETCH_OR_PARSE_REJECTED'}
    assert 'private-marker' not in str(diagnostic)


def test_opt_in_diagnostics_reject_unbound_hint_without_transport():
    values = inputs()
    values[0]['link'] = 'https://foreign.example/job'
    diagnostic = {}
    observed, seen = resolve(values, diagnostic=diagnostic)
    assert observed is None and seen == []
    assert diagnostic == {'stop_code': 'HINT_NOT_ELIGIBLE'}


def test_opt_in_diagnostics_distinguish_missing_employer_native_link():
    values = inputs('<a href="https://example.com/jobs/123">Apply</a>')
    responses = pages()
    responses[EMPLOYER] = httpx.Response(200, text='<h1>Engineer</h1>',
                                         request=httpx.Request('GET', EMPLOYER))
    diagnostic = {}
    observed, seen = resolve(values, responses=responses, diagnostic=diagnostic)
    assert observed is None and seen == ['https://example.com/robots.txt', EMPLOYER]
    assert diagnostic == {'stop_code': 'EMPLOYER_NATIVE_LINK_MISSING'}


def test_opt_in_diagnostics_distinguish_native_title_mismatch():
    responses = pages()
    responses[NATIVE] = httpx.Response(200,
        json={'id': 123, 'title': 'Unrelated role', 'absolute_url': EMPLOYER},
        request=httpx.Request('GET', NATIVE))
    diagnostic = {}
    observed, seen = resolve(responses=responses, diagnostic=diagnostic)
    assert observed is None and NATIVE in seen and EMPLOYER not in seen
    assert diagnostic == {'stop_code': 'NATIVE_JOB_MISMATCH'}


def test_opt_in_diagnostics_do_not_expose_untrusted_page_content():
    responses = pages()
    responses[EMPLOYER] = httpx.Response(200, text='<p>private-marker-no-proof</p>',
                                         request=httpx.Request('GET', EMPLOYER))
    diagnostic = {}
    observed, _ = resolve(responses=responses, diagnostic=diagnostic)
    assert observed is None
    assert diagnostic == {'stop_code': 'EMPLOYER_JOB_PROOF_MISSING'}
    assert 'private-marker' not in str(diagnostic)


@pytest.mark.parametrize('mutation', ['wrong_endpoint', 'wrong_strategy'])
def test_diagnostic_preserves_exact_yubhub_source_admission(mutation):
    values = yubhub_inputs()
    if mutation == 'wrong_endpoint':
        values[2]['endpoint'] = 'https://api.yubhub.co/search?q=Unrelated'
    else:
        values[3]['strategy'] = 'API'
    diagnostic = {'stop_code': 'CORROBORATED'}
    receipt, seen = resolve(values, diagnostic=diagnostic)
    assert receipt is None and seen == []
    assert diagnostic == {'stop_code': 'SOURCE_BINDING_INVALID'}


def test_yubhub_diagnostic_does_not_change_the_corroborated_receipt():
    baseline, baseline_reads = resolve(yubhub_inputs())
    diagnostic = {}
    observed, observed_reads = resolve(yubhub_inputs(), diagnostic=diagnostic)
    assert observed == baseline and observed_reads == baseline_reads
    assert observed is not None and 'stop_code' not in observed
    assert diagnostic == {'stop_code': 'CORROBORATED'}


@pytest.mark.parametrize('origin', ['https://www.yubhub.co/jobs/123', 'https://api.yubhub.co/jobs/123'])
def test_reserved_yubhub_employer_origin_keeps_stable_diagnostic(origin):
    diagnostic = {}
    responses = pages()
    responses[NATIVE] = httpx.Response(
        200, json={'id': 123, 'title': 'Engineer', 'absolute_url': origin},
        request=httpx.Request('GET', NATIVE))
    observed, seen = resolve(responses=responses, diagnostic=diagnostic)
    assert observed is None
    assert diagnostic == {'stop_code': 'EMPLOYER_ORIGIN_INVALID'}
    assert not any(urlsplit(url).hostname == urlsplit(origin).hostname for url in seen)
