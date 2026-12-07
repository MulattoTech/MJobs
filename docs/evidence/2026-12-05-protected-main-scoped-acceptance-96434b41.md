# Scoped acceptance evidence on protected main

Tested source `96434b410a592a435c8380b79ef7bb1a6520a655`. GitHub identifies this SHA as protected `main` and the head of the [hosted integration push run](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/attempts/1). The validators matched the hosted archive digests before inspecting the named JUnit rows. Local results below come from the validators' exact-source execution receipts. Real external application submission stayed disabled. Submission assertions used owned loopback fixtures.

## MJ-REQ-000 — Highest-priority directives

Canonical status `PARTIAL`. [Issue #1](https://github.com/MulattoTech/MJobs/issues/1) · [working spec](../spec/areas/governance_safety.md#0-highest-priority-directives) · [validator mjobs-14](ao://sessions/mjobs/mjobs-14).

- **Policy and truthful inputs — scoped PASS.** `python -B -m unittest discover -s tests/unit -p FILE` ran `test_safety_policy.py` (17), `test_resume_tailoring_facts.py` (2), `test_manual_auth_deadline.py` (5), and `test_sensitive_answer_policy.py` (7). All 31 passed with zero skips. These exercise verified facts and unknowns, answer review, challenge stops and timeouts, and policy decisions for match, quality, confidence, duplicates and caps. Orchestrator transcript entries 60 and 67 index the receipt.
- **Source-specific preflight — scoped PASS.** Five selected cases passed with 14 subtests and zero skips in 6.04 s in `FIXTURE` mode with external submission disabled. The cases exercise default-off, missing intent, barriers, cap checks, revocation during a probe, and blocked or invalid preflight responses. The local JUnit SHA-256 is `8bca533ff61a9b982e84ca645ec51471706170e269cf3ea23d52fcc46166f79b`. See entries 179–188.
- **Explicit source denial and revocation timing — supplemental SQLite observation.** With sockets blocked, `source_allowed=False` stopped before resolver, claim, consent consumption or submit. Revoking capability during the mocked probe invalidated the result before claim or consent. Removing `APPLICATION_REDIRECT` before the call while an older `source_allowed=True` receipt remained caused aggregator classification and one mocked resolver call under an injected admission-only policy. Its `BLOCKED` response left claim, consent consumption and submit at zero. The stale-allow revocation contract and the outcome with `UNRESOLVED` are unverified. See entries 185 and 188.
- **Configured caps and duplicate prevention — scoped PASS.** Hosted JUnit contains 22 selected passing rows, with zero failures, errors or skips among them. The ten cap rows cover both SQLite and PostgreSQL, zero limits, durable rolling and company counters, hourly-cap admission serialization, explicit internal override and external-off preservation. Ten route rows cover both stores, one owned mock POST in the same-route race, explicit reviewed retry, and receipt and replay behavior. Two relational rows (one per store) reject a duplicate job/profile pair under distinct application IDs. Daily and company concurrency and exact rolling cutoffs were `NOT_RUN` in this slice. See entries 149, 151, 153, 157 and 164.
- **Owned mock intervention and recovery — scoped PASS.** Three local selectors passed with zero skips in 11.25 s. CAPTCHA stopped for intervention and expired login stopped with no submit. A separate manual sign-in case reopened the Chromium profile and SQLite, retained auth state and reached `CONFIRMED` after explicit rerun with one owned mock submission. The local JUnit SHA-256 is `3ac6cc99dfa9d7f38526ee56622cafa0c54a0d50b6a3d97f15cad15cd9866461`. Hosted shard 1 independently contains the auth reopen/resume row once, passing in 4.994 s. [Direct local execution receipt, transcript entry 109](ao://sessions/mjobs/mjobs-14) · [Hosted auth row](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/artifacts/15941290613).

Local selectors used `python -B -m pytest -q --tb=short -p no:cacheprovider --junitxml <temporary-receipt>` with the following test node IDs.

```text
tests/integration/test_submission_route_preflight.py::SubmissionRoutePreflightTests::test_default_off_missing_intent_barriers_and_caps_never_probe
tests/integration/test_submission_route_preflight.py::SubmissionRoutePreflightTests::test_revoked_integrated_board_capability_invalidates_the_probe
tests/integration/test_submission_route_preflight.py::SubmissionRoutePreflightTests::test_revoked_tenant_evidence_during_probe_invalidates_result
tests/integration/test_submission_route_preflight.py::SubmissionRoutePreflightTests::test_blocked_and_invalid_probe_results_fail_closed_without_private_output
tests/integration/test_live_submission_intent_admission.py::LiveSubmissionIntentAdmissionTests::test_default_off_and_intervention_barriers_do_not_consume_intent
tests/browser/test_mock_application.py::MockApplicationTests::test_captcha_requires_intervention
tests/browser/test_mock_application.py::MockApplicationTests::test_expired_mock_login_is_auth_required_not_a_challenge_and_never_submits
tests/integration/test_application_pipeline.py::ApplicationPipelineTests::test_auth_required_survives_restart_and_resumes_after_manual_mock_login
```

**Remaining `NOT_RUN`.** Same-challenge CAPTCHA manual completion and resume, native operator-window lifecycle, live provider or employer flows, and full supported-system truth, source-policy and browser coverage. The hosted shard 1 case `test_mounted_sign_in_passes_original_admission_to_isolated_host` was skipped.

## MJ-REQ-008 — Save implementation progress

Canonical status `PARTIAL`. [Issue #9](https://github.com/MulattoTech/MJobs/issues/9) · [working spec](../spec/areas/governance_safety.md#8-save-implementation-progress) · [validator mjobs-13](ao://sessions/mjobs/mjobs-13).

- **Journal continuity — scoped PASS.** `python -B -m unittest discover -s tests/unit -p 'test_progress_journal*.py' -v` on Windows executed 43 cases in 7.497 s. There were 36 passes and seven POSIX skips. The terminal journal and interrupted child tests cover fresh sync/resume and no duplicate checkpoint effects. `python -B -m unittest -v` with `tests.unit.test_agent_context.AgentContextTests.test_implementation_state_cli_roundtrip_in_fresh_process_preserves_dirty_file` and `tests.unit.test_agent_context.AgentContextTests.test_recover_session_after_interruption` added two passes in 1.442 s. The fresh CLI process replay covers the checkpoint mechanism. See entries 67 and 70 and their execution receipts in the same turn.
- **Natural RQ maintenance and redelivery — scoped PASS.** `tests/integration/test_rq_workhorse_recovery.py::RqWorkhorseRecoveryTests::test_abandoned_execution_maintenance_redelivers_to_fresh_production_workhorse` appears once and passed in 151.784 s without failure, error or skip. The owned Linux worker/workhorse and loopback Redis 7.4.12 fixture covered live-owner exclusion, natural SQL and RQ expiry, `AbandonedJobError`, stable-ID replacement, two durable attempts, and no duplicate effects. Shard 0 checkout and JUnit evidence appears in entries 103–112. The XML SHA-256 is `40f90b251213fe45cc0382520a9021e97e27ecb021a56d7db3d4df1de6ebfb6f`. [Shard 0 job](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/job/145731921543).
- **Post-Redis-write dispatcher interruption — scoped PASS.** `tests/integration/test_fleet_t11_rq_recovery.py::FleetT11RqRecoveryTests::test_queued_rq_job_survives_dispatcher_interruption_after_redis_write` appears once and passed in 0.064 s without failure, error or skip. The owned fixture used a real RQ Redis write, an injected `RuntimeError`, reopened migrated SQLite with `QUEUED` and zero attempts, and same-ID recovery with zero extra dispatches or worker attempts. The hook ran inside the test dispatcher process. See entries 130–135. The XML SHA-256 is `d9dfea4419507cad84ab12f1ee15377dc0b86126e6f4e39997a5729c34231ad1`. [Shard 1 job](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/job/145731921592).

**Remaining `NOT_RUN`.** Actual Codex disconnect, physical host or power restart, fresh full-container and browser-process crash checks, an actual Redis service outage, dispatcher process termination, and the full six-interruption requirement. The worker-process claim is limited to the named RQ scenario. The seven Windows POSIX skips remain skips. PR #1026 is unmerged and the named RQ result concerns abandoned execution maintenance, a different case from browser timeout qualification.

## MJ-REQ-296 — Important failure rule

Canonical status `NOT_RUN`. [Issue #297](https://github.com/MulattoTech/MJobs/issues/297) · [working spec](../spec/areas/delivery_control.md#296-important-failure-rule) · [validator mjobs-15](ao://sessions/mjobs/mjobs-15).

- **Failure continuity — scoped PASS.** `python -B -m unittest discover -s tests/integration -p test_source_ats_failure_continuity.py -v` passed all three cases in 1.326 s with zero skips. The existing local runtime matched application dependency pins (Python 3.12.10, SQLite 3.49.1). The validator hashed the Windows CRLF working-tree bytes of `requirements.txt` (SHA-256 `6e062cf24ed3dd96e1aec559837f1e5ebd60bd6325536f34d1bd021a80678a8a`). The LF Git blob at the tested SHA has SHA-256 `e0ced93d82d962dd24ab2261b8e7565ed61459f6c178bda135660775b892c0eb`. Converting the blob's line endings to CRLF reproduces the validator's bytes. Orchestrator entries 172–177 contain the execution and report.
- The malformed JSON feed was tried once, then one advertised RSS fallback imported the primary job. The sibling source stayed enabled and imported its own job. SQLite reopen preserved the registry record and there were zero application rows. The sanitized `SOURCE_UNAVAILABLE` evidence stayed review-required after aging out of the quality window. Success on the current endpoint cleared the state. Retargeting preserved the source ID and old-endpoint observations could not clear a current failure.

**Remaining `NOT_RUN`.** Live provider, real ATS and browser compatibility, PostgreSQL execution, and the full API, public endpoint, HTML, structured data, underlying ATS and browser investigation sequence. PR #1025 is unmerged and provides no integrated evidence for this record.

## Hosted artifact references

The workflow invoked `python -m tools.ci.run_shard --suite integration --index "$SHARD" --count "$SHARD_COUNT"` with eight shards. The table records ZIP digests and the selected rows used above. Fixture receipts are referenced by sanitized identifiers and digests.

| JUnit member and artifact | Verified ZIP SHA-256 | Selected receipt |
| --- | --- | --- |
| `integration-0.xml` · [15939869660](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/artifacts/15939869660) | `184b50aa7721b7c09f6c2b85f75234b78168050855cf0f3218e1f47352e57941` | Natural RQ maintenance |
| `integration-1.xml` · [15941290613](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/artifacts/15941290613) | `8d08817e7a5f7d868a2b56503a0184510b06f187d9b6267f6e4a838b23f86631` | Redis-write interruption, auth reopen and five `RouteAttemptPostgreSQLTests` |
| `integration-3.xml` · [15941170475](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/artifacts/15941170475) | `013cd195b8dd901fcdf0744be5294c80d19d387d66883ecd3d00f01a19535edf` | Five `RouteAttemptConcurrencyTests` |
| `integration-4.xml` · [15940926784](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/artifacts/15940926784) | `6e15f1ceb4067a0cbe9e8df1f61c9263dab0657e07c296d5675463e1d696ebff` | Five each from `ConfiguredSubmissionLimitTests` and `ConfiguredSubmissionLimitPostgresTests` |
| `integration-7.xml` · [15940667322](https://github.com/MulattoTech/MJobs/actions/runs/47538725194/artifacts/15940667322) | `1a4366894fbdee56b03e2a41f12c27c4245ff9b98e837af8a8c58456c4a1cc07` | `test_duplicate_job_profile_is_rejected_for_distinct_application_ids` in both storage classes |

The repository's numbered runtime ledger covers MJ-REQ-292. This dated evidence record is pending independent review, with canonical status decisions reserved for the integration coordinator.
