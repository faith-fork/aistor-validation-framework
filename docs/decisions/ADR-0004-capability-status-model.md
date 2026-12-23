# ADR-0004: Separate documented support from observed test outcomes

- **Status:** Accepted
- **Date:** 2026-12-23

## Context
AIStor documentation identifies a supported S3 API subset, explicit unsupported operations, and documented differences. Documentation may also omit operations or change over time. Runtime results alone do not establish the vendor's support position.

## Decision
Store documented support classification and observed test outcome as separate fields. Use explicit states for documented supported, documented unsupported, documented difference, conditional, observed supported, observed unsupported, unknown, and not applicable. Never infer unsupported solely from absence in a list.

## Consequences
- Reports can show documentation-versus-runtime conflicts.
- New product versions can add capabilities without corrupting prior history.
- Inventory completeness can be measured separately from test execution coverage.
