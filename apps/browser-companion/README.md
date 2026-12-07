# MJobs Browser Companion (MV3 preview)

This separately built Chrome/Edge extension captures a bounded job listing only after the user presses **Capture current page**. It reads a page's `JobPosting` JSON-LD and, when that is absent, text the user selected. It displays fields for review, checks for a unique exact title/company match in saved MJobs jobs, and can save a reviewed capture through `POST /jobs/manual`. The manual capture API stores the page as user-entered, unverified source data and does not fetch the employer URL. After the user loads and reviews a selected profile's contact values, the companion can fill individually selected, blank standard contact fields on the active page.

The local connection is limited to `http://localhost` or `http://127.0.0.1`. On **Connect**, the browser asks for the chosen local host permission. The extension stores the backend origin and selected profile ID; it stores no API token, profile contact values, captured page text, documents, cookies, or employer credentials. Contact details are requested only when the user presses **Load profile contact details**, reduced to an allowlist in memory, and displayed for editing and per-field selection before use. A pending capture retry uses only a temporary page-data fingerprint and request key in browser session storage. The companion reads only counts from the profile document library. Page text and URLs are untrusted and reviewed before a save; secret-like URL query keys and path values and fragments are removed before sending a page URL to MJobs.

## Build, test, and package

From the repository root:

```powershell
npm --prefix apps/browser-companion test
npm --prefix apps/browser-companion run build
& 'C:\Tools\Dev\MJobs\.venv\Scripts\python.exe' 'apps/browser-companion/package.py'
```

The build creates `apps/browser-companion/dist/`, an unpacked extension containing only the runtime manifest and assets. Packaging creates `dist/mjobs-browser-companion.zip`. No dependency install or web app build is needed.

## Local install and update

1. Run the build command above.
2. In Chrome, open `chrome://extensions`; in Edge, open `edge://extensions`.
3. Turn on **Developer mode**, choose **Load unpacked**, and select `apps/browser-companion/dist`.
4. Pin the MJobs Browser Companion toolbar action. Click it on each page you want to capture or assist with to grant temporary active-tab access; then press **Capture current page** in the panel. Connect to the local MJobs API and select a profile only when you want to use those features.
5. For assisted contact fill, press **Load profile contact details**, review the values, select the fields you want, then press **Fill selected blank fields on this page**. The companion uses standard `autocomplete` tokens and associated accessible labels. It fills blank text, email, and telephone contact inputs only; it skips sensitive/legal prompts and unsupported controls, and never overwrites a value.
6. To update, rebuild in place and click **Reload** on the extension card. The browser does not auto-update this local unpacked install.

## Permissions

- `sidePanel`: host the companion UI in the browser's side panel.
- `activeTab`: temporary access to the active page after the user opens the extension.
- `scripting`: run the bounded capture function only after **Capture current page**, or fill selected blank contact fields only after **Fill selected blank fields on this page**.
- `storage`: remember the user's loopback API origin and selected profile ID.
- Optional `http://localhost/*` and `http://127.0.0.1/*` host access: requested only after the user presses **Connect**. It is used for explicit requests to the local MJobs API.

## Scope and safety boundary

This is a user-directed capture and contact-assist slice. It does not read the full page body, run scheduled scans, follow page links, answer application questions, upload documents, prepare applications, click employer controls, or submit applications. It fills only fields the user selects and only when the page advertises a supported standard contact `autocomplete` token and its accessible field context is not sensitive or legally significant. It creates no MJobs application attempt and never calls a form submission method or clicks employer controls. A page can react to field events and save entered values immediately, just as it can with typed input, so the user must trust the destination and review the page before continuing through MJobs' guarded workflow. A unique existing MJobs job is displayed as a match; ambiguous exact matches block saving so the extension cannot silently create a duplicate.

## Contact review and page freshness

Changing the backend or selected profile clears contact values and selections. Contact responses must match the selected profile and the current connection/review revision; stale results are discarded. A fill action rechecks that scope after each asynchronous browser step. It probes the top-level page without contact data, confirms the active tab is still the same, then targets the exact returned document ID in the isolated extension world. The injected function checks the page URL and visibility before changing any input. Chrome [documents documentId and documentIds support from version 106](https://developer.chrome.com/docs/extensions/reference/api/scripting#type-InjectionTarget), below this extension's version 114 minimum. No extra browser permissions are added.

Inputs need a supported standard contact token and a real associated label or ARIA label. Existing values, disabled/read-only/invisible inputs, unsupported controls, unlabeled fields, oversized prompt contexts, and recognized sensitive/legal or third-party-contact prompts are skipped. Unknown custom widgets remain manual.

Canonical lookup results are also tied to the capture, backend, and profile revision. Editing or replacing a capture, reconnecting, or changing the profile invalidates the prior lookup. Capture save retains the reviewed payload and destination across its hash/session-storage awaits; a changed scope cancels the pending write before the POST. Retry fingerprints include the backend origin.

## Qualification scope

The Node tests cover delayed profile responses, reconnects, profile changes during tab lookup, page navigation, active-tab changes, and sensitive or ambiguous field contexts. The Chromium browser fixture exercises the actual side-panel DOM and native input setters with synthetic profiles and an owned form; its extension permission APIs are explicitly mocked. It proves selected-only values, no form submit or external request in the fixture, and no contact persistence. Live Chrome/Edge unpacked-install permissions and real employer pages remain separate NOT_RUN checks; these automated checks do not promote canonical acceptance.
