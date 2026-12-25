# Engineering handoff

## Project identity

- Repository: `faith-fork/aistor-validation-framework`
- Product: MinIO AIStor validation framework
- Base branch: `architecture-baseline`
- Current implementation branch: `phase-0b-iam-classification-correction`
- Current milestone: Phase 0B IAM metadata corrections committed; Phase 0C scenario design and review remain open
- Implementation status: not started

## Problem being solved

Build a reusable framework to validate S3 API behavior and AIStor features, logical tenant isolation, cross-cluster replication, resilience, and release-to-release regression across two planned bare-metal AIStor clusters.

## Current architecture decisions and planning assumptions

- Target edition: MinIO AIStor.
- Topology: the initial 4 nodes × 4 drives per cluster assumption is superseded. The owner confirms the observed counts as expected: `cl1miniossl` has 9 servers/46 drives and `cl2miniossl` has 4 servers/96 drives. Their admin-info deployment-ID fingerprints differ; expected identities remain to be matched.
- Tenancy: policy-enforced logical tenants.
- Tenant count: configurable.
- Replication: active-passive and active-active bucket replication; site replication is a separate deployment-wide track.
- Identity provider: start with AIStor built-in local users for IAM tenant tests. Keycloak/OIDC is deferred to the OIDC phase; no AIStor identity-provider configuration has been changed.
- Execution: smoke and full regression selectable; extended qualification optional.
- Destructive tests: dedicated framework-owned test users, buckets, objects, and policies only.
- Approach: documentation-first; implementation follows review of the complete capability inventory and design gates.
- Collaboration: Codex local for repository engineering and direct integration testing; ChatGPT for product decisions, research, architecture and independent review.

## Work completed in current pass

- Added AWS S3 operation-name matrix comparing the AWS catalogue against the AIStor compatibility reference.
- Preserved explicit support states and marked absent/ambiguous entries UNKNOWN.
- Separated S3 Express/directory buckets and S3 Object Lambda from the standard S3 profile.
- Added IAM action/resource/condition-key qualification design.
- Added initial scenario catalogue covering core S3, multipart, versioning, Object Lock, lifecycle, tenancy and cross-cluster replication.
- Added Codex execution playbook with read-only reconnaissance first and explicit cluster safety controls.
- Updated documentation index and roadmap.

## Phase 0B IAM metadata milestone

- Preserved the official AWS S3 service-reference JSON snapshot and its source URL, UTC retrieval timestamp and SHA-256 in `data/aws-service-reference/`.
- Added deterministic generation of normalized AWS S3 actions, resource types, condition keys, action dependencies when supplied, and operation-to-action mappings under `generated/iam/`.
- Added automated tests for source integrity, reproducibility, operation coverage and unknown mapping handling.
- This is AWS reference metadata only. It does not establish AIStor IAM support or behavior.
- On 2026-12-25, the owner ran authenticated `mc ls <alias>/` and read-only `mc admin info --json <alias>/`; both exited 0 for both aliases. The sanitized admin report recorded version field `2026-09-19T17:05:25Z` and commit ID `cea38c7e83d1ebafea7b9b5d1be53878deaa9772` on both; deployment-ID fingerprints differ. It reported 9 servers/46 drives for `cl1miniossl` and 4 servers/96 drives for `cl2miniossl`. Credential scope was attested by the operator but not independently verified. AIStor edition, expected identities and identity-provider/KMS/replication configuration remain unknown.
- Keep the intended two-cluster, 4-node × 4-drive-per-cluster layout explicitly planned until independently verified.

## Architecture direction

- Python is the initial language candidate, not yet a frozen implementation decision.
- boto3/botocore is the initial S3 SDK candidate.
- A low-level SigV4 HTTP path may be needed for exact wire-level tests.
- AIStor Admin API/CLI integration must remain separate from S3 API coverage.
- A versioned catalogue drives selection, prerequisites, assertions, and reporting.
- Store run history and compare equivalent test cases across versions.
- API coverage, IAM action coverage and behavioral scenario coverage must be reported separately.

## Critical constraints

- Do not use root credentials for ordinary S3 tests.
- Do not run destructive operations outside registered framework-owned resources.
- Do not perform automatic node/disk fault injection.
- Site replication setup is high impact and has special initial-state, identity-provider, version, and network prerequisites; use disposable/approved environments.
- Never classify an unlisted operation as unsupported without evidence.
- Preserve raw/sanitized evidence and distinguish product failures from environment, network, identity or framework errors.
- First Codex cluster activity is read-only. Cluster write testing requires a verified qualification profile and explicit approval.

## Immediate next tasks

1. Ensure the independent final review outcome for the AWS S3 authorization snapshot, provenance, generated inventory and API mapping is recorded; do not infer sign-off from the implementation commits.
2. Finalize the built-in IAM runtime inputs (`tenant_count`, `users_per_tenant`, and identity templates); two tenants are the minimum isolation fixture, not a limit.
3. Define the test resource namespace, admin setup credential, tenant-scoped S3 credentials, and cleanup contract.
4. Add fake-adapter tests for provisioning orchestration, tenant allow/deny, group inheritance, and cleanup ownership before live cluster provisioning.
5. Defer Keycloak/OIDC until its dedicated test phase. KMS and replication remain separate feature tracks.
6. Qualify generated AWS mappings against AIStor documentation/build evidence and expand scenarios for supported API families; track unknowns without inferring unsupported behavior.
7. Implement the framework skeleton after the review gates.

## Open decisions

- Exact AIStor release/build and license/feature entitlements under test.
- Keycloak OIDC endpoint, TLS trust and realm/client profile for AIStor integration.
- Whether KMS is configured and which encryption modes are in use.
- Exact S3 and administrative endpoint layout and TLS trust model.
- Whether both clusters are dedicated qualification environments.
- Required object-size/concurrency bounds for full regression.
- Notification target technology.
- Historical result retention and database choice.
- Whether site replication can be tested on dedicated empty clusters.

## Handoff rule

The next engineer should read the repository README and this handoff first, then review the architecture, safety model, capability matrix, scenario catalogue and Codex playbook. Do not begin cluster writes or implementation by guessing unresolved decisions.
