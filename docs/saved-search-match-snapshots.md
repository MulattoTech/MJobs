# Captured results for one saved search

## Recovery scope

Two saved searches can select the same canonical job and use different scoring
profiles. The existing `job_matches` identity contains the career profile and
profile version but no saved-search identity. This increment supplies independent,
durable result batches for that overlap. It adds an internal persistence and read
primitive, two tables and a versioned migration.

The manual single-search rescore feature remains partial. No endpoint, worker,
selector, Jobs consumer, explanation consumer or user action calls this primitive
yet. Existing endpoints and global `job_matches` semantics remain unchanged.
A completed captured batch is not a completed rescore operation.

The governing overlap is
[MJ-REF-038 / #408](https://github.com/MulattoTech/MJobs/issues/408), especially
search-specific scoring configuration and explainable attribution.
The requirement index already records that issue as PASS and the issue is closed;
this prerequisite does not reopen it or claim completion again.
It also supports [matching_ai.md](spec/areas/matching_ai.md) sections 112–114 and
117 (MJ-REQ-112, MJ-REQ-113, MJ-REQ-114 and MJ-REQ-117). Their broader PARTIAL
status is unchanged.

The historical manual endpoint at `9bed8384703e7a9b1b6365f12ea9a61566a48dc2`
and selected-worker lead at `291acadea2b7a8201791a6e5c485ac729d1124fe`
establish the intended single-search action. Their implementation is not
replayed: current approval, admission, membership and result contracts differ.

## Identity and input contract

The internal module is `services.matching.saved_search_results`.

| Function | Contract |
|---|---|
| `capture_context(store, profile_id, search_profile_id)` | Capture one current, owned, nondeleted saved-search context in a consistent read snapshot. Disabled saved views are allowed. |
| `job_input_sha256(job)` | Identify the complete persisted canonical-job row supplied to the current deterministic scorer. |
| `persist_captured_results(...)` | Atomically publish one trusted caller's completed batch after rechecking its captured inputs. |
| `read_latest_captured_results(...)` | Return only the latest batch whose captured context and included job rows still match. Return `None` when no batch exists. |

A context binds the career profile ID and version, a digest of the existing
durable profile projection, the saved-search ID, a digest of all saved criteria
and the sorted source-ID set, and the resolved scoring-profile ID, version and
digest. The profile projection sorts fact and answer identities, so database
query order cannot change the digest. Saved Jobs facets, including query, score
floor and visibility preferences, are persisted inside `criteria.job_filters`
and are included in that full criteria digest. Criteria are included
conservatively; this can invalidate a capture even when an edited criterion did
not affect an individual job's score. Display name, scheduling enablement and
row timestamps are not part of that digest.

The configured scoring profile is validated by the current shared resolver.
No new role taxonomy, dimension whitelist or score formula is introduced.
Missing scoring configuration preserves the caller's existing legacy-scoring
choice. Explicit zero weights, custom dimensions and neutral UNKNOWN
contributions retain the current scorer's behavior.

A batch contains at most 10,000 distinct job IDs, each at most 128 characters,
with an input digest, finite score from 0 through 100, missing-evidence strings
and JSON components. Scores exclude booleans, NaN and infinity. Results are
sorted by job ID before hashing; JSON must contain finite values, string keys
and bounded nesting. Encoded result content is limited to 16 MiB.

The request token is bounded to 64 characters and is unique within the career
profile. Its deterministic snapshot ID binds that profile and request token.
Reusing the token for another saved search or different context, evaluation
time or output fails with `SEARCH_MATCH_REQUEST_CONFLICT`.
Each result has a separate deterministic identity from its snapshot and job.
A receipt includes the original context, evaluation time, durable sequence,
result count and complete batch digest. The digest identifies the captured
payload; it is not proof of scorer correctness, complete membership or an
independently authenticated record.

## Transaction and replay behavior

Publication acquires the career-profile row, owned saved-search row and included
canonical-job rows in that order. Job locks use sorted IDs. SQLite writers use
the existing `BEGIN IMMEDIATE` pattern; PostgreSQL writers use row locks.
Profile/search edits, deletion and overlapping delivery therefore serialize
with the relevant current write paths. Every included job's current row digest
must match its supplied digest before publication.

A new request rechecks current profile approval and saved-search/scoring inputs
under those locks. Any drift rejects the whole batch. It never reloads historical
approved facts to make a stale request succeed. The snapshot and every result
are inserted in one transaction; failure after some child inserts rolls them
all back.

The caller supplies an aware `evaluated_at` instant from a trusted server clock
at evaluation, not arbitrary client input or the later publication time.
For a new request, that instant must be strictly newer than the latest batch for
the same profile/search. A later-finishing older evaluation cannot become
latest merely by completing last. Equal instants are rejected for a distinct
request. The durable sequence is allocated while the profile/search locks are
held, and unique constraints enforce request and sequence identity.

Exact replay returns the original verified receipt before checking whether
current profile, criteria or job inputs changed. It does not write, advance the
sequence or make that historical result current. Ownership, search existence
and deletion fences are checked before replay. An original request cannot replay
after its search is deleted or tombstoned.

Current readback uses one `Store.read_snapshot` with the same row order and
shared PostgreSQL locks. It verifies parent and child identities, context and
payload digests, result count and current captured inputs. It examines only the
latest sequence. A stale latest batch raises an error; the reader never falls
back to an older batch that happens to match. A completed zero-result batch has
a receipt with an empty list and remains distinct from `None`.

PostgreSQL's repeatable-read snapshot may report serialization failure when a
concurrent edit conflicts with a shared lock. Such errors propagate without a
current-result claim or an automatic retry inside this primitive.

## Deletion and migration

Search and job identities in the new history tables are retained strings, so
this data cannot block existing search deletion or later job removal. Deleted
or tombstoned searches have no capture/current-read/replay access. A missing or
changed included job makes current readback stale. Profile deletion cascades
the new private history through database foreign keys.

Migration `20261210ss01` extends the existing single `20261117lv01` head.
`c4f08e16a2d9` is an ancestor through `20261008ip01`; this increment adds one
successor revision and does not merge migration histories. Deployment must use
the existing versioned migration process. `Store.migrate` creates fixture metadata and is not deployment evidence.
The new downgrade succeeds only while both new tables are empty; it refuses to
discard populated history.

## Required consumer integration

Before enabling a single-search rescore action, the following remain necessary:

- Define and capture complete candidate membership from current source lineage,
  full search criteria and Jobs visibility/date policies. Specify pre-score
  selection independently of an old score floor so rescoring can admit newly
  qualifying jobs.
- Route all selected-search writers through one isolated contract. Connect
  selected Jobs score filtering/sorting and match explanations to the same
  snapshot, with explicit stale-result behavior. Existing consumers still read
  the global match rows.
- Share admission and replay between profile-wide and selected rescores while
  preserving PREPARE exclusion, original-request identity and search deletion
  fencing. Keep the existing profile-wide latest-approval behavior.
- Add worker attempt/cancellation fencing and atomic operation finalization.
  This primitive has no operation-attempt fence and does not atomically mark an
  operation terminal. Its completed-batch transaction alone is insufficient for
  safe worker integration.
- Establish selected-action audit/discovery side-effect policy and idempotence,
  operation readback, UI action/retry behavior and applicable private-data
  retention/export handling.

The storage primitive verifies only the captured inputs it is given. New jobs,
source-lineage changes, visibility/blacklist events and advancing date windows
can change complete view membership without changing an included canonical-job
row. A successful current read must therefore be described as a validated
captured batch, never proof that it is the complete current saved view.

Integration fixtures compute two different scores for the same job through the
existing `build_explanation` and `compose_selected_search_match`, persist and
read both attributions, and compare every non-result table before and after.
Additional controls cover stale approvals/criteria/jobs, reverse completion,
replay, rollback after a child insert, deletion, malformed batches, corruption
readback and the migration's identity constraints and downgrade guard.
