# Roadmap and delivery phases

The roadmap is intentionally documentation-first. Each phase has an explicit review gate.

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0A | Product scope and architecture baseline | Requirements, boundaries, safety model reviewed |
| 0B | Complete capability inventory | AWS operation catalogue compared with AIStor compatibility docs; IAM action/resource/condition-key inventory; ambiguous operations tracked; evidence/version model defined |
| 0C | Scenario and coverage design | Test IDs, prerequisites, assertions, profiles and risk reviewed |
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

- **Completed in this pass:** exhaustive operation-name comparison against the AWS S3 API Operations page available on 2026-12-23; explicit AIStor documented support/unsupported states and unknowns; separate S3 Express and Object Lambda profile treatment; IAM authorization inventory schema and test-pattern design.
- **Still open:** snapshot and normalize the AWS S3 Service Authorization JSON; resolve ambiguous/unknown API operations with release-specific evidence; build detailed behavior scenarios and API-to-IAM action mappings; capture AIStor-specific action/condition support.
- **Gate:** Phase 0B remains in progress until the open items above are reviewed and the evidence snapshot is reproducible.

## Initial priority

Continue Phase 0B with the machine-readable IAM authorization inventory and scenario-level coverage. Do not start implementation until the capability inventory and design gates have been reviewed and accepted.
