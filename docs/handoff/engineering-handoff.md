# Engineering handoff

## Project identity

- Repository: `faith-fork/aistor-validation-framework`
- Product: MinIO AIStor validation framework
- Current branch: `architecture-baseline`
- Current milestone: Phase 0B — capability inventory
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

## Work completed in the current pass

- Added an AWS S3 operation-name matrix comparing the AWS catalogue against the AIStor compatibility reference.
- Preserved explicit supported/unsupported states and marked absent or ambiguous entries as UNKNOWN rather than inferring lack of support.
- Separated S3 Express/directory buckets and S3 Object Lambda from the standard S3 profile.
- Added the IAM action/resource/condition-key qualification design, including tenant-isolation and least-privilege test patterns.
- Updated the documentation index and Phase 0B exit criteria.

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
- Preserve raw/sanitized evidence and distinguish product failures from environment/framework errors.

## Immediate next tasks

1. Snapshot the AWS S3 Service Authorization JSON with retrieval date and SHA-256.
2. Generate normalized IAM action, resource-type and condition-key inventories, including permission-only actions.
3. Map API operations to all required IAM actions where AWS publishes the mapping.
4. Resolve ambiguous/unknown API operations against release-specific AIStor evidence.
5. Expand the feature matrix into stable test scenarios and profile prerequisites.
6. Review test-case IDs, test selection, execution lifecycle and result schema.
7. Close open architecture decisions before Phase 1 implementation.

## Open decisions

- Exact AIStor release/build and license/feature entitlements under test.
- Built-in identity provider versus LDAP/AD/OIDC (or multiple profiles).
- Whether KMS is configured and which encryption modes are in use.
- Exact S3 and administrative endpoint layout and TLS trust model.
- Whether both clusters are disposable qualification environments.
- Required object-size/concurrency bounds for full regression.
- Notification target technology.
- Historical result retention and database choice.
- Whether site replication can be tested on dedicated empty clusters.

## Handoff rule

The next engineer should read the repository README and this handoff first, then review the architecture and capability inventory. Do not begin implementation by guessing unresolved decisions.
