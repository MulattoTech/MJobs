# Built In source evaluation — MJ-REQ-017.S09

**Status:** blocked; no adapter or capabilities declared.

**Last checked:** 2026-12-06.

## Verified blocker

No first-party documentation for an unauthenticated outbound Built In job-search
API or public job feed was found. Built In's [standard job-sync feed
instructions](https://knowledgebase.builtin.com/s/article/Setting-up-your-job-sync-with-Built-In-s-standard-feed-options)
describe an employer or ATS supplying XML/JSON job data **to Built In** for the
employer's Built In profile. They do not document a feed for consumers to
retrieve Built In's listings. The [public jobs page](https://builtin.com/jobs)
renders job listings, but a rendered page is not a documented collection
contract and does not establish permission or stable schema for an adapter.

A single unauthenticated GET to `https://builtin.com/robots.txt`, with a
6-second timeout and no cookies or custom headers, returned HTTP 403. The
response did not establish why the request was denied. No retry, alternate
headers, browser emulation, proxy, or other access-control workaround was
attempted. The direct live check therefore did not establish a supported
machine-readable endpoint or its request policy.

## Capability and scope

No `builtin` source is registered. Discovery, job detail, salary, remote
metadata, and application redirect capabilities are all undeclared and
unsupported by this integration. The public listing page observed through web
indexing is not used as a substitute for an official API or feed.

Re-evaluate only after Built In publishes first-party documentation for an
unauthenticated public jobs API/feed, including its supported access method
and applicable request limits. Do not retry the denied direct request using
session state or techniques intended to evade access controls.

## Evidence

- Requirement: [MJ-REQ-017.S09 / issue #310](https://github.com/MulattoTech/MJobs/issues/310)
- First-party feed direction: [Built In standard job-sync feed instructions](https://knowledgebase.builtin.com/s/article/Setting-up-your-job-sync-with-Built-In-s-standard-feed-options)
- Public listings observed: [Built In jobs](https://builtin.com/jobs)
- Live check: one read-only unauthenticated GET of `https://builtin.com/robots.txt`; HTTP 403; no retries.
