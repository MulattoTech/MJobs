# MJ-REQ-004 — Merged RQ timeout evidence

Canonical status `PARTIAL`. This receipt covers the two owned Linux fixture cases from [PR #1026](https://github.com/MulattoTech/MJobs/pull/1026). [Issue #5](https://github.com/MulattoTech/MJobs/issues/5) · [working spec](../spec/areas/governance_safety.md#4-bound-external-operations).

## Protected integration and tested identity

- The reviewed PR head was `c154e5a451e575aca7c56f2fb8db206bd61b387b`. Hosted shard 4 explicitly checked out the proposed merge `d68ae1abbf0beafffe243eaa205b005c009e45d3`, whose ordered parents were prior protected `main` `96434b410a592a435c8380b79ef7bb1a6520a655` and the PR head. [Shard 4 job](https://github.com/MulattoTech/MJobs/actions/runs/47566009438/job/145817792588).
- GitHub records the merged squash as `518060e21cf6dd0753ca8d9406f22b3d91eb4f76`, with the prior protected head as its only parent. The reviewed PR head, tested proposed merge, and protected squash all have tree `22d7728a4e13b8b7dde0cfc3c33f841aafaefb2f`. The tree identity ties the scoped pre-merge execution to the integrated source. [Protected squash](https://github.com/MulattoTech/MJobs/commit/518060e21cf6dd0753ca8d9406f22b3d91eb4f76).
- The [earlier scoped evidence](2026-12-05-protected-main-scoped-acceptance-96434b41.md) retains its original `96434b41` baseline and evidence. Its MJ-REQ-008 natural-maintenance and dispatcher-interruption results cover different scenarios.

## Hosted execution and review

The Integration workflow ran `python -m tools.ci.run_shard --suite integration --index "$SHARD" --count "$SHARD_COUNT"` with eight shards. Validation 01 independently confirmed the exact checkout and both passing named rows in shard 4 of run `47566009438`. It verified the SHA-256 of the ZIP containing `integration-4.xml` as `f61244f9a36420ad8afbe525a463f5d529254c03efa5b86681d8b3afbf512b33`. All five protected gates passed. Across the eight verified archives, the validator counted 3,418 passes, 53 skips and 2,398 passing subtests, with zero failures or errors. [Validation 01](ao://sessions/mjobs/mjobs-3) · [Shard 4 JUnit archive](https://github.com/MulattoTech/MJobs/actions/runs/47566009438/artifacts/15952301888).

| Hosted case in `tests/integration/test_rq_workhorse_recovery.py::RqWorkhorseRecoveryTests` | Observed result |
| --- | --- |
| `test_frozen_mock_browser_timeout_reaps_captured_descendants` | RQ reported `JobTimeoutException` at 30.042 seconds after job start and reached `finished`. SQL reached `DEAD_LETTERED` after one attempt. |
| `test_frozen_workhorse_timeout_reaps_captured_browser_descendants` | The horse was still stopped 31.025 seconds after job start, and the held HTTP response completed after the freeze. The fixture first observed the original horse exit 90.731 seconds from prelaunch. Fresh RQ reached `failed` 90.051 seconds after job start, with the owned worker's kill-log match and unexpected-termination marker. SQL `BLOCKED` was diagnostic. |

Each receipt tracked ten distinct original process identities. Only the worker parent remained alive before fixture teardown, and the hosted container-stop step succeeded.

The reviewer reconciliation attributed a static local `APPROVE` on `c154e5a451e575aca7c56f2fb8db206bd61b387b` to independent Codex run `59195d6a-5123-4679-ad67-baf4cf4b854f`. Policy blocked formal submission, so that run recorded no GitHub approval. The separate Antigravity run had no recorded verdict. The reconciler verified the cached shard 4 archive and both case results, and confirmed that the unit test covers delayed Redis readback after observed horse exit. [Reviewer reconciliation](ao://sessions/mjobs/mjobs-23) · [Merged implementation evidence](2026-11-13-rq-browser-timeout-ef18.json).

## Limits

- The hosted run did not directly observe monitor start or sample the brief runnable transition. First observed exit and RQ failure are distinct observations with separate clock origins. Cleanup evidence applies to the captured original identities through the pre-teardown check. Later or uncaptured descendants remain outside the observed scope.
- Deployed or live ATS behavior, real application submission, and the full MJ-REQ-004 external-operation contract were `NOT_RUN` for this receipt. The receipt attributes the result to the verified pre-merge execution. Fresh product execution on the evidence refresh was `NOT_RUN`.
