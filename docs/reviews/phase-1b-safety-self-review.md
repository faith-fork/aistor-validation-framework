# Phase 1B safety code: author self-review

- **Code:** branch `phase-1b-safety-foundations`
- **Reviewer:** Claude Code, which also wrote the code, 2026-12-26
- **Status:** **not approved.** Codex is no longer available. This record is not an independent review.

The checks attacked the running program instead of re-reading it. Each defect has a test that failed before the fix.

| Severity | Defect | Fix |
|---|---|---|
| High | A known secret containing characters such as `&` or `"` was not redacted inside JSON, XML or HTML. S3 errors are XML | Known secrets are matched in escaped and encoded forms |
| Medium | A closed terminal (SIGHUP) killed the run and left its resources behind | SIGHUP now cancels and cleans up; `nohup` is respected |
| Medium | Exporting into the run's own directory succeeded and damaged the original evidence | Refused, including through a link |

Attacked without finding a defect: SIGTERM, a full output device, and one process kill around every file write.

Not covered: real AIStor, real network timeouts, power loss, clock changes during a run, and network filesystems.

## Decision

| Reviewer | Commit | Decision | Date |
|---|---|---|---|
| *pending: the owner, or a reviewer who did not write the code* | | | |
