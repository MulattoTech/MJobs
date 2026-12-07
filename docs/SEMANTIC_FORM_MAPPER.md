# Shared semantic form mapper

The Python application-form analyzer and the browser-side mapping helper use `contracts/semantic_field_taxonomy.v1.json`. This is a metadata classification contract. The browser helper does not collect DOM values, persist a cache, fill controls, or submit a form.

## Context comes before a field match

The contract contains the credential input types and credential/sensitive text patterns used by both implementations. They inspect labels, names, IDs, placeholders, ARIA labels, nearby text, headings, legends, and option labels. Option values are not used. Explicit unsafe, ambiguous, credential, or unknown context cannot produce a standard match. A sensitive context may retain an unambiguous sensitive taxonomy entry, which still requires online human review and is never eligible for offline values.

Both implementations normalize metadata and aliases with NFKD decomposition, removal of U+0300–U+036F combining marks, lowercase ASCII word boundaries, and whitespace separation. This also exposes credential or sensitive words in identifiers such as `first_name_password`.

Alias precedence depends on the text span. A shorter alias contained in one longer phrase is suppressed: `address` inside `email address` means email. Distinct concepts remain ambiguous regardless of their length: `Current title and email` has no match. The complete `authorized to work in this country` phrase is an explicit work-authorization alias; a separate country-of-residence question remains a separate concept.

## Offline cache helper

`resolveOfflineCachedFields` accepts only explicit opt-in, a matching contract/version, verified fresh entries, and taxonomy fields allowed offline. Existing entry, age, character, and serialized-byte limits still apply. Conflicting duplicate IDs are excluded. Credential, authorization, sponsorship, document, and other sensitive fields are not returned.

The cache helper does not bind an arbitrary cache to a person or authorize a write. A future consumer must keep its cache scoped to the current profile, re-analyze the current control snapshot, and require the matching control to remain offline-eligible before offering any value. This change does not implement that consumer, extension packaging, cache persistence, or real-provider filling.

## Review evidence

The repair adds matching Python and TypeScript regressions for independent aliases, password fields, disability/citizenship context, identifier words, explicit uncertainty, and contained-phrase positives. The original public-head tests reproduced standard offline-eligible matches for unsafe contexts before the repair. Local form-analysis/review/adapter checks and browser-helper unit checks support this library contract; canonical acceptance and hosted publication gates remain separate.
