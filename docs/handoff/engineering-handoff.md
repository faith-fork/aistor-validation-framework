# Engineering handoff

## Project identity

- Repository: `faith-fork/aistor-validation-framework`
- Product: MinIO AIStor validation framework
- Current branch: `architecture-baseline`
- Current milestone: Phase 0B/0C — capability and scenario inventory
- Implementation status: not started

## Problem being solved

Build a reusable framework to validate S3 API behavior and AIStor features, logical tenant isolation, cross-cluster replication, resilience, and release-to-release regression across two bare-metal AIStor clusters.

## Confirmed decisions

- Target edition: MinIO AIStor.
- Initial topology: two clusters, each expected to be 4 nodes × 4 drives.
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

1. Use Codex to inspect the repository and perform read-only reconnaissance of both AIStor clusters.
2. Snapshot the AWS S3 Service Authorization JSON with retrieval date and SHA-256.
3. Generate normalized IAM action, resource-type and condition-key inventories, including permission-only actions.
4. Map API operations to all required IAM actions where AWS publishes them.
5. Expand scenarios to all supported API families and review stable IDs.
6. Freeze test-case schema, deterministic fixtures, environment schema and dry-run planner.
7. Implement framework skeleton only after the review gates.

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
