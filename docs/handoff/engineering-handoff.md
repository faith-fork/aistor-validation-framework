# Engineering handoff

## Project identity and current work

- Repository: `faith-fork/aistor-validation-framework`
- Product: MinIO AIStor validation framework
- Current workstream: `phase-1b-s3-adapter`. The owner approved Phase 0D, the safety code and the S3 adapter at `2aadf25` on 2026-12-26 ([contracts](../reviews/phase-0b-0d-review-brief.md), [code](../reviews/phase-1b-safety-self-review.md#decision)). The real-cluster path was added after that approval. A separate Claude agent has reviewed it up to `d9e6453`, and the findings are corrected; the owner then closed Phase 1B on condition of a review of the later changes. On 2026-12-26 the owner authorized two probe runs and two object runs on `cl1miniossl`; the second of each passed ([results](../testing/phase-1b-entry-plan.md#result-of-the-second-run)).
- That branch continues `phase-1a-review-fixes`, which corrected the review of `phase-1a-fake-adapter-vertical-slice` (based on Phase 0D commit `b94afcc2a036a5f1bb6d5aa957110dd2c173c905` on `phase-0d-execution-contracts`)
- Phase 0C branch `phase-0c-builtin-iam-design` is a focused built-in IAM design and read-only probe tooling workstream, not a replacement for the complete Phase 0C capability/scenario design.
- Framework execution engine: initial fake-adapter vertical slice implemented; the two `mc` probe scripts remain separate read-only reconnaissance tools, not framework scenarios.
- Further live cluster writes: not authorized by this handoff and remain gated by verified identity, credential scope, approved profile, and explicit task authorization.

## Product goal

Build a repeatable validation product that can answer what works, what fails, what changed, and what evidence supports the conclusion across AIStor versions and configurations. Keep documented support claims, observed scenario outcomes, and cleanup outcomes independent.

## Environment facts and limits

The owner reports configured aliases `cl1miniossl` and `cl2miniossl`. Owner-run authenticated S3 `ListBuckets` and read-only `mc admin info --json` checks succeeded on 2026-12-25. The sanitized report contained different deployment-ID fingerprints (`a3034e8f97866bc1`, `3f9fdbeddebfd7cd`) and matching version/build fields (`2026-09-19T17:05:25Z`, commit `cea38c7e83d1ebafea7b9b5d1be53878deaa9772`). The owner confirms topology counts of 9 servers/46 drives and 4 servers/96 drives as expected. These counts supersede the initial 4 nodes × 4 drives per cluster planning assumption.

Different deployment fingerprints support comparison but do not match an expected human-readable identity without an independently supplied expected-ID source. Credential scope was operator-attested, not independently verified. AIStor edition and identity-provider/KMS/replication configurations remain unknown. The framework has written only to `cl1miniossl`: small test buckets and one small object, all removed.

## Phase status

### Phase 0B — AWS IAM metadata

The snapshot, normalization, mappings, action classifications, provenance, reproducibility tooling, and tests are present in the branch ancestry. AWS-published authorization metadata does not establish AIStor behavior. **Codex approved Phase 0B at `bd03e61` on 2026-12-26**, for AWS metadata only ([record](../reviews/phase-0b-0d-review-brief.md)).

### Phase 0C — capability, scenario, and built-in IAM design

The capability inventory and scenario catalogue are drafts. The built-in IAM fixture design uses run-time `tenant_count` and `users_per_tenant`; two tenants are a minimum for cross-tenant assertions, not a fixed limit. Keycloak/OIDC is deferred. Review scenario coverage and traceability before Phase 0C exit.

### Phase 0D — execution, results, and evidence contracts

This workstream makes these contracts explicit before framework implementation:

- `documented_support_status`, `observed_test_outcome`, `aws_parity`, and `cleanup_outcome` are separate fields. For example, `DOCUMENTED_SUPPORTED` can coexist with `FAIL`, and a passing test can coexist with failed cleanup.
- Run identity includes exact AIStor version/build, verified cluster identity, profile/catalogue revision, test identity alias, relevant configuration, and evidence references.
- Resource registry entries bind resource type/name to run ID, cluster identity, scenario, lifecycle state, and cleanup status. Cleanup refuses unregistered or ambiguous resources.
- Evidence is sanitized, integrity-addressable, and persisted outside clusters before final cluster teardown.
- Crash recovery reconciles uncertain state before retrying a mutation; it never blindly repeats a non-idempotent operation.
- Concurrent runs isolate resources and lock shared configuration changes.
- High-risk scenarios require a disposable environment attestation and separate per-run confirmation.

### Phase 1A — fake-adapter vertical slice

The branch contains profile validation, in-memory and on-disk fakes, a resource registry with ownership markers, Put/Get/Head/Delete execution, sanitized outputs, a `reconcile` command, and JSON/HTML reports. Review findings and fixes are in the [Phase 1A record](../reviews/phase-1a-independent-review.md); **Codex approved `c2ff277` on 2026-12-26**, for the fake-adapter slice only. The outcome is tagged `execution_target: FAKE_ADAPTER`; fake results do not establish AIStor support or compatibility. No live cluster mutations are part of this milestone.

Required negative cases include wrong identity, insufficient permission, request/network failure, runner interruption, interrupted cleanup, unregistered deletion, secret-bearing evidence, and test pass with cleanup failure. Acceptance also requires deterministic checks for two-cluster profile validation, ownership-before-mutation, serial execution with size and simulated timeout limits, redaction before persistence, restart reconciliation, cleanup refusal for unregistered resources, CRUD postconditions, and independent scenario/cleanup reporting. Excluded are live AIStor calls, administrative provisioning, real IAM/STS, Keycloak/OIDC, KMS, replication, Object Lock, load/fault testing, and cluster teardown.

## Disposable clusters and teardown

If the operator intends to destroy both qualification clusters after a campaign, each environment profile must explicitly say `environment_disposition: DISPOSABLE` and record an operator attestation that no customer data or workloads requiring preservation are present. A `DISPOSABLE` label alone is not evidence and does not authorize a test run.

Framework cleanup handles ordinary registered resources. Compliance-retained or otherwise undeletable test data is recorded as intentionally retained or a cleanup failure; the framework does not weaken retention to force deletion. The framework exports and verifies all reports/evidence outside both clusters before teardown. Final cluster destruction is operator-controlled. Disk sanitization is a separate infrastructure procedure.

## Architectural decisions to preserve

- Python is an initial implementation candidate; language and public CLI contract remain reviewable decisions.
- boto3/botocore is an initial S3 SDK candidate; raw SigV4 may be required for exact wire-level tests.
- S3 data-plane execution is separate from administrative provisioning and inspection.
- Ordinary S3 requests use designated tenant identities, never root credentials.
- AWS IAM metadata and AIStor behavior/evidence remain separate.
- Support documentation status and runtime outcomes are never merged into one status.
- API, capability, scenario, execution, assertion, and feature-combination coverage are reported separately.
- AWS behavior comes from AWS documentation and is recorded as a separate parity result ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md)).
- Object Lock compliance retention, replication, fault injection, and performance are high-risk profiles and cannot run by default.

## Immediate implementation order

1. Phase 1A (at `c2ff277`), Phase 0B (at `bd03e61`), Phase 0D, the safety code and the S3 adapter (at `2aadf25`) are approved.
2. [ADR-0007](../decisions/ADR-0007-bucket-ownership-marker.md) is accepted, and the owner closed Phase 1B at `df775fc`. `00323bc` and later changes were independently reviewed at `dc52f2c`; the fixes made after that were not. The small object test has passed on `cl1miniossl` ([result](../testing/phase-1b-entry-plan.md#result-of-the-second-object-run)); the [exit criteria](../testing/phase-1b-entry-plan.md#exit-criteria) are listed there.
3. Complete Phase 0C scenario/capability traceability and resolve environment identity/credential-role prerequisites.
4. Next is the [core S3 plan](../testing/core-s3-plan.md). Its batch A [passed](../testing/core-s3-plan.md#result-of-batch-a) once on `cl1miniossl`; batch B, multipart uploads, [passed](../testing/core-s3-plan.md#result-of-batch-b) once too. Batch C, [edge cases](../testing/core-s3-plan.md#batch-c-edge-cases), [ran](../testing/core-s3-plan.md#result-of-the-third-combined-run) twice: five tests passed, two showed differences from AWS. The owner accepted both as [known differences](../operations/upgrade-regression.md#known-differences). The first five [tenant isolation tests](../testing/tenant-isolation-plan.md) are built and reviewed, and [passed](../testing/tenant-isolation-plan.md#result) once on `cl1miniossl`; the fixes after the review were checked only by their author. The same holds for the three tests of [access keys and temporary credentials](../testing/tenant-credentials-plan.md#result-of-part-a); the tests of [withdrawn permissions](../testing/tenant-credentials-plan.md#what-was-built-for-part-b) are built and reviewed; all three [passed](../testing/tenant-credentials-plan.md#result-of-iam-ten-012) once on `cl1miniossl`. [Revoking temporary logins](../testing/tenant-credentials-plan.md#result-of-iam-ten-007) was not tested, because it is not switched on there. The [bucket replication plan](../testing/bucket-replication-plan.md) is agreed. Its first step, the tests `S3-VSN-001` to `S3-VSN-003`, is built and reviewed, and [passed](../testing/core-s3-plan.md#result-of-the-sixth-combined-run) once on `cl1miniossl`; the fixes after the review were checked only by their author. Its second step, one-way replication, is built and tried only locally. It was reviewed at `b46ec1f` and, with the test for uploads in parts and the high-risk confirmation, at `623e520`; the fixes after that were checked only by their author. The owner accepted [ADR-0008](../decisions/ADR-0008-fixed-replication-buckets.md), including the later point 8. All 26 existing tests gave the same result [on `cl2miniossl`](../testing/core-s3-plan.md#result-on-the-second-cluster) on 2026-12-28. The [commands to set up replication](../operations/replication-setup.md) are written; all seven parts have been done: the four replication tests [passed](../testing/bucket-replication-plan.md#result-of-step-1) once on the real clusters. The owner allowed the four replication tests on the real clusters on 2026-12-28; each run needs its own confirmation. The [baseline](../testing/core-s3-plan.md#baseline-of-28-december-2026) for the next upgrade was made with framework version `0.1.0+650393328892`; the code has changed since, so it has to be repeated just before the upgrade. The [outage tests](../testing/bucket-replication-plan.md#outage-tests) for replication are built and reviewed, and both [passed](../testing/bucket-replication-plan.md#result-of-the-outage-tests) once on the real clusters; the fixes after the review were checked only by their author. In each run one change did not arrive within five minutes until the first cluster was asked about the files; how long it would have waited is open. [`REPL-BKT-012`](../testing/bucket-replication-plan.md#the-longer-test) is built to measure that; it was reviewed and [passed](../testing/bucket-replication-plan.md#result-of-the-longer-test) six times on 2026-12-29: all 36 changes arrived by themselves within 201 seconds, so the longest possible wait is still open. The fixes after the review were checked only by their author. A [plan](../testing/tenant-credentials-plan.md) for access keys, temporary credentials and withdrawn permissions has two parts: part A, what a tenant can make itself, has passed once on `cl1miniossl`; part B, which needs an administrator, is built, and its three tests have passed there too, except revoking temporary logins. Keep the Keycloak layout open.
5. Do not run anything on a cluster until target identity, credential scope, environment attestation, safety profile, and explicit run authorization are established.

## Open questions

- Expected human-readable identity for each cluster and an authoritative matching source.
- Independently verified scope of discovery and future setup credentials.
- AIStor edition/license and applicable release-specific feature evidence.
- Keycloak realm layout for customer ADs ([ADR-0006](../decisions/ADR-0006-tenancy-and-identity.md), proposed).
- Where exported evidence and receipts are stored outside the clusters. Retention is [decided](../design/results-and-reporting.md#32-access-retention-and-deletion).
- Exact versioned environment-profile schema and secret-reference resolver.
- Building the [retention contract](../design/execution-and-dependencies.md#resource-states) before any Object Lock scenario.

## Handoff rule

Read the root README, this handoff, security model, current roadmap, capability catalogue, scenario catalogue, test-case contract, execution design, result/evidence design, and configuration contract. Do not infer Phase 0B approval, create cluster resources, or run high-risk scenarios from a design document alone.
