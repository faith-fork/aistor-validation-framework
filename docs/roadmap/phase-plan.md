# Roadmap and delivery phases

The roadmap is intentionally documentation-first. Each phase has an explicit review gate.

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0A | Product scope and architecture baseline | Requirements, boundaries, safety model reviewed |
| 0B | Complete capability inventory | AWS operation catalogue compared with AIStor compatibility docs; IAM action/resource/condition-key inventory; ambiguous operations tracked; evidence/version model defined |
| 0C | Scenario and coverage design | Stable test IDs, prerequisites, assertions, profiles, risk and operation/action mappings reviewed |
| 0D | Execution, results and reporting design | Run lifecycle, result schema, history and comparison approved |
| 0E | Engineering handoff | Decisions, open questions, acceptance criteria and implementation plan approved |
| 1 | Framework skeleton and configuration | CLI, config validation, secret references, run metadata |
| 2 | Core S3 smoke suite | Bucket/object CRUD, list, multipart basics, evidence and cleanup |
| 3 | API and feature regression | Versioning, Object Lock, checksums, conditional requests, lifecycle, encryption, notifications |
| 4 | IAM and multi-tenancy | Tenant provisioning and cross-tenant isolation matrix |
| 5 | Bucket replication | One-way and two-way replication, convergence, recovery |
| 6 | Reporting and regression | Durable history, HTML/JSON/CSV, release comparison |
| 7 | Extended qualification | Performance and approved fault scenarios |
| 8 | Expansion | Site replication, batch replication, optional RDMA/S3 Express profiles, other interfaces |

## Phase gates

No phase starts solely because the previous document exists. The exit criteria must be reviewed and accepted. Implementation PRs should be small, independently reviewable, and tied to approved requirements/test IDs.

## Phase 0B progress

- **Completed:** AWS S3 operation-name comparison; explicit AIStor documented support/unsupported states and unknowns; separate S3 Express and Object Lambda profiles; IAM authorization schema and test-pattern design.
- **Completed in committed milestones:** preserved AWS's machine-readable S3 Service Authorization snapshot with provenance and checksum; generated normalized actions, resources, condition keys, documented dependencies, and operation mappings; corrected authorizer semantics and action classification; added reproducible tooling and validation tests.
- **Still open:** the repository does not record the final independent review decision; establish AIStor-specific action, resource and condition-key support from release-specific evidence; complete remaining capability and scenario evidence listed below.

## Phase 0C progress

- **Drafted:** initial stable-ID scenario catalogue for bucket/object, multipart, versioning, Object Lock, lifecycle, tenancy and cross-cluster replication; profile and risk guidance; result evidence contract.
- **Current IAM fixture:** built-in AIStor users with runtime-configurable `tenant_count` and `users_per_tenant`; the two-tenant example is only the minimum cross-tenant isolation fixture. Keycloak/OIDC is deferred.
- **Still open:** review scenario IDs and coverage; add scenarios for all supported API families; qualify API/action mappings for AIStor; finalize test-case schema and deterministic fixtures. No framework skeleton exists yet, so fake-adapter implementation follows the Phase 0C/0D design gates.

## Codex execution strategy

Codex local is the preferred environment for repository engineering and direct cluster integration tests, because it can use the user's local toolchain and approved cluster connectivity. ChatGPT remains the product/research/design review workspace. The [Codex execution playbook](../operations/codex-execution-playbook.md) defines the handoff and safety controls.

The owner reports `cl1miniossl` and `cl2miniossl` aliases. On 2026-12-25, local authenticated `mc ls <alias>/` and operator-authorized read-only `mc admin info --json <alias>/` checks succeeded for both. The admin-info report has different deployment-ID fingerprints (`a3034e8f97866bc1`, `3f9fdbeddebfd7cd`), supporting that the aliases reach distinct deployments; expected cluster identities have not been independently matched. Both report version field `2026-09-19T17:05:25Z` and commit ID `cea38c7e83d1ebafea7b9b5d1be53878deaa9772`. The owner confirms the reported topology—9 servers/46 drives and 4 servers/96 drives—is expected and supersedes the initial 4×4 planning assumption. AIStor edition and identity-provider/KMS/replication configurations remain unverified. No cluster writes were authorized or performed.

## Initial priority

Record the Phase 0B independent review outcome if it has not already been captured, then complete Phase 0C/0D contracts for built-in IAM fixtures and safe cleanup. Use fake adapters for orchestration tests before live provisioning. Do not create cluster users or other resources until the qualification profile, setup credential, tenant credential scope, namespace, limits and cleanup contract are approved.
