# Review a cover letter for an existing application

In **Applications**, open an existing application in `PREPARED`,
`DRY_RUN_COMPLETE`, or `REVIEW_REQUIRED` state, then choose **Load cover letter
review**. The readback binds the application to its owning profile, saved job,
current profile version, job fingerprint, and document revision.

1. Choose a style and length, then request a preview. The preview uses the current
   deterministic engine and shows the approved fact sources and job evidence.
2. Review the exact text and sources, tick the review acknowledgement, and choose
   **Approve this letter for a future revision**. This saves one immutable future
   cover-letter revision; it does not make that revision current.
3. Review the saved text, independently read from document history. Choose
   **Prepare application with this approved letter** to promote that exact
   document and its reviewed preview checksum. Preparation remains a separate
   deliberate action and regenerates the paired resume under the existing API
   contract. Earlier document revisions remain available.

Changing the style, length, profile, job, or application clears the local review
acknowledgement. A changed saved version or job fingerprint requires a fresh
readback and preview. No approval is sent automatically, and this UI never calls
the application-creation, dry-run, or submission endpoints.

After an interrupted response, **Check saved cover letter status** reads actual
application and document outcomes. It does not repeat an approval or preparation.
If the prior preparation already completed, the matching current revision is
confirmed from readback. A later deliberate preparation request also checks for
that completed outcome before sending anything.

An approved future revision that has become stale is held. The existing API does
not provide an overwrite or discard operation for that immutable revision; this
UI does not invent one. Invalid or ambiguous history, missing artifact hashes,
failed document validation, changed plain-text bytes, or a mismatched scope
disable preparation.

## Contract and recovery scope

This connects the existing application-scoped review and reprepare contract
introduced by [PR #844](https://github.com/MulattoTech/MJobs/pull/844). It does not
restore the archived job-level save endpoint or its implicit application creation.
The review uses `/profiles/{profile_id}/applications/{application_id}/cover-letter-reviews`;
the separate preparation uses that application's `/reprepare` route with both
`reviewed_cover_letter_document_id` and `reviewed_cover_letter_sha256`.

The primary source requirement is [MJ-REQ-100 / #101](https://github.com/MulattoTech/MJobs/issues/101),
with immutable document history from MJ-REQ-094 in
`docs/spec/areas/career_profile_documents.md`. This connected UI is a narrow
implementation slice. It does not change formal acceptance, claim the full
MJ-REQ-292 campaign, or prove any real or mock ATS upload or submission.

Focused validation lives in `application-cover-letter-review.test.tsx` and
`tests/browser/test_application_cover_letter_review.py`. The browser cases use
the real mounted application with a disposable SQLite store and locally generated
documents; every external request and unrelated mutation is refused by the fixture.
