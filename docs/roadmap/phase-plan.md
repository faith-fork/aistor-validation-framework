# Roadmap and delivery phases

Each phase has explicit acceptance criteria and a review gate. Repository and fake-adapter work can proceed while live-cluster prerequisites remain open.

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0A | Product scope and architecture baseline | Requirements, boundaries, and safety model reviewed |
| 0B | AWS IAM metadata baseline | Snapshot provenance/integrity, normalization, mappings, classifications, and independent review decision recorded; AIStor support remains a separate evidence track |
| 0C | Capability, scenario, and built-in IAM design | Stable test IDs, prerequisites, assertions, risk, operation/action mappings, and runtime-configurable tenant fixtures reviewed |
| 0D | Execution, result, and evidence contracts | Run lifecycle, resource ownership, independent outcomes, evidence schema, cleanup/recovery behavior, and report contract reviewed |
| 0E | Engineering handoff | Decisions, open questions, acceptance criteria, negative tests, exclusions, and implementation plan approved |
| 1A | Fake-adapter vertical slice | Profile/preflight, scoped resource registry, Put/Get/Head/Delete scenario, sanitized evidence, cleanup/recovery, and JSON/HTML results pass deterministic negative tests |
| 1B | Real S3 adapter and controlled smoke | Verified target identity and approved credential scope; explicitly gated, low-risk CRUD run with registered-resource cleanup and exported evidence |
| 2 | IAM and multi-tenancy | Configurable tenant fixtures, policy isolation, STS, positive/negative authorization and side-effect checks |
| 3 | S3 feature qualification | Versioning, Object Lock, lifecycle, encryption, checksums, conditional requests, notifications, and documented feature combinations |
| 4 | Cross-cluster replication | Approved, isolated one-way/two-way replication scenarios, convergence, recovery, and locked-object behavior |
| 5 | Resilience, performance, and upgrade regression | Separately approved workload/fault profiles, comparable historical results, and bounded recovery evidence |
| 6 | Evidence export and controlled teardown | Evidence and reports verified outside target clusters; operator-controlled cluster destruction and separate infrastructure sanitization procedure |

Phase gates require review of acceptance criteria, negative tests, and explicit exclusions. No live-cluster mutation is implied by a design or fake-adapter milestone.

Phases 2–4 follow the stage order in the [qualification plan](../testing/qualification-plan.md): KMS after the unencrypted tests, Keycloak after built-in users, and site replication last. Phase 1B followed its [entry plan](../testing/phase-1b-entry-plan.md); the owner closed it on 2026-12-26. The [core S3 plan](../testing/core-s3-plan.md) proposes what comes next. The [AWS parity field](../decisions/ADR-0005-aws-parity-model.md) follows once real results exist.

## Phase 0B status

- The AWS S3 snapshot, provenance, normalized inventory, operation mapping, classification corrections, reproducibility tooling, and automated tests are committed in the branch ancestry.
- **Approved by Codex on 2026-12-26 at `bd03e61`**, for AWS metadata only ([record](../reviews/phase-0b-0d-review-brief.md)). The criterion in the table above governs: AIStor qualification and scenarios belong to later phases. Do not treat implementation completion or passing tests as approval. Record the reviewer, reviewed commit, decision, findings, and date after the independent review is completed.
- AIStor-specific action, resource, and condition-key support still requires release-specific evidence. AWS metadata does not establish AIStor behavior.

## Phase 0C status

- The initial scenario catalogue, capability inventory, and built-in IAM fixture design are in progress.
- Branch `phase-0c-builtin-iam-design` is a focused built-in IAM and local reconnaissance tooling workstream within Phase 0C, not the whole phase.
- `tenant_count` and `users_per_tenant` are run-time inputs. Two tenants are only the minimum for cross-tenant assertions. Keycloak/OIDC remains deferred.
- Phase 0C still needs coverage review, scenario-to-capability traceability, and AIStor-specific evidence qualification.

## Phase 0D status and contracts to finish

The result model must preserve independent facts:

| Field | Example | Meaning |
|---|---|---|
| `documented_support_status` | `DOCUMENTED_SUPPORTED` | Versioned vendor documentation claim |
| `observed_test_outcome` | `FAIL` | Outcome of this scenario execution |
| `aws_parity` | `DIFFERENT` | Observed behavior compared with AWS documentation; [only for complete runs on a real cluster](../decisions/ADR-0005-aws-parity-model.md) |
| `cleanup_outcome` | `FAILED` | Whether owned resources reached their required cleanup state |

A documented-supported capability may fail a test. A scenario may pass while cleanup fails. Neither fact overwrites the other. Run records also need exact AIStor version/build, verified cluster identity, environment profile revision, test identity alias, configuration, scenario/catalogue revision, and evidence references.

**Approved by the project owner on 2026-12-26 at `2aadf25`.** Before that, Codex requested changes at `2741116` and again at `bd03e61` on 2026-12-26. A separate Claude agent requested changes at `6ec759e` and `d078ed0`, and recommended approval at `1546210`. Contracts only: it does not authorize a cluster run ([record](../reviews/phase-0b-0d-review-brief.md)).

Before Phase 0D exits, contracts must define:

- run lifecycle, cancellation boundaries and results, names that stay stable through recovery, resumable state, and crash reconciliation;
- scenario prerequisites and risk gates;
- registry ownership and lifecycle states, including retained resources and unknown outcomes;
- evidence redaction, external persistence, integrity references, and retention;
- separate test and cleanup outcomes plus machine-readable and human-readable reports;
- isolation/locking rules for concurrent runs;
- environment disposition and high-risk confirmation requirements.

## Disposable qualification environment

An environment may be marked `environment_disposition: DISPOSABLE` only when an operator records that customer data and workloads requiring preservation are absent. The profile records the attestation identity and UTC time. High-risk scenarios require a separate per-run confirmation and must still use dedicated, registered test resources.

Framework cleanup and final cluster destruction are separate responsibilities. The framework cleans ordinary registered objects, buckets, test identities, and policies. Compliance-locked or otherwise undeletable test data is recorded as intentionally retained or as a cleanup failure; the runner must not weaken retention to force cleanup. Before final teardown, reports and evidence are exported and verified outside both clusters. An operator controls cluster destruction; disk sanitization remains a separate infrastructure procedure.

## First executable milestone

Phase 1A is a fake-adapter vertical slice, not a live-cluster test. It must validate an environment profile, reject an unexpected cluster identity, verify role-scoped test permissions through the fake adapter, register each owned resource before mutation, run PutObject → GetObject → HeadObject → DeleteObject, capture sanitized evidence, clean up only registered resources, and emit JSON and HTML reports.

Required negative tests include wrong identity, insufficient permissions, request/network failure, runner interruption, interrupted cleanup, deletion of an unregistered resource, secret-bearing evidence, and a passing scenario with failed cleanup. The last case must preserve `observed_test_outcome: PASS` and `cleanup_outcome: FAILED` independently.

Phase 1A acceptance requires deterministic fake-adapter tests proving two-cluster profile validation, identity/permission preflight refusal, ownership-before-mutation, serial execution with an enforced object-size limit and simulated request timeout, redaction before persistence, restart reconciliation, cleanup refusal for unregistered resources, Put/Get/Head/Delete postconditions, and independent scenario/cleanup reporting. It excludes live AIStor calls, administrative provisioning, real IAM/STS, Keycloak/OIDC, KMS, replication, Object Lock, load/fault testing, and cluster teardown.

## Phase 1A progress

The `phase-1a-fake-adapter-vertical-slice` branch contains a first standard-library implementation. Review of `64457b0` requested changes; branch `phase-1a-review-fixes` addresses them, and Codex approved it at `c2ff277` on 2026-12-26 ([record](../reviews/phase-1a-independent-review.md)). Recovery is tested by killing the process at every file write, against a fake stored on disk. Host power loss, real timeouts and real S3 behavior are untested; see the [known limits](../guides/developer-guide.md#known-limits-before-a-real-run). Its result is tagged `execution_target: FAKE_ADAPTER` and `documented_support_status: UNKNOWN`; a fake pass is not AIStor compatibility evidence. The approval covers the fake-adapter slice only and does not authorize Phase 1B.

## Current environment evidence

The owner reports aliases `cl1miniossl` and `cl2miniossl`. Owner-run S3 and read-only `mc admin info --json` checks succeeded on 2026-12-25. The sanitized admin report contains different deployment-ID fingerprints (`a3034e8f97866bc1`, `3f9fdbeddebfd7cd`), version field `2026-09-19T17:05:25Z`, and commit ID `cea38c7e83d1ebafea7b9b5d1be53878deaa9772` for both. The owner confirms the reported topology (9 servers/46 drives and 4 servers/96 drives) is expected. Expected human-readable identities and credential roles remain unverified; edition and identity-provider/KMS/replication configuration remain unknown. The framework has written only small test buckets and files, all removed: first to `cl1miniossl` ([results](../testing/phase-1b-entry-plan.md#result-of-the-first-run)), and since 2026-12-28 also to `cl2miniossl` ([result](../testing/core-s3-plan.md#result-on-the-second-cluster)).
