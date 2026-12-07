# Read-only Gmail verification assistance

This recovered MJ-REF-023 implementation provides an explicit scan in the selected application's review view. The user reviews the sender, receipt time, code and link destination, then chooses a copy action. Scanning and copying do not resume, submit, authenticate or change the application.

## Connection setup

The workspace owner supplies a Google OAuth client using the server environment variables `MJOBS_GMAIL_OAUTH_CLIENT_ID` and `MJOBS_GMAIL_OAUTH_CLIENT_SECRET`. The existing `MJOBS_CREDENTIAL_ENCRYPTION_KEY` protects the profile's refresh token with the credential vault. This feature does not change another provider's credentials or the workspace's encryption key.

Create an offline grant for this OAuth client with only `https://www.googleapis.com/auth/gmail.readonly`. Use the application's password input to save that profile's refresh token. Avoid shell command arguments, logs, source files and shared screenshots for credential values. An OAuth consent/callback wizard is not included in this slice; acquisition and Google application verification remain the workspace owner's setup work.

A refresh response must explicitly report exactly the read-only scope before any Gmail message is listed. A broader or missing scope is refused. The token is encrypted at rest and never returned to the browser. Disconnect always removes local ciphertext even if the encryption key has become unavailable; provider revocation is best effort and its observed result is displayed.

## Bounded, explicit operation

Each scan asks Gmail for at most 10 messages from the last day. It first requests only From, Subject and Date headers. Bodies are fetched only for plausible ATS senders or matching company domains. There are no message marking, moving, deletion or sending calls. Token refresh and explicit disconnect use Google's OAuth endpoints.

Message responses and MIME traversal have explicit size limits. Requests use HTTPX timeouts, and the scan checks its deadline before requests and while reading response chunks. Live network timing has not been qualified. Candidate codes contain 4–10 letters or digits and at least one digit; alphabetic-only words are deliberately not inferred as codes. HTTPS links are limited to recognized ATS or recorded company domains. Gmail's receipt timestamp takes precedence over a sender-supplied Date header. Candidates are suggestions and may require manual review.

Results remain transient in the scoped application view and are cleared on profile/application changes and disconnect. An old request or clipboard completion cannot populate a newly selected scope. The database audit contains only provider and scan/candidate counts; message bodies, headers, codes, links and tokens are not included.

## Verification and limitations

The automated suite uses owned temporary SQLite databases, an HTTPX mock transport and synthetic browser fixtures. It verifies profile isolation, exact permission checks, header-before-body requests, no mailbox writes, encrypted storage, no application continuation, minimal audits, stale-view suppression, explicit copying and credential-preserving migration behavior. A populated credential table refuses downgrade until the user disconnects its profiles.

No real mailbox, real OAuth credentials, employer portal or external submission was exercised. Test success is implementation evidence; formal requirement acceptance and required hosted checks remain separate.

## Provider contracts

- [Google OAuth offline access and refresh responses](https://developers.google.com/identity/protocols/oauth2/web-server#offline)
- [Gmail message listing](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/list)
- [Gmail header filtering and message retrieval](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get)
- [Gmail receipt timestamp semantics](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages)
