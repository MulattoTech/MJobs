# Isolated E2E quality monitor

The monitor is an on-demand evidence capture tool for already generated
materials. It does not launch MJobs, read its database, call an AI provider, or
run as part of regular CI. Normal E2E, unit, and application workflows do not
invoke it.

Run it only with synthetic or otherwise approved material. The required
`--enabled` flag is an explicit opt-in. Each run receives a new directory under
the supplied run root and writes two separate outputs:

- `shareable/evidence.json` contains run identity, elapsed time, content-free
  structural counts and score, baseline hash/diff, and an optional categorical
  judge annotation. It does not contain material text or source file paths.
- `private/diagnostics.json` contains the input and baseline paths, file hashes,
  and local runtime details. Keep it local and do not include it in a shared
  report. Before writing it, the monitor restricts the directory to owner-only
  permissions on POSIX, or disables inherited Windows ACLs and grants access to
  the current user's SID. If it cannot secure the directory, the run stops
  before writing diagnostics.

The score describes only word, line, heading, bullet, and duplicate-line
structure. It does not assess factual support, writing quality, ATS behavior,
or product acceptance. `deterministic_outcome` means the evidence was captured;
it is not a CI PASS. A supplied AI or human assessment is a small categorical
annotation and cannot change the score, baseline diff, or outcome.

## Capture a synthetic run

From the repository root in PowerShell:

```powershell
$python = 'C:\Tools\Dev\MJobs\.venv\Scripts\python.exe'
& $python -m tools.e2e_quality_monitor `
  --enabled `
  --manifest tests/fixtures/e2e_quality_monitor/manifest.json `
  --baseline tests/fixtures/e2e_quality_monitor/baseline.json `
  --run-root test-tmp/e2e-quality-monitor
```

The checked-in fixture and baseline are fictional layout examples. The
sanitized output recorded in
`docs/evidence/2026-12-06-mj-ref-012-quality-monitor.json` was produced by this
command and demonstrates a real baseline comparison without claiming an AI
generation or quality judgment.

## Deliberate baseline updates

Normal runs only read the baseline. To replace one, pass
`--update-baseline`, `--reviewed-by`, and `--review-reference` in the same
invocation. The reviewer identity and durable review reference are recorded in
the baseline. The evidence reports that the update occurred but does not expose
the review metadata. Review and inspect the proposed baseline diff before using
this option; the monitor does not decide whether a new baseline is acceptable.

Do not point the monitor at a real applicant document, production state, or an
unreviewed external input. The input manifest is data and is never interpreted
as instructions or sent to a model.
