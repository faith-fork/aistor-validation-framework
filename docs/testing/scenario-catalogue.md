# Initial scenario catalogue — core S3, tenant and replication coverage

**Status:** Phase 0C working draft; scenario IDs are stable candidates pending review.
**Planned target:** Standard AIStor S3 mode on two independent qualification clusters. Authenticated S3 and read-only admin-info checks through aliases `cl1miniossl` and `cl2miniossl` succeeded on 2026-12-25. The owner confirms the reported counts (9 servers/46 drives and 4 servers/96 drives) are expected; this supersedes the initial 4×4 assumption. Admin-info deployment-ID fingerprints differ, while expected identities remain to be matched.
**Risk posture:** Destructive actions are restricted to framework-owned resources. Replication scenarios use dedicated source/destination buckets.

This catalogue turns the operation and feature inventories into behavioral tests. It is intentionally scenario-oriented: one scenario may call multiple S3 operations, and one API operation may be exercised by many scenarios.

## Framework scenarios

| Scenario ID | Scenario | Operations / behavior | Profile | Risk |
|---|---|---|---|---|
| S3-OBJ-CRUD-FAKE-001 | Framework object CRUD vertical slice | Simulated PutObject → GetObject → HeadObject → DeleteObject, registered bucket cleanup and evidence/report validation | developer | low |
| S3-BKT-PROBE-002 | Bucket ownership probe | Create, tag, read the tag back, repeat the create, delete by tag, verify removal | developer | low |
| S3-OBJ-CRUD-001 | Small object put, get, head and delete | The same steps as `S3-OBJ-CRUD-FAKE-001`, allowed on a real cluster after a passing ownership probe there | developer | low |

`S3-OBJ-CRUD-FAKE-001` validates framework orchestration only. Its result is tagged `execution_target: FAKE_ADAPTER`, has `documented_support_status: UNKNOWN`, and is excluded from AIStor compatibility and API coverage counts.

## 1. Scenario conventions

- IDs are permanent identifiers. Do not reuse an ID for materially different semantics.
- Each scenario records the target AIStor build, mode, environment profile, catalogue revision and source evidence.
- Smoke tests are deterministic, bounded and low-impact.
- Full regression adds edge cases, permissions, feature combinations and pagination.
- Extended qualification includes load, long-duration behavior and approved fault scenarios.
- A test may be selected only if all prerequisites are satisfied.
- A documented unsupported feature is reported as UNSUPPORTED or SKIPPED according to the test intent; it is not a FAIL.
- Every mutation is scoped to a resource registered by the current run.

## 2. Core bucket and object scenarios

| Scenario ID | Scenario | Operations / behavior | Profile | Risk |
|---|---|---|---|---|
| S3-BKT-001 | Create, head, list and delete owned bucket | CreateBucket, HeadBucket, ListBuckets, DeleteBucket | smoke, full | low |
| S3-BKT-002 | Bucket configuration round-trip | Put/Get/Delete bucket tagging, CORS, encryption | full | medium |
| S3-BKT-003 | Bucket policy round-trip | Put/Get/DeleteBucketPolicy and policy evaluation | full | medium |
| S3-OBJ-001 | Put, Head, Get and verify object | PutObject, HeadObject, GetObject; bytes, size, metadata, checksum | smoke, full | low |
| S3-OBJ-002 | Overwrite object and verify replacement | PutObject twice; verify final bytes and metadata | smoke, full | low |
| S3-OBJ-003 | Delete object and verify absence | DeleteObject, HeadObject, GetObject | smoke, full | low |
| S3-OBJ-004 | Copy object and verify destination | CopyObject; bytes, metadata and tags directives | full | low |
| S3-OBJ-005 | Multi-delete with mixed outcomes | DeleteObjects; valid, missing and denied keys | full | medium |
| S3-OBJ-006 | ListObjects V1 and V2 semantics | Prefix, delimiter, marker, continuation token, StartAfter | smoke, full | low |
| S3-OBJ-007 | Object key edge cases | UTF-8, spaces, plus, percent, reserved characters, leading slash, dot segments, zero-byte keys | full | medium |
| S3-OBJ-008 | Range and conditional reads | GetObject Range, If-Match, If-None-Match, date conditions | full | low |
| S3-OBJ-009 | Conditional writes and copies | PutObject/CopyObject conditional headers; rejected write has no side effect | full | medium |
| S3-OBJ-010 | Object tag lifecycle | Put/Get/DeleteObjectTagging, version-aware behavior | full | low |
| S3-OBJ-011 | Object attributes and checksums | GetObjectAttributes and checksum metadata | full | low |
| S3-OBJ-012 | Presigned GET and PUT lifecycle | Signature, expiry, method binding, policy interaction | full | medium |

## 3. Multipart scenarios

| Scenario ID | Scenario | Operations / behavior | Profile | Risk |
|---|---|---|---|---|
| S3-MPU-001 | Basic multipart upload | Create, UploadPart, Complete; verify bytes/checksum | smoke, full | low |
| S3-MPU-002 | Multipart abort and cleanup | Create, UploadPart, Abort; verify no completed object | full | medium |
| S3-MPU-003 | Multipart part replacement and listing | UploadPart overwrite, ListParts pagination and state | full | low |
| S3-MPU-004 | Multipart copy | UploadPartCopy source ranges and conditions | full | low |
| S3-MPU-005 | Multipart invalid completion | Invalid part order/ETag/manifest; verify safe failure and upload state | full | medium |
| S3-MPU-006 | Multipart listing compatibility | ListMultipartUploads exact-name prefix rule and pagination | full | low |

Multipart test payloads must remain within configured size limits. Incomplete uploads must be registered and explicitly aborted during cleanup.

## 4. Versioning, Object Lock and lifecycle

| Scenario ID | Scenario | Operations / behavior | Profile | Risk |
|---|---|---|---|---|
| S3-VSN-001 | Enable versioning and create versions | PutBucketVersioning, repeated PutObject, ListObjectVersions | full | medium |
| S3-VSN-002 | Delete marker semantics | DeleteObject, GetObject, ListObjectVersions | full | medium |
| S3-VSN-003 | Read and delete explicit versions | GetObject/HeadObject/DeleteObject with versionId | full | medium |
| S3-LOCK-001 | Object Lock configuration and default retention | Create Object Lock bucket, Get/Put lock configuration | full | high |
| S3-LOCK-002 | Governance retention and bypass | Put/Get retention; denied delete; authorized bypass where configured | full | high |
| S3-LOCK-003 | Compliance retention enforcement | Put/Get retention; prove deletion is blocked during retention | full | critical |
| S3-LOCK-004 | Legal hold lifecycle | Put/Get legal hold; verify deletion restriction and release | full | high |
| S3-LC-001 | Lifecycle expiration and noncurrent versions | Put/Get lifecycle; verify asynchronous expiration | full | high |
| S3-LC-002 | Lifecycle action support boundaries | AbortIncompleteMultipartUpload and other documented differences | full | medium |

Object Lock tests require a dedicated framework-owned bucket and explicit retention policy. Compliance-mode tests are irreversible until the configured retention expires. They may run only in a profile attested `DISPOSABLE` by an operator who has confirmed there is no customer data or workload requiring preservation, and only after separate per-run high-risk confirmation. Use short, controlled retention windows only where legally and operationally appropriate. The framework records locked data as retained or cleanup-failed; it never weakens retention to force cleanup. Export required evidence outside both clusters before operator-controlled final destruction.

## 5. IAM and logical tenancy

The first IAM profile uses AIStor built-in users. Keycloak/OIDC is deferred. `tenant_count` and `users_per_tenant` are runtime test inputs; two tenants are the minimum for cross-tenant isolation. The example template `tenant{tenant}user{user}@example{tenant}.com` creates usernames equal to email addresses. Create identities independently on each selected cluster only under a separately approved test profile.

| Scenario ID | Scenario | Operations / behavior | Profile | Risk |
|---|---|---|---|---|
| IAM-TEN-001 | Provision configured built-in IAM tenant set | At run time, create `tenant_count` tenants and each tenant's configured users, group, policy, and owned bucket/prefix namespace; require at least two tenants for cross-tenant assertions | full | high |
| IAM-TEN-002 | Tenant A permitted own-bucket access | Allowed list/read/write within A namespace | smoke, full | low |
| IAM-TEN-003 | Tenant A denied access to B | Direct list/read/write/head/delete/copy attempts | smoke, full | medium |
| IAM-TEN-004 | Names that could confuse the tenant boundary | A similar tenant name, the own bucket's name as a folder elsewhere, and dot segments, plain and as percent codes in the name | full | medium |
| IAM-TEN-005 | Explicit deny overrides allow | Policy composition and no-side-effect verification | full | medium |
| IAM-TEN-006 | Permissions through a group | Allow and deny through a group, leaving it, and a disabled group | full | critical |
| IAM-TEN-007 | Credential rotation and revocation | A key disabled or deleted, temporary logins revoked, a new secret, the user disabled and removed | full | critical |
| IAM-TEN-008 | Built-in STS temporary credential lifecycle | AssumeRole, session policy, session token, expiry, and a login for another user; OIDC STS is deferred | full | medium |
| IAM-TEN-009 | Configuration-plane isolation | Deny access to bucket policy, tags, create, delete and server information; versioning, encryption, lifecycle, replication and IAM administration later | full | high |
| IAM-TEN-010 | Access keys of a tenant | Own rights, a restricting and a wider policy, expiry | full | medium |
| IAM-TEN-011 | A tenant tries to get more rights | A key despite a deny, a key for another user, another user's keys, attaching a policy, a stronger key from a limited login | full | medium |
| IAM-TEN-012 | Withdrawn permissions | A policy taken away or narrowed, with the time until access stops | full | critical |

IAM setup uses the administrative adapter. All data-plane assertions use tenant-scoped SigV4 credentials. Negative tests must use an independent observer to prove denied requests caused no state change. User/group/policy setup is a planned scenario only; no cluster resources have been created.

## 6. Cross-cluster bucket replication

| Scenario ID | Scenario | Operations / behavior | Profile | Risk |
|---|---|---|---|---|
| REPL-BKT-001 | Active-passive replication baseline | Source PUT; verify destination convergence | full | high |
| REPL-BKT-002 | Replicate existing objects | Enable existing-object replication/backfill; verify inventory | full | high |
| REPL-BKT-003 | Replication of versions and delete markers | Versioned source writes/deletes; verify destination version state | full | high |
| REPL-BKT-004 | Replication filters and tags | Prefix/tag filters; positive and negative matching | full | medium |
| REPL-BKT-005 | Two-way active-active replication | Writes on both clusters; conflict/convergence observations | full | critical |
| REPL-BKT-006 | Files written while replication is interrupted | Disable the delivering login; source PUTs; verify that they arrive after it | extended | critical |
| REPL-BKT-007 | Object Lock replication | Retention/legal-hold replication with lock-enabled destination | full | critical |
| REPL-BKT-008 | Replication configuration lifecycle | Get/Put/Delete replication; verify configuration and behavior | full | high |
| REPL-BKT-009 | One-way rule copies nothing back | Destination PUT; verify it stays absent on the source | full | high |
| REPL-BKT-010 | Replication of a file uploaded in parts | Source multipart upload; verify content, metadata and tags at the destination | full | high |
| REPL-BKT-011 | Changes and deletes while replication is interrupted | As `REPL-BKT-006`, with a version delete, a delete marker and changed tags | extended | critical |
| REPL-BKT-012 | How long a change waits after an outage if nobody asks for it | As `REPL-BKT-006`, with six new files; then watch only the destination for up to 24 hours | extended | critical |

Replication tests must use dedicated buckets on both clusters, matching version prerequisites and documented compatibility. Active-active conflict tests require deterministic unique keys and must not assume last-writer-wins unless the applicable product behavior is documented. Network fault tests are extended-only and require explicit approval.

## 7. Profile selection

| Profile | Includes | Excludes |
|---|---|---|
| Smoke | Bucket/object CRUD, basic list, one multipart round-trip, basic tenant allow/deny, short replication write/read if configured | Object Lock compliance, IAM provisioning churn, large payloads, fault injection |
| Full regression | All supported applicable scenarios in sections 2–6 that pass profile prerequisites and risk gates, including feature combinations and permission checks | Destructive cluster-level fault injection; high-risk scenarios without per-run confirmation |
| Extended qualification | Configurable concurrency, long-running workloads, replication interruption/recovery, performance and resilience; explicitly approved Object Lock/retention scenarios on disposable profiles | Any action not explicitly enabled for the target environment and run |

The runner must calculate eligibility before execution. Unsupported/conditional capabilities without prerequisites must be visible as skipped/unsupported with reasons, not silently omitted.

Final cluster destruction is not a scenario or runner cleanup action. It is an operator-controlled teardown after reports and evidence have been exported and verified outside the clusters. Infrastructure disk sanitization is a separate procedure.

## 8. Required result record

Every scenario execution must persist:
- scenario ID and catalogue revision;
- run ID, start/end timestamps and attempt number;
- cluster alias(es), cluster fingerprint and AIStor version/build;
- mode/profile and prerequisite evaluation;
- credential role alias (never secret material);
- resource registry IDs and sanitized resource names;
- step-level operation, request ID, status, latency and sanitized error;
- assertions and postcondition evidence;
- retry/transient classification;
- cleanup result and orphaned-resource list;
- support classification at execution time and observed outcome.

## 9. Initial implementation order

1. Phase 1A framework-only `S3-OBJ-CRUD-FAKE-001`; it is not counted as AIStor API coverage.
2. S3-BKT-001, S3-OBJ-001 through 003, S3-OBJ-006 through a separately reviewed real S3 adapter.
3. S3-MPU-001 and 002.
4. IAM-TEN-002 and 003 using pre-provisioned tenant identities.
5. S3-VSN-001 through 003.
6. Conditional headers, tagging, checksums and presigned requests.
7. Object Lock and lifecycle.
8. Cross-cluster replication.
9. IAM provisioning, STS and extended qualification.

## 10. Open items before Phase 0C exit

- Validate exact AWS API-to-IAM action mappings.
- Expand scenarios for every explicitly supported API family.
- Define deterministic fixture payloads and key-name corpus.
- Freeze final test-case schema and stable ID policy.
- Decide which identity provider and KMS profiles are available.
- Confirm whether both clusters are dedicated qualification targets and whether replication changes are approved.
- Define maximum payload size, request rate, worker count and timeouts.
- Confirm Object Lock irreversible-test policy and retention windows.

## Revision history

The current revision is the last entry below; reports record it as `catalogue_revision`.

- 2026-12-24: Initial scenario catalogue created from the current AIStor operation/feature inventory and planned two-cluster topology. No cluster connectivity or topology verification has occurred.
- 2026-12-25: Owner-run S3 and read-only admin-info checks succeeded. Deployment-ID fingerprints differ; expected identity is not confirmed. The owner confirms topology counts (9/46 and 4/96 servers/drives) as expected, superseding the initial 4×4 assumption.
- 2026-12-26 (`2026-12-26.1`): Added framework-only `S3-OBJ-CRUD-FAKE-001`, with four required assertions and verified deletion.
- 2026-12-26 (`2026-12-26.3`): Added `S3-BKT-PROBE-001`, the only scenario allowed on a real cluster, with five required assertions.
- 2026-12-26 (`2026-12-26.4`): Replaced `S3-BKT-PROBE-001` with `S3-BKT-PROBE-002`, because AIStor did not store a tag sent with the create. Three required assertions. `S3-OBJ-CRUD-FAKE-001` also tags after the create.
- 2026-12-26 (`2026-12-26.5`): Added `S3-OBJ-CRUD-001`. On a real cluster it needs a passing `S3-BKT-PROBE-002` run on the same cluster and release.
- 2026-12-26 (`2026-12-26.6`): Built `S3-OBJ-002`, `S3-OBJ-004`, `S3-OBJ-006`, `S3-OBJ-008` and `S3-OBJ-010`, tested only against the local stand-in and not yet allowed on a real cluster. `S3-OBJ-008` has no date conditions yet, and `S3-OBJ-004` no choice of tags.
- 2026-12-26 (`2026-12-26.7`): After review, `S3-OBJ-008` compares content as well as status, and `S3-OBJ-006` follows pages to the end and checks the reported count.
- 2026-12-26: Batch A [passed](core-s3-plan.md#result-of-batch-a) once on `cl1miniossl`.
- 2026-12-26 (`2026-12-26.8`): Built `S3-MPU-001`, `S3-MPU-002`, `S3-MPU-003` and `S3-MPU-005`, tested only against the local stand-in and not yet allowed on a real cluster. `S3-MPU-003` does not cover long lists of parts.
- 2026-12-26 (`2026-12-26.9`): After review, a server fault no longer counts as a refusal in `S3-MPU-002` and `S3-MPU-005`.
- 2026-12-26: Batch B [passed](core-s3-plan.md#result-of-batch-b) once on `cl1miniossl`.
- 2026-12-26 (`2026-12-26.10`): After review, `S3-OBJ-004` and `S3-OBJ-008` check content apart from status and metadata, so that only wrong or lost data counts as a data failure. A stored file that cannot be found is recorded as a failed check in every test that reads one back.
- 2026-12-26 (`2026-12-26.11`): Built `S3-OBJ-005`, `S3-OBJ-007`, `S3-OBJ-009`, `S3-OBJ-011`, `S3-OBJ-012`, `S3-MPU-004` and `S3-MPU-006`, tested only against the local stand-in and not yet allowed on a real cluster. [What each leaves out](core-s3-plan.md#batch-c-edge-cases).
- 2026-12-26 (`2026-12-26.12`): After review, wrong content in `S3-OBJ-007`, `S3-OBJ-008` and `S3-OBJ-009` is recorded even if a later request fails. `S3-OBJ-011` no longer checks the error code. `S3-OBJ-012` reads the file itself if the link does not open, and its reading link names the headers that the write attempt sends.
- 2026-12-27: Batch C [ran](core-s3-plan.md#result-of-the-third-combined-run) once on `cl1miniossl`. `S3-OBJ-007` and `S3-MPU-006` failed, the other five passed.
- 2026-12-27 (`2026-12-27.1`): Built `IAM-TEN-002`, `IAM-TEN-003`, `IAM-TEN-004`, `IAM-TEN-005` and `IAM-TEN-009` with fixed users, tested only against the local stand-in and not yet allowed on a real cluster ([plan](tenant-isolation-plan.md)).
- 2026-12-27 (`2026-12-27.2`): After a review, these five no longer count a refusal of the framework's own requests, notice a refusal that took effect anyway, and check every credential before and after.
- 2026-12-27: These five [passed](tenant-isolation-plan.md#result) once on `cl1miniossl`.
- 2026-12-27 (`2026-12-27.3`): Built `S3-VSN-001`, `S3-VSN-002` and `S3-VSN-003`, tested only against the local stand-in and not yet allowed on a real cluster. They do not cover paused versioning, versions of tags, copies, uploads in parts, or long lists.
- 2026-12-27: After a review, `S3-VSN-001` reads all three versions, and `S3-VSN-002` and `S3-VSN-003` check the list, the metadata and the marker's ID before they delete. All three [passed](core-s3-plan.md#result-of-the-sixth-combined-run) once on `cl1miniossl`.
- 2026-12-27 (`2026-12-27.4`): Built `REPL-BKT-001`, `REPL-BKT-003` and the new `REPL-BKT-009`, tested only with two local stand-ins and refused on a real cluster ([what is missing](bucket-replication-plan.md#what-step-1-covers-so-far)).
- 2026-12-27 (`2026-12-27.5`): After a review, each file's five minutes start with its own write, late copies are compared, missing ones never make a check pass, and all three replication tests check the `REPLICA` mark. `REPL-BKT-003` waits for `COMPLETED` before its first delete.
- 2026-12-27 (`2026-12-27.6`): Built the new `REPL-BKT-010`, tested only with two local stand-ins. High-risk tests need a confirmation on real clusters; replication tests are still not allowed there.
- 2026-12-28 (`2026-12-28.1`): After a review, `REPL-BKT-003` also checks that the first cluster stops listing a permanently deleted version, and the replication tests refuse a rule that does not copy permanent deletes or names another target. The owner then allowed the four replication tests on real clusters, each run with its own confirmation.
- 2026-12-28: `REPL-BKT-001`, `REPL-BKT-003`, `REPL-BKT-009` and `REPL-BKT-010` [passed](bucket-replication-plan.md#result-of-step-1) once, from `cl1miniossl` to `cl2miniossl`.
- 2026-12-28 (`2026-12-28.2`): Built `REPL-BKT-006` and the new `REPL-BKT-011`, tested only with two local stand-ins and [not allowed on a real cluster at first](bucket-replication-plan.md#outage-tests). `REPL-BKT-006` disables a login instead of interrupting the network.
- 2026-12-28 (`2026-12-28.3`): After a review, both outage tests need fast copies before the outage, ask the first cluster nothing before the five minutes are over, and report at the top how the copies arrived. `REPL-BKT-011` also compares the new file and looks at every change once more at the end. The owner then allowed both on real clusters. Both [passed](bucket-replication-plan.md#result-of-the-outage-tests) once, but one change in each arrived only after the first cluster was asked about the files.
- 2026-12-28 (`2026-12-28.4`): Built the new `REPL-BKT-012`, tested only with two local stand-ins and [not allowed on a real cluster at first](bucket-replication-plan.md#the-longer-test). The reports of all outage tests now say when each change arrived.
- 2026-12-29 (`2026-12-29.1`): After a review of `REPL-BKT-012`, single errors no longer end its wait, and the times are stored after every look. The owner then allowed it on real clusters. It [passed](bucket-replication-plan.md#result-of-the-longer-test) six times: all 36 files arrived by themselves, within 201 seconds in the first run and 50 in the others.
- 2026-12-29 (`2026-12-29.2`): Built `IAM-TEN-008`, `IAM-TEN-010` and `IAM-TEN-011` with one more fixed user, tested only against the local stand-in and not yet allowed on a real cluster ([plan](tenant-credentials-plan.md)). Added `IAM-TEN-012`; `IAM-TEN-006` now covers groups only.
- 2026-12-29 (`2026-12-29.3`): After a review of the three tests: a key now lives 16 minutes, because AIStor refuses 15, and the login with a wider policy must work in its own tenant. Two results are inconclusive: clocks that differ, and a request for another user that AIStor ignores.
- 2026-12-29: The owner allowed `IAM-TEN-008`, `IAM-TEN-010` and `IAM-TEN-011` on a real cluster. All three [passed](tenant-credentials-plan.md#result-of-part-a) once on `cl1miniossl`. `run-all` now includes them and takes about 35 minutes longer; without `tenant-c` in the profile they are skipped.
- 2026-12-29 (`2026-12-29.4`): Built `IAM-TEN-006`, `IAM-TEN-007` and `IAM-TEN-012` with a separate tool for the changes ([plan](tenant-credentials-plan.md#what-was-built-for-part-b)), tested only against the local stand-in and not yet allowed on a real cluster. All three are now `critical`.
- 2026-12-29 (`2026-12-29.5`): After a review of `IAM-TEN-006`, `IAM-TEN-007` and `IAM-TEN-012`: what the tool's own cleanup causes is never a result, and changed lists of other users are inconclusive. `IAM-TEN-006` also checks that the user's own policy ends.
- 2026-12-29 (`2026-12-29.6`): After two more reviews of these three: a request that fails after the tool ended is inconclusive, whatever AIStor answered, and the tool checks the cluster again before each step.
- 2026-12-29: The owner allowed `IAM-TEN-012` on a real cluster. It [passed](tenant-credentials-plan.md#result-of-iam-ten-012) once on `cl1miniossl`. Each run still needs its own confirmation.
- 2026-12-29: The owner allowed `IAM-TEN-006` and `IAM-TEN-007` on a real cluster too. `IAM-TEN-006` [passed](tenant-credentials-plan.md#result-of-iam-ten-006) once on `cl1miniossl`.
- 2026-12-30: `IAM-TEN-007` [passed](tenant-credentials-plan.md#result-of-iam-ten-007) once on `cl1miniossl`. Revoking temporary logins was not tested, because it is not switched on there.
