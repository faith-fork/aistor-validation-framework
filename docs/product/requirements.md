# Product requirements

**Status:** Draft baseline for review  
**Product:** AIStor Validation Framework  
**Target:** MinIO AIStor, Linux bare metal

## 1. Problem statement

A storage operator needs repeatable evidence that an AIStor deployment continues to implement the S3 operations and storage behaviors relied on by applications and tenants. A service-health check or a handful of successful PUT/GET calls cannot establish API compatibility, policy isolation, versioning correctness, Object Lock behavior, replication correctness, or release-to-release stability.

The framework will execute a versioned catalogue of API-level and workflow-level tests against two AIStor clusters, preserve evidence, and compare results across releases.

## 2. Goals

1. Inventory the AWS S3 API surface and classify AIStor behavior with source and version evidence.
2. Test supported APIs through the S3 protocol, not only through administrative CLI commands.
3. Test end-to-end workflows and postconditions, not merely HTTP success codes.
4. Validate IAM/PBAC and logical tenant isolation across users, groups, service accounts, buckets, and prefixes.
5. Validate versioning, Object Lock, lifecycle, encryption, notifications, multipart operations, checksums, and conditional requests.
6. Validate cross-cluster bucket replication in one-way and two-way configurations; assess site replication as a separate deployment-wide feature.
7. Provide smoke, full-regression, and separately opt-in extended qualification profiles.
8. Store immutable run history and compare releases to identify regressions, improvements, and behavior changes.
9. Generate human-readable and machine-readable reports with actionable failure evidence.

## 3. Initial environment assumptions

- Two independent AIStor clusters are available.
- Current owner-confirmed lab topology: `cl1miniossl` has 9 servers/46 drives and `cl2miniossl` has 4 servers/96 drives. These are environment facts, not framework-wide topology limits.
- The initial 4-node × 4-drive-per-node assumption is superseded for the current lab targets.
- Tenant count, users per tenant, buckets per tenant, and object workload sizes are configurable.
- Tenancy is logical and enforced by policy restrictions; it is not assumed to be a separate deployment per tenant.
- Cluster A and Cluster B may be used for replication testing.
- Exact AIStor version/build, topology, endpoints, identity provider, TLS, KMS, and feature configuration are environment inputs and must be discovered or declared at run time.

## 4. Functional requirements

### FR-01 — Capability catalogue
Maintain API operations, feature capabilities, support classification, prerequisites, permissions, test coverage, evidence, version applicability, and source references.

### FR-02 — S3 protocol execution
Execute S3 requests using an SDK and, where necessary, a lower-level signed HTTP client to test exact headers, query parameters, XML payloads, and error responses.

### FR-03 — State verification
After mutating operations, verify state through independent reads and/or follow-up operations. Examples include HeadObject/GetObject after PutObject and GetBucketVersioning after PutBucketVersioning.

### FR-04 — IAM and tenancy
Create isolated framework-owned test identities and resources. Exercise positive and negative policy cases using non-root credentials.

### FR-05 — Replication
Support one-way bucket replication, two-way bucket replication, and a separately scoped site-replication qualification track. Record replication status and lag rather than assuming immediate convergence.

### FR-06 — Execution profiles
Support selectable smoke and full-regression profiles. Extended qualification is optional and must require explicit operator selection.

### FR-07 — Safety
All destructive S3 operations are restricted to framework-created resources. Cluster-wide changes, site-replication setup, node shutdown, disk fault injection, and other infrastructure-impacting actions are excluded from routine execution and require a separately approved procedure.

### FR-08 — Results and history
Persist test outcomes, timestamps, target identity, product build, client versions, catalogue revision, inputs, evidence, and cleanup outcome.

### FR-09 — Regression comparison
Compare equivalent test IDs and compatible profiles across runs. Distinguish regression, improvement/newly supported behavior, unchanged behavior, changed expectations, and non-comparable results.

### FR-10 — Reports
Generate HTML, JSON, and CSV outputs. Report API coverage and scenario coverage separately.

## 5. Non-functional requirements

- Reproducible runs and deterministic test data.
- Configurable timeouts, retry policy, concurrency, and workload limits.
- Secret-safe logging; no plaintext secret keys or session tokens in reports.
- Clear resource ownership and cleanup tracking.
- Test isolation and safe parallelism.
- Extensible catalogue without requiring framework rewrites.
- Traceability from requirement to capability to test to result.
- No assumption that a request returning 2xx proves semantic correctness.

## 6. Acceptance criteria for the first usable release

- A user can configure two cluster endpoints and credentials without putting secrets in source control.
- A smoke profile can execute against framework-owned resources and clean them up.
- A full profile can execute all selected, enabled test cases.
- Unsupported, unknown, skipped, inconclusive, and failed outcomes are distinct.
- Every result includes test ID, expected behavior, observed behavior, and evidence.
- Reports identify API coverage and scenario coverage.
- A later run can be compared with a baseline run, without overwriting it, while both are within the 7-day evidence limit.
- No test can target a bucket or identity not registered as framework-owned.
