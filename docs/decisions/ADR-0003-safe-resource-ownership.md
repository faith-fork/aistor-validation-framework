# ADR-0003: Enforce test-resource ownership and safe cleanup

- **Status:** Accepted
- **Date:** 2026-12-23

## Context
The framework performs destructive operations such as object deletion, bucket cleanup, policy changes, and identity removal. The target clusters may host resources outside the test framework.

## Decision
Every created resource must be registered with the run ID, cluster, resource type, name, creator test, and cleanup state. Cleanup is allowed only for registered resources whose ownership can be proven. Routine tests must not target customer resources.

## Consequences
- Cleanup is explicit and auditable.
- Unknown resources are never deleted.
- Cleanup failure is reported separately from test outcome.
- Cluster-wide changes and infrastructure fault injection require separate approval and environment controls.
