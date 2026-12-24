# Engineering handoff

## Project identity

- Repository: `faith-fork/aistor-validation-framework`
- Product: MinIO AIStor validation framework
- Base branch: `architecture-baseline`
- Milestone branch: `phase-0b-iam-authorization-metadata`
- Current milestone: Phase 0B — AWS IAM authorization metadata snapshot and normalization
- Implementation status: not started

## Problem being solved

Build a reusable framework to validate S3 API behavior and AIStor features, logical tenant isolation, cross-cluster replication, resilience, and release-to-release regression across two planned bare-metal AIStor clusters.

## Current architecture decisions and planning assumptions

- Target edition: MinIO AIStor.
- Planned topology: two independent clusters, each intended to be 4 nodes × 4 drives. Neither cluster is currently configured or available; identities and topology are unverified.
- Tenancy: policy-enforced logical tenants.
- Tenant count: configurable.
- Replication: active-passive and active-active bucket replication; site replication is a separate deployment-wide track.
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
- Read-only reconnaissance found no configured/available AIStor targets; do not attempt connectivity until cluster aliases and designated discovery credentials are supplied and reviewed.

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

1. Independently review the AWS S3 authorization snapshot, provenance, generated inventory and API mapping.
2. Qualify the generated AWS mappings against AIStor documentation/build evidence and expand scenarios for all supported API families; track unknowns without inferring unsupported behavior.
3. Freeze the test-case schema, deterministic fixtures, environment schema and dry-run planner.
4. Configure and verify the planned qualification clusters and designated discovery identities before any cluster connectivity.
5. Implement the framework skeleton only after the review gates.

## Open decisions

- Exact AIStor release/build and license/feature entitlements under test.
- Built-in identity provider versus LDAP/AD/OIDC (or multiple profiles).
- Whether KMS is configured and which encryption modes are in use.
- Exact S3 and administrative endpoint layout and TLS trust model.
- Whether both clusters are dedicated qualification environments.
- Required object-size/concurrency bounds for full regression.
- Notification target technology.
- Historical result retention and database choice.
- Whether site replication can be tested on dedicated empty clusters.

## Handoff rule

The next engineer should read the repository README and this handoff first, then review the architecture, safety model, capability matrix, scenario catalogue and Codex playbook. Do not begin cluster writes or implementation by guessing unresolved decisions.
