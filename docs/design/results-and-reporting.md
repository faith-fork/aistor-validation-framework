# Results, evidence, and reporting design

## 1. Report audiences

- Storage/platform engineers: detailed failures and protocol evidence.
- Release managers: upgrade regression summary and new capabilities.
- Security reviewers: tenant isolation and policy findings.
- Service owners: coverage, risk, and qualification status.

## 2. Run metadata

Every run records:
- run ID and start/end timestamps;
- selected clusters and environment aliases;
- expected and observed cluster identity, identity-verification evidence, and environment-profile revision;
- AIStor edition, exact version/build, and relevant deployment profile;
- node/drive topology as supplied or safely discovered;
- identity-provider and KMS capability flags (never secrets);
- client SDK and framework version;
- test catalogue revision;
- execution profile and filters;
- concurrency and workload limits;
- `run_status` ([values](execution-and-dependencies.md#cancellation));
- operator-supplied change/upgrade reference.

Never record credentials themselves. Record only the credential role/alias used and the verification result. Identity-provider/KMS fields are capability/configuration facts, not secret values.

## 3. Test result record

Each test result includes:
- stable test ID and title;
- capability and API IDs;
- `documented_support_status`, its versioned evidence reference, and applicable AIStor release/build;
- `observed_test_outcome` and reason for this execution;
- independent `aws_parity` with its AWS documentation reference ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md));
- independent `cleanup_outcome`, cleanup attempts, retained-resource reasons, and registry references;
- expected versus observed behavior;
- request operation, sanitized parameters, HTTP status, relevant headers, and error code;
- timings and attempt count;
- postcondition verification;
- evidence references;
- created resource registry references;
- cleanup status;
- links to source and test definition.

The fields are independent. `DOCUMENTED_SUPPORTED` with `observed_test_outcome: FAIL` is valid and must be reported as a documentation/runtime discrepancy. `observed_test_outcome: PASS` with `cleanup_outcome: FAILED` is also valid; the run must not be summarized as a clean pass. A runtime result never rewrites documented support status.

Object payloads are not stored by default. Record byte counts and cryptographic digests; capture payload samples only when explicitly enabled and safe.

Evidence redaction happens before persistence. Remove authorization and cookie headers, session tokens, secret keys, passwords, credential-bearing URL query values, and configured secret values. Evidence records reference sanitized artifacts and their digests. Before final cluster teardown, verify export of required reports and evidence to a destination outside every target cluster.

### 3.1 Evidence package

**Status:** implemented against the fake: report version 2, manifest, `export`, `verify` and private permissions. There is no deletion command.

| File | Content | `schema_version` |
|---|---|---|
| `run.json` | Results, evidence and resource registry in one document | 2 ([schema](../../schemas/run-v2.schema.json)) |
| `report.html` | The same data for people | Not applicable |
| `evidence.json`, `registry.json` | Requests and assertions; owned resources. Also used for recovery | 1 ([evidence](../../schemas/evidence-v1.schema.json), [registry](../../schemas/registry-v1.schema.json)) |
| `run-state.json` | Progress, used for recovery | 1 ([schema](../../schemas/run-state-v1.schema.json)) |
| `manifest.json` | Integrity record, described below | 1 ([schema](../../schemas/manifest-v1.schema.json)) |
| `comparison.json`, `comparison.html` | From `compare`: what changed between two summaries, with both runs' manifest digests. Not part of a package | 1 ([schema](../../schemas/comparison-v1.schema.json)) |
| `summary.json`, `summary.html` | From `run-all`: the outcome of each run with its manifest digest. In a directory of its own, not part of a package | 1 ([schema](../../schemas/summary-v1.schema.json)) |

These formats may still change in place until the first run against a real cluster. From then on, a breaking change to a file's fields raises its version. Adding an optional field is not breaking: newer code reads older files. Older code may refuse newer files. A reader refuses a version it does not know. Older reports use [version 1](../../schemas/run-v1.schema.json). They are all simulations, are never converted, and those runs can no longer be reconciled by this version.

The JSON Schemas define every field, type and allowed value. The tests check real framework output against every current schema, and check the three working files each time they are written. Version 2 separates run, cluster and scenario data, and adds `run_status` and `aws_parity`:

| Field | Level | Allowed values |
|---|---|---|
| `run_status` | Run | `COMPLETED`, `CANCELLED`, `INTERRUPTED`, `ABORTED` |
| `documented_support_status` | Scenario | `DOCUMENTED_SUPPORTED`, `DOCUMENTED_UNSUPPORTED`, `DOCUMENTED_DIFFERENCE`, `CONDITIONAL`, `NOT_APPLICABLE`, `UNKNOWN` |
| `observed_test_outcome` | Scenario | `PASS`, `FAIL`, `PARTIAL`, `UNSUPPORTED`, `SKIPPED`, `INCONCLUSIVE`, `ERROR` |
| `aws_parity` | Scenario | `SAME`, `DIFFERENT`, `UNSUPPORTED`, `AISTOR_ONLY`, `UNKNOWN` |
| `cleanup_outcome` | Scenario and run | `NOT_REQUIRED`, `SUCCEEDED`, `FAILED`, `RETAINED_INTENTIONALLY`, `UNKNOWN` |

- The run's `cleanup_outcome` is the worst of its scenarios, in this order: `FAILED`, `UNKNOWN`, `RETAINED_INTENTIONALLY`, `SUCCEEDED`, `NOT_REQUIRED`.
- `clean_pass` is true only if the run is `COMPLETED`, at least one scenario ran, every scenario is `PASS` with every assertion passed, `evidence_status` is `COMPLETE`, and all cleanup is `SUCCEEDED` or `NOT_REQUIRED`.
- `evidence_status` is `COMPLETE` or `INCOMPLETE`. It becomes `INCOMPLETE`, permanently, when reconcile finds that the package, its evidence or its manifest was missing files, changed or unreadable. Cleanup still runs, damaged evidence is kept as `damaged-evidence-<n>.json`, and the run can never be a clean pass.
- A support status or parity value other than `UNKNOWN` needs a source link and access date.
- The schemas cannot check everything. The writer must also ensure that evidence and resource IDs exist, that IDs are unique, and that the run's cleanup outcome follows the order above.

`manifest.json` is written last, after cleanup, and contains: `schema_version`, run ID, `run_status`, cleanup outcome, framework and catalogue revisions, creation time, and for every other file in the run directory its relative path, size in bytes and lowercase SHA-256 of the raw bytes. Only `.run.lock` is left out. Reconciling a run first verifies the package, then removes the old manifest, and at the end writes a new one that records the old one's digest. A settled run is only verified; if that fails, reconcile reports the damage and changes nothing. A run directory without a manifest is unfinished: reconcile it. That rebuilds the reports from the state, evidence and registry, each of which carries its own digest.

**Export.** Copy the package outside every tested cluster. The framework refuses the output directory and any directory that holds a run or package. Then verify the copy. Record a receipt with the run ID, SHA-256 of `manifest.json`, destination, time and who exported it. Keep receipts where the runner account cannot change them.

**Verification** fails if the manifest digest differs from the receipt, a listed file is missing or differs in size or digest, an unlisted file, link or directory is present, the manifest or `run.json` has an unknown version, or the two describe different runs. Evidence that fails verification cannot support a release decision.

**Trust boundary.** These are integrity checks, not authentication: nothing is signed, so they do not prove who produced a package. The manifest alone detects damage only: anyone who can change the files can also rewrite it. Together with a separately held receipt, it detects changes made after export. Neither proves that the runner recorded the truth, nor detects changes made before export.

### 3.2 Access, retention and deletion

Run directories are mode 0700 and files 0600, owned by the runner account. Exported copies are readable only by people the owner names. Reports are sanitized but still describe the environment, so do not publish them.

**Evidence is kept for at most 7 days after the run ends** (owner decision, 2026-12-26). The run ends at `ended_at_utc`. For a run that stopped unexpectedly, reconcile sets this to the last recorded activity before the stop, or to the start if the evidence is gone. Reconciling later therefore does not restart the 7 days. If it was never reconciled, count from the last record in `evidence.json`. This covers the whole run directory and every exported copy, for all runs, including release runs and runs linked to a defect.

The owner decided the 7-day limit and confirmed these exceptions on 2026-12-26:

| Kept longer | Why | Until |
|---|---|---|
| `registry.json` and `run-state.json` of a run with unresolved cleanup or intentionally retained resources | Without them the framework cannot prove ownership, so it could never safely remove what is left on the cluster | Those resources are [resolved](execution-and-dependencies.md#resource-states) |
| Decision record: release, build, date, decision, scenario IDs with outcomes, and the manifest digest | States what was decided. It is a summary, not evidence, and cannot be re-verified after 7 days | No limit |
| Deletion record: run ID, manifest digest, time, and who deleted it | Shows the rule was followed | No limit |

- The 7-day maximum means evidence must be deleted by then, without separate approval for each run. Deleting it earlier needs the owner's approval for the named runs.
- Deletion is an operator task; the framework has no deletion command yet. Before deleting, check the cleanup outcome. If it is not `SUCCEEDED` or `NOT_REQUIRED`, keep `registry.json` and `run-state.json` and delete the rest. A later reconcile can still clean up from those two files. Its report has no scenario evidence, is marked `INCOMPLETE` and is not a clean pass; delete that report within 7 days too.
- Copy anything needed for a defect report into that report, sanitized, before the 7 days end.
- Upgrade comparisons need both runs, so the baseline must be [recent](../operations/upgrade-regression.md#4-baseline-integrity).

## 4. Report formats

- HTML: navigable summary, filters, feature drill-down, evidence details.
- JSON: stable machine-readable schema for automation and trend analysis.
- CSV: flat test-result export for analysis.

## 5. Outcome interpretation

- FAIL means an expected supported behavior failed.
- UNSUPPORTED means the feature is outside the declared support profile.
- PARTIAL means some assertions or sub-scenarios passed while others did not.
- SKIPPED means the scenario was deliberately not run.
- INCONCLUSIVE means evidence or environment conditions do not support a reliable conclusion.
- ERROR means the framework could not execute or interpret the scenario.

Cleanup has its own outcome (`NOT_REQUIRED`, `SUCCEEDED`, `FAILED`, `RETAINED_INTENTIONALLY`, or `UNKNOWN`) and does not change the scenario outcome.

## 6. Comparison rules

Compare results only when test IDs and semantics are compatible. Store catalogue revision and product build with every run. A changed test definition must not be presented as a direct apples-to-apples comparison without a migration or equivalence mapping.

Delta categories:
- regression: prior PASS, current FAIL;
- improvement: prior unsupported/unknown, current supported and verified;
- unchanged: equivalent outcome and assertions;
- behavior change: both runs execute but observed behavior differs;
- coverage added/removed: test catalogue changed;
- not comparable: prerequisites, profile, or environment materially differ.

## 7. Coverage metrics

Publish distinct measures for:
- APIs listed in the inventory;
- APIs with a support classification;
- supported APIs with at least one implemented scenario;
- scenarios executed in the run;
- scenarios passed;
- assertions exercised;
- feature combinations tested.

Do not count UNSUPPORTED as passed API behavior. Do not count SKIPPED as executed coverage.
