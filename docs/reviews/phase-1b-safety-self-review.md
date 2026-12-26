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

## Review by a separate Claude agent

It worked at `6ec759e` in its own copy, without seeing the author's conversation, and recommended **changes** to both the code and Phase 0D. It is less independent than another reviewer, because it is also Claude. The author confirmed every finding, and wrote a failing test before each code fix (`tests/test_review_findings.py`).

| ID | Severity | Defect | Fix |
|---|---|---|---|
| H1 | High | A name conflict caused by our own create left the bucket behind and reported nothing to clean | Decide by the marker; without one, `UNKNOWN` |
| H2 | High | Reconcile accepted missing or altered files and issued a fresh, valid manifest, even a false clean pass | Verify first, digests in state and evidence, permanent `INCOMPLETE` |
| M1 | Medium | The scenario could delete, and pass, an object with another marker | One delete function that checks registry and marker |
| M2 | Medium | Export could damage another run | Refuse the output directory and any run or package |
| M3 | Medium | Credentials inside XML, escaped JSON, nested URLs, PEM and quoted text passed redaction | Broader patterns, applied before and after URL handling |
| M4 | Medium | Several safety checks had no test | Tests added; each check was switched off to confirm that a test fails |
| L1-L6 | Low | Permanent `MISSING`, over-redaction, unusable alias, half-finished reconcile, reused run directory, lock directory at boot | Fixed or documented |
| D1-D5 | Medium/Low | Gaps and contradictions in the Phase 0D documents | [Resource states](../design/execution-and-dependencies.md#resource-states), retention for unfinished runs, restriction record, risk levels |

The fixes have not been reviewed by anyone else yet.

## Decision

| Reviewer | Commit | Decision | Date |
|---|---|---|---|
| *pending: the owner, or a reviewer who did not write the code* | | | |
