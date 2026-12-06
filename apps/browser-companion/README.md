# MJobs Browser Companion (MV3 preview)

This separately built Chrome/Edge extension captures a bounded job listing only after the user presses **Capture current page**. It reads a page's `JobPosting` JSON-LD and, when that is absent, text the user selected. It displays fields for review, checks for a unique exact title/company match in saved MJobs jobs, and can save a reviewed capture through `POST /jobs/manual`. The manual capture API stores the page as user-entered, unverified source data and does not fetch the employer URL.

The local connection is limited to `http://localhost` or `http://127.0.0.1`. On **Connect**, the browser asks for the chosen local host permission. The extension stores the backend origin and selected profile ID; it stores no API token, captured page text, documents, cookies, or employer credentials. A pending retry uses only a temporary page-data fingerprint and request key in browser session storage. It reads only counts from the profile document library. Page text and URLs are untrusted and are reviewed before a save; secret-like URL query keys and fragments are removed before sending a page URL to MJobs.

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
4. Pin the MJobs Browser Companion toolbar action. Click it on each page you want to capture to grant temporary active-tab access; then press **Capture current page** in the panel. Connect to the local MJobs API and select a profile only when you want to use those features.
5. To update, rebuild in place and click **Reload** on the extension card. The browser does not auto-update this local unpacked install.

## Permissions

- `sidePanel`: host the companion UI in the browser's side panel.
- `activeTab`: temporary access to the active page after the user opens the extension.
- `scripting`: run the bounded capture function only after the user presses **Capture current page**.
- `storage`: remember the user's loopback API origin and selected profile ID.
- Optional `http://localhost/*` and `http://127.0.0.1/*` host access: requested only after the user presses **Connect**. It is used for explicit requests to the local MJobs API.

## Scope and safety boundary

This is a capture and MJobs-context slice. **It does not fill employer forms or submit applications.** It also does not read the full page body, run scheduled scans, follow page links, answer sensitive questions, or prepare an application. A unique existing MJobs job is displayed as a match; ambiguous exact matches block saving so the extension cannot silently create a duplicate. Employer-form assistance remains a separate guarded follow-up.
