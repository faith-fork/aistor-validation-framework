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
- operator-supplied change/upgrade reference.

Never record credentials themselves. Record only the credential role/alias used and the verification result. Identity-provider/KMS fields are capability/configuration facts, not secret values.

## 3. Test result record

Each test result includes:
- stable test ID and title;
- capability and API IDs;
- `documented_support_status`, its versioned evidence reference, and applicable AIStor release/build;
- `observed_test_outcome` and reason for this execution;
- independent `aws_parity` with its AWS documentation reference ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md); not implemented yet);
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
