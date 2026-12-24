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
- **Completed in this milestone:** preserved AWS's machine-readable S3 Service Authorization snapshot with provenance and checksum; generated normalized actions, resources, condition keys, documented dependencies, and operation mappings; added reproducible tooling and validation tests.
- **Still open:** independently review the AWS snapshot and mapping; establish AIStor-specific action, resource and condition-key support from release-specific evidence; complete remaining capability and scenario evidence listed below.

## Phase 0C progress

- **Drafted:** initial stable-ID scenario catalogue for bucket/object, multipart, versioning, Object Lock, lifecycle, tenancy and cross-cluster replication; profile and risk guidance; result evidence contract.
- **Still open:** review scenario IDs and coverage; add scenarios for all supported API families; qualify API/action mappings for AIStor; finalize test-case schema and deterministic fixtures.

## Codex execution strategy

Codex local is the preferred environment for repository engineering and direct cluster integration tests, because it can use the user's local toolchain and approved cluster connectivity. ChatGPT remains the product/research/design review workspace. The [Codex execution playbook](../operations/codex-execution-playbook.md) defines the handoff and safety controls.

The initial repository-only reconnaissance is complete. The planned clusters are not configured or available, so their identity, versions, topology, credentials and features remain unverified. Do not attempt cluster connectivity until a separate test-environment profile identifies the targets and approved discovery identities. No cluster writes are authorized until a separate test-environment profile and risk approval exist.

## Initial priority

Complete the remaining Phase 0B/0C evidence and scenario mapping. Do not begin cluster connectivity or write tests until the planned clusters are configured, their identities and credential roles are verified, and the namespace, limits and cleanup contract are approved.
