# Phase 1A review and fixes

- **Reviewed commit:** `64457b064327afd7056fe5bf3e62d299cbb26b4b`
- **Reviewer:** Claude Code, 2026-12-26
- **Decision on that commit:** REQUEST CHANGES
- **Fixes:** branch `phase-1a-review-fixes`, also written by Claude Code
- **Status:** **Phase 1A approved by Codex on 2026-12-26 at `c2ff277d70b2a30fb8cac8ceec3560ab51bafd06`.** Codex did not write the fixes. The approval covers the fake-adapter slice only, within the limits in the developer guide. It is not evidence about AIStor and does not authorize Phase 1B or any cluster access.

## Findings and resolution

| ID | Finding | Resolution |
|---|---|---|
| H1 | Cleanup could delete a bucket the run did not create | `NOT_OWNED` state, marker check before every delete, random part in names |
| H2 | PASS possible after a failed delete check | PASS requires all assertions; deletes are verified by a read |
| H3 | Cleanup could report success without knowing | `STATE_UNKNOWN`, `MISSING`, settle period, registry digest and marker |
| H4 | State loaded before the lock | Constructors do no I/O; loading happens under the lock |
| H5 | Secrets accepted in profiles and written unsanitized | Strict fields and references; every output sanitized |
| M1 | Sanitizer gaps | Wider patterns, header allowlist, encoded secret forms |
| M2 | No recovery command | `reconcile`, plus a fake that persists on disk |
| M3 | All request errors were `FAIL` | Error categories |
| M4 | One cleanup error stopped the rest | Each resource is handled independently |
| M5 | Limits not enforced | Size checked before any request; timeout enforced by the adapter (simulated) |
| M6 | Writes not durable | One atomic, fsynced writer |
| M7 | Assertion evidence always `SUCCESS` | Records the actual result and both values |
| M8 | HTML incomplete; files not tagged | Notice, all fields, `FAKE_ADAPTER` in every run file |
| M9 | Identity check could not fail in the CLI | Fake cluster has its own stored identity; `--simulated-identity` |
| M10 | Attestation bound to a label only | Separate per cluster; bound to its identity and a content digest; times more than five minutes ahead refused |
| M11 | Missing run metadata | Profile, catalogue and framework revisions, attempt |
| L1–L6 | Names, exit codes, lost assertions, rewritten history, end times, scope | Fixed |
| L7 | Portability undeclared | `pyproject.toml` and docs state Linux and Python 3.9+ |
| L8, L9 | Outdated contributor rule and catalogue history | Corrected |

## Review brief

Review the diff from `64457b0` to the head of `phase-1a-review-fixes`. Start with `_create`, `_cleanup_resource` and `reconcile_and_cleanup` in `aistor_validation/engine.py`, then the known limits in the [developer guide](../guides/developer-guide.md). Fake results are not evidence of AIStor behavior.

Inspect the code independently; do not rely on the table above. Try to disprove these claims:

1. No path deletes a resource without a registry record and a matching ownership marker.
2. PASS is impossible with a missing or false assertion.
3. Reconciling repeatedly is safe and never widens what may be deleted.
4. A process death at any point ends in verified cleanup or an honest `UNKNOWN`.
5. Redaction meets this contract, and no more:
   - Recognized credential shapes, sensitive fields and signed-URL query credentials are removed from run files and terminal output.
   - Secret values given to the engine are also removed from run files.
   - Raw text from unexpected exceptions is never written or printed.
   - Labels and paths chosen by the operator are otherwise shown as given. A secret in one of them is **not** detected unless it has a recognized shape.
6. One cluster's attestation cannot be used for the other.

A design-level assessment by ChatGPT on 2026-12-26 supported the direction. It was based on a summary, not the code, so it is not the independent review.

| Reviewer | Commit | Decision | Date |
|---|---|---|---|
| Codex | `09eefb120723056732cd111821f68f1dddc703f1` | REQUEST CHANGES | 2026-12-26 |
| Codex | `e254c850775ddc8f9c484e9bee0b80a21a03f7da` | REQUEST CHANGES | 2026-12-26 |
| Codex | `c2ff277d70b2a30fb8cac8ceec3560ab51bafd06` | APPROVE; no new defects | 2026-12-26 |

## Codex findings and resolution

In the first review, claims 1–4 and 6 held within the limits in the developer guide. Claim 5 did not.

| Severity | Finding | Resolution |
|---|---|---|
| Medium | An access-key-shaped run ID was printed in error output | Refused before anything is created. All command output, including argument errors, now passes through `sanitize` |
| Low | The five-minute clock allowance was undocumented | Documented, and tested on both sides |
| Low (second review) | Claim 5 was absolute, but an arbitrary sensitive label in `--output-dir` is printed in the report paths | Claim 5 narrowed to what redaction guarantees; paths stay visible because operators need them. Both sides of the contract are tested |

Fixing the first finding also corrected two related defects: `--simulated-identity` accepted the same values, and interrupting `profile-digest` caused a traceback.
