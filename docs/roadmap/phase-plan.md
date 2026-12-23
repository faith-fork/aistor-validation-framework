# Roadmap and delivery phases

The roadmap is intentionally documentation-first. Each phase has an explicit review gate.

| Phase | Deliverable | Exit criteria |
|---|---|---|
| 0A | Product scope and architecture baseline | Requirements, boundaries, safety model reviewed |
| 0B | Complete capability inventory | AWS operation catalogue compared with AIStor compatibility docs; unknowns tracked |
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

## Initial priority

The immediate work is Phase 0B: finish the full AWS S3 API comparison and AIStor capability classification. The current S3 inventory document is a seed, not a completed catalogue.
