# Secret scan false-positive reviews (2026-12-06)

The redacted secret-scan report for PR #964 run `47706369799` identified one
`linkedin-client-id` finding at line 24 of
`contracts/semantic_field_taxonomy.v1.json` in commit
`214bb9e0ffc8fbe3086070fd386fb54ee3ab9e68`. The report's candidate value is
redacted and is intentionally not reproduced here.

Review of that immutable commit shows the location is a static semantic-field
taxonomy record for the LinkedIn profile field, not a client credential or
runtime secret. The finding commit is not an ancestor of current `main` or PR
#964. The scanner searches all locally fetched Git refs and history, so this
historical finding can be reported while scanning the PR checkout.

Only the exact commit, path, rule, and line fingerprint is ignored in
`.gitleaksignore`. The scanner configuration, full-history scan, and all other
findings remain enabled. This disposition classifies this one scanner result;
it does not certify other findings or establish that the historical branch is
free of secrets.

## Finding from PR #964 run `47717270769`

The redacted report identified `generic-api-key` at line 45 of
`docs/evidence/2026-11-07-ref002-bounded-story-import.json` in commit
`4d58fc492c1b1593a20873da5fe180a1891285cf`. That line is the
`input_sha256` entry for `tests/integration/test_career_story_import_api.py`.
The reported value has SHA-256 format and independently matches the bytes of
that source file at the finding commit. It is a source integrity digest, not a
credential; the value is intentionally not reproduced here.

Only the corresponding exact commit, path, rule, and line fingerprint was
added to `.gitleaksignore`. The existing `--all` scan and all other findings
remain enabled. This review classifies this single finding only.

## Finding from PR #1122 run `47725400756`

The redacted report identified `generic-api-key` at line 45 of
`docs/evidence/2026-11-07-ref002-bounded-story-import.json` in commit
`fc322c6b3e5d8c694bb5502acb0a8b255e7acec8`. That line records the SHA-256
integrity digest for `tests/integration/test_career_story_import_api.py`.
The digest independently matches that source file's bytes at the finding
commit; it is not a credential and is intentionally not reproduced here. The
finding commit is not an ancestor of `origin/main`; the full-history scanner
can still encounter it through fetched Git refs.

Only this exact commit, path, rule, and line fingerprint was added to
`.gitleaksignore`. The scanner configuration and all other findings remain
enabled. This disposition classifies this one historical integrity digest
only.

## Duplicate finding from PR #1057 run `47722881860`

The redacted report identified `generic-api-key` at line 45 of
`docs/evidence/2026-11-07-ref002-bounded-story-import.json` in commit
`fc322c6b3e5d8c694bb5502acb0a8b255e7acec8`, reachable through an unrelated
fetched ref. The evidence maps `input_sha256` to
`tests/integration/test_career_story_import_api.py`; its recorded digest matches
that source file at the finding commit. The source blob is identical to the one
in commit `4d58fc492c1b1593a20873da5fe180a1891285cf`, whose corresponding
fingerprint was previously reviewed above. The digest value is intentionally
not reproduced here.

Only the exact commit, path, rule, and line fingerprint for this duplicate was
added to `.gitleaksignore`. The full-history scan and all other findings remain
enabled; this review classifies this single finding only.
