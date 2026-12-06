# Secret scan false-positive review (2026-12-06)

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
