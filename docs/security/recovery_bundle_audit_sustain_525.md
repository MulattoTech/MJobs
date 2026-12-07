# Recovery bundle and archive-reference audit — issue #525

## Disposition and scope

**PARTIAL — not security-ready certification and not issue closure.**
Audit date: 2026-10-26 UTC (2026-10-25 local). Source baseline:
`3dde716311194f6f1fa9c892816818796d7652b2`.
Exclusive change: this document. Production, scanner policy, ignore fingerprints,
Git history, public refs and private recovery copies were not modified.

The [full issue and owner receipt](https://github.com/MulattoTech/MJobs/issues/525#issuecomment-6111632253)
report that two bundles were privately uploaded, downloaded and SHA-256 verified
before retiring the public historical release and twelve recovery/archive tags.
The reported scan covered 2,790 commits and classified 67 candidates as metadata,
Git IDs or explicit test mocks. These are **historical owner attestations**, not
new recovery verification performed by this audit. No private location, manifest,
candidate value, screenshot or credential is reproduced here.

## Threat boundary and current observations

An anonymous downloader could have retained previously public bundles, tags,
issue attachments or screenshots. Removing discovery pointers does not revoke
credentials or recall downloaded data. A currently advertised ref inventory is
not an inventory of all reachable Git objects, caches, forks or retained clones.

| Surface | Observation / evidence | Coverage limitation |
| --- | --- | --- |
| GitHub releases | Paginated REST `repos/MulattoTech/MJobs/releases` returned zero entries on the audit date. | No binary download or inspection; does not establish erasure from caches. |
| Historical archive tags | REST `git/matching-refs/tags/archive/mjobs/20261010/` returned zero entries. | Only the named prefix; no mass deletion performed. |
| Historical recovery tag | REST `git/matching-refs/tags/mjobs-history-backup-20261010` returned zero entries. | Does not assess semantic product tags or unreachable objects. |
| Private recovery | Owner receipt above and [maintainer status](../maintainers/MODERNIZATION_STATUS.md). | Private bundles/manifests unavailable to this audit; no present-day integrity/restore claim. |
| Scanner wrapper | [secret_scan.py](../../tools/ci/secret_scan.py) pins download digest, limits download/member size, extracts only a regular `gitleaks` member, and invokes `git --log-opts=--all --redact`. | Local refs only; cannot recover retired remote objects absent from checkout. No detector execution here. |
| Public CI | [workflow](../../.github/workflows/secret-scan.yml) uses read-only permission, pinned actions, full-depth checkout and a failure-only report artifact retained three days. | Checkout full depth does not demonstrate possession of all retired/private refs. Redaction is delegated to Gitleaks, not independently checked by the wrapper. |
| Ignore policy | Exact fingerprint input is `.gitleaksignore`; [scanner configuration](../../.github/secret-scanner.json) pins version/archive/SHA-256. | Prior classifications were not individually re-adjudicated; this audit adds no exceptions. |
| Broader content | Issue #525, SECURITY.md, maintainer status, scanner/config/workflow reviewed. | Entire history, all issues/comments, evidence, screenshots and licensing provenance are **NOT_RUN**. No comprehensive PII or copyright clearance. |

The optional `git ls-remote` probe failed with a local Windows Schannel credential
error; the successful REST probes above are the visibility evidence instead.
No credential repair or global configuration change was attempted.

## Repeatable, synthetic regression evidence

This probe tests the real wrapper with synthetic archive bytes and mocked I/O.
It never downloads a scanner, executes the dummy executable, scans real secrets,
reads a private bundle, or publishes an artifact. The digest rejection case must
stop before process invocation; a rejected scanner result must remain nonzero.
The command assertions pin full-ref traversal, redaction and the exact ignore
input. They **do not prove Gitleaks actually redacts every sensitive field**.

Save this block to a temporary file outside the checkout and execute from the
repository root with its path added to `PYTHONPATH` (the repository root, not the
temporary directory). Expected: three tests, including two subprocess outcomes.

```python
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from tools.ci import secret_scan as scanner


class RecoveryScannerContract(unittest.TestCase):
    def test_checksum_mismatch_never_invokes_scanner(self):
        self.exercise(bad_digest=True)

    def test_success_and_failure_preserve_redacted_command(self):
        for returncode in (0, 1):
            with self.subTest(returncode=returncode):
                self.exercise(returncode=returncode)

    def test_nonregular_member_never_invokes_scanner(self):
        self.exercise(nonregular=True)

    def exercise(self, bad_digest=False, returncode=0, nonregular=False):
        archive = io.BytesIO()
        with tarfile.open(fileobj=archive, mode='w:gz') as package:
            member = tarfile.TarInfo('gitleaks')
            data = b'synthetic executable placeholder; never executed'
            if nonregular:
                member.type = tarfile.SYMTYPE
                member.linkname = 'outside'
                package.addfile(member)
            else:
                member.size = len(data)
                package.addfile(member, io.BytesIO(data))
        payload = archive.getvalue()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.github').mkdir()
            digest = '0' * 64 if bad_digest else hashlib.sha256(payload).hexdigest()
            (root / '.github/secret-scanner.json').write_text(json.dumps({
                'version': '0.0.0', 'archive': 'synthetic.tar.gz', 'sha256': digest
            }), encoding='utf-8')
            with patch.object(scanner, 'ROOT', root), \
                 patch.object(scanner.platform, 'system', return_value='Linux'), \
                 patch.object(scanner.platform, 'machine', return_value='x86_64'), \
                 patch.object(scanner, 'urlopen', return_value=io.BytesIO(payload)), \
                 patch.object(scanner.subprocess, 'run') as run:
                run.return_value.returncode = returncode
                if bad_digest or nonregular:
                    with self.assertRaises(RuntimeError):
                        scanner.main()
                    run.assert_not_called()
                    return
                self.assertEqual(scanner.main(), returncode)
                args = run.call_args.args[0]
                self.assertEqual(args[1:3], ['git', str(root)])
                self.assertIn('--log-opts=--all', args)
                self.assertIn('--redact', args)
                self.assertEqual(args[args.index('--report-path') + 1],
                                 str(root / 'outputs/ci/secret-scan-redacted.json'))
                self.assertEqual(args[args.index('--gitleaks-ignore-path') + 1],
                                 str(root / '.gitleaksignore'))
                self.assertEqual(run.call_args.kwargs['timeout'], 600)
                self.assertFalse((root / 'outputs/ci/secret-scan-redacted.json').exists())


if __name__ == '__main__':
    unittest.main()
```

## Visibility/remediation plan — proposed, owner decision outstanding

1. Preserve the existing private copies and manifests. Owner should privately
   reconfirm hashes, ref manifest completeness, custody/access restrictions and
   a safe offline restore of valuable unmerged work. Publish only a sanitized
   completion receipt, never storage paths or recovery data.
2. Inventory the remaining content surfaces privately: complete archive object
   graph, current history, issues/comments/attachments, evidence, release metadata,
   screenshots and licensing provenance. Record reviewed ranges, exclusions,
   reviewer and timestamps. Pattern scans alone do not cover these surfaces.
3. For a real exposed credential, privately notify the owner and revoke/rotate
   first through the provider. Preserve restricted forensic evidence; do not
   paste the credential into issues, logs, CI artifacts or this document.
4. For personal data or unlicensed material, request owner/legal disposition
   using sanitized categories and private references. Assess derivatives and
   retained downloads; never promise recall or deletion beyond verified control.
5. Any additional public asset/tag removal or history rewrite requires a fresh,
   explicit owner decision after verified private recovery. Preserve semantic
   product tags separately from archive markers. No deletion is requested here.
6. Owner must approve the visibility/remediation plan and remaining coverage
   before #525 can close. The existing receipt authorizes neither new destructive
   actions nor a broad security-ready claim. See [security policy](../../SECURITY.md).

No production change was proven necessary by the original bounded audit. Its
embedded probe is reproducible Markdown evidence, **not a CI-discovered test
module**. The December 6 follow-up below adds a focused assertion to the existing
scanner unit test; scanner behavior and configuration remain unchanged.

## Live follow-up — 2026-12-06

**Disposition remains PARTIAL.** This follow-up used public GitHub metadata and
the refs advertised by `origin` at source baseline
`6b12b477e8a80b2e191418d55126435ed5896d38`. It did not access private recovery
storage or modify remote refs.

| Surface | Current observation | Coverage limit |
| --- | --- | --- |
| Historical release | `gh release view mjobs-history-backup-20261010` returned “release not found”; paginated release metadata returned no release tagged with `history` or `backup`. | The retired `all-refs.bundle` was not available to download or scan. This does not establish removal from caches or downloaded copies. |
| Public tag inventory | `git ls-remote --tags origin` returned 26 tags: 25 under `archive/mjobs/20261020/` and one `archive/mjobs-fleet-pr825-20261030`. No `archive/mjobs/20261010/*` tag or semantic `v0.x.y` product tag was advertised. | A point-in-time public ref inventory, not proof about forks, clones, hidden refs, caches or private manifests. |
| Recovery pointers | All 26 advertised archive tag tips resolve to commits not reachable from current `main`. | These may contain valuable unmerged work. All refs were preserved; no tag, release, branch or history mutation was made. |
| Current public Git history | A fresh temporary bare repository fetched `refs/heads/main` and all `refs/tags/*` from the public remote. The reachable graph contained 4,471 distinct commits and 37,319 Git objects. | This covers current advertised refs only; it does not recreate the retired bundle's former 2,183-ref inventory or private recovery objects. |
| Secret scan | Gitleaks 8.30.1 scanned all fetched refs with `--log-opts=--all --redact`, using the checked-in exact-fingerprint ignore file. The official Windows archive digest was verified as `d29144deff3a68aa93ced33dddf84b7fdc26070add4aa0f4513094c8332afc4e`. Exit code 0; zero unignored findings. Scanner and report stayed in a temporary directory. | Existing reviewed ignore fingerprints remain in effect. A pattern scan cannot prove absence of every secret or personal datum and does not scan the retired private bundle. |
| File inventory and screenshots | The reachable graph had three unique image paths, no PDF/Office document paths, and no credential/database-like filenames. The three checked-in documentation screenshots were visually reviewed; they show fixture/demo UI and no visible contact details, credentials or real applicant data. | This is a bounded visual review, not OCR or a full review of every rendered document, issue attachment, or retained copy. |
| Issue and PR evidence | The current #525 owner comment reports that two private bundles were downloaded and SHA-256 verified before the earlier public release and twelve recovery/archive tags were retired. The #525/#526 context and merged PR #813 audit/reviews were reviewed. | This is a historical owner attestation. The private bundles/manifests were not accessible here, and no evidence confirms that the 26 currently advertised tips are covered by them. No comprehensive review of all repository issues/comments, copyright provenance, or external screenshots was performed. |

### Visibility and remediation decision

Keep the 26 currently advertised archive tags unchanged while the owner privately
confirms that an intact offline copy and ref manifest cover every one of their
unmerged tips, and decides whether these recovery pointers should remain public.
If retirement is selected, first verify the private copy and restore valuable
tips, then obtain an explicit owner decision for the exact refs to retire. Do not
delete the refs in bulk, rewrite history, or treat the earlier October 10 cleanup
receipt as coverage or approval for this different inventory. Keep semantic
product versions separate; there are no `v0.x.y` tags in the current inventory.

If a credential is later confirmed, notify the owner privately and rotate it
before considering pointer cleanup. The current zero-finding secret scan does
not authorize a security-ready claim. The historical bundle, private manifest,
comprehensive PII/copyright review, and owner approval of this visibility plan
remain **NOT_RUN / OUTSTANDING**; issue #525 remains **PARTIAL**.

## Validation ledger

Results below are local, synthetic and limited to this document/source baseline.
The PR body records the final document commit and live exact-head hosted checks;
missing/pending hosted checks must remain NOT_RUN/PENDING, never inherited from
#781 or another revision. Full private archive and comprehensive privacy/licensing
acceptance remain PARTIAL regardless of CI outcomes.

- Embedded synthetic scanner probe: **3 tests PASS** (checksum mismatch,
  nonregular archive member, and success/failure command propagation with two
  subcases). The printed scanner `FAIL` is the deliberately mocked nonzero case.
- `python -m pytest -q -p no:cacheprovider tests/unit/test_public_ci_tools.py`:
  **10 passed**.
- `python -m tools.ci.check_repository`: **PASS, 0 errors**.
- `git diff --check`: **PASS** (rechecked after staging the new document).
- Actual Gitleaks detector/private archive scan at the original October 26
  audit: **NOT_RUN**; that run could not use the pinned Linux x64 wrapper on
  Windows. The separate December 6 public-ref scan is recorded above.
- December 6 Gitleaks scan of current public `main` and all advertised tags:
  **PASS**, official Windows binary digest verified, 4,471 commits, zero
  unignored findings. The retired bundle/private archive scan remains **NOT_RUN**.
- `python -m pytest -q tests/unit/test_secret_scan_sustain_176.py`: **4 passed**
  on the December 6 follow-up; the existing command test now asserts
  `--log-opts=--all` so future changes cannot silently narrow history traversal.
- Current all-tag inventory and three checked-in screenshots: **reviewed**;
  all 26 archive tips remain unmerged and preserved. Full issue/evidence and
  copyright provenance review remains **NOT_RUN**.
- Fresh owner approval of the proposed plan: **OUTSTANDING**.
- Existing site build via local Python environment: **PASS**, 7 pages and 3
  reviewed screenshots; no runtime export. This is not a visual review of
  historical screenshots and does not clear their privacy or licensing.
- Runtime for probe and CI-helper tests: Python 3.12.10 on Windows.
