# ADR-0001: Documentation-first development

- **Status:** Accepted
- **Date:** 2026-12-23

## Context
The project spans S3 API compatibility, feature workflows, IAM, multi-tenancy, replication, resilience, and upgrade regression. Starting implementation before the capability model and safety boundaries are agreed risks building an incomplete or unsafe test runner.

## Decision
Complete and review the product requirements, architecture, capability inventory, test-case contract, execution model, reporting model, and engineering handoff before implementation.

## Consequences
- Initial repository activity is documentation-only.
- The capability inventory is a first-class project artifact.
- Implementation phases have explicit review gates.
- The initial inventory is marked as a seed until AWS operations have been exhaustively compared with AIStor documentation.

## Phase 1A scope clarification — 2026-12-26

The first framework-only fake-adapter vertical slice may be implemented while Phase 0B/0C approval and coverage work remains open. This validates profile handling, resource ownership, interruption recovery, evidence redaction, cleanup, and reporting without connecting to AIStor. It does not approve or replace any documentation gate for a real adapter or live cluster test. The slice's result is explicitly tagged `FAKE_ADAPTER`, and its documented support status remains `UNKNOWN`.
