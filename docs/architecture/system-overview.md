# System architecture overview

**Status:** Proposed logical architecture; Phase 1A fake-adapter prototype started, while real S3 and administrative adapters remain deferred.

## 1. Design goals

- Keep test definitions independent from execution mechanics.
- Separate S3 protocol tests from MinIO administrative provisioning.
- Make cluster A/B roles configurable rather than hard-coded.
- Keep test execution safe, auditable, and reproducible.
- Make the capability catalogue the source of test selection and reporting metadata.
- Preserve run history and compare results across AIStor builds.

## 2. Logical architecture

```mermaid
flowchart TB
    CLI[CLI / Operator] --> ORCH[Test Orchestrator]
    CONFIG[Environment & Secret Provider] --> ORCH
    CATALOG[Capability & Test Catalogue] --> ORCH
    ORCH --> PLAN[Planner / Dependency Resolver]
    PLAN --> EXEC[Test Execution Engine]
    EXEC --> S3[S3 Protocol Adapter]
    EXEC --> ADMIN[AIStor Admin Adapter]
    EXEC --> VERIFY[Assertions & State Verification]
    S3 --> A[AIStor Cluster A]
    S3 --> B[AIStor Cluster B]
    ADMIN --> A
    ADMIN --> B
    VERIFY --> A
    VERIFY --> B
    EXEC --> EVIDENCE[Evidence Collector]
    EVIDENCE --> STORE[Run Store / History]
    STORE --> REPORT[HTML / JSON / CSV Reports]
    STORE --> DIFF[Regression Comparator]
    DIFF --> REPORT
```

## 3. Major subsystems

1. **CLI and configuration:** selects environment, profile, suite, concurrency, and safety options.
2. **Catalogue:** stores API definitions, support classifications, scenarios, dependencies, risk, and references.
3. **Planner:** resolves prerequisites, test ordering, resource requirements, and exclusions.
4. **Orchestrator:** creates a run, schedules tests, tracks state, handles cancellation, and coordinates cleanup.
5. **S3 adapter:** performs signed S3 requests and exposes raw response details.
6. **AIStor admin adapter:** performs only required setup/inspection using supported AIStor administration interfaces.
7. **Assertions:** verifies response contract and resulting object/bucket/identity state.
8. **Evidence collector:** captures sanitized request metadata, response status/headers/body excerpts, timing, and follow-up verification.
9. **Run store:** stores catalogue revision, environment fingerprint, results, and evidence references.
10. **Reporter/comparator:** produces reports and release-to-release deltas.

## 4. Two-cluster model

The environment model contains named clusters, not fixed source/destination variables. A test can declare roles such as origin, destination, peer, or both. Replication suites assign roles according to the selected topology.

Each cluster has an S3 endpoint and a separately configured administrative connection. Credentials are resolved at runtime from a secret provider and are never persisted in plain text in the run database.

## 5. Execution profiles

- **Smoke:** short critical-path checks, low data volume, minimal resource creation.
- **Full regression:** all enabled supported/conditional scenarios whose prerequisites are satisfied.
- **Extended qualification:** long-running, high-volume, performance, recovery, and explicitly approved fault tests.

The profile is a selector, not a different test implementation. Each test declares the profiles in which it participates.

## 6. Architectural invariants

- S3 tests use S3 APIs.
- Administrative setup is not counted as S3 API coverage.
- A test must have explicit preconditions, actions, assertions, cleanup, and evidence.
- Test resources are namespaced by run ID and tracked before use.
- Root credentials are restricted to setup tasks that cannot be performed otherwise; tenant behavior is always tested with tenant credentials.
- No automatic infrastructure fault injection in smoke or ordinary full regression.
- Test results are immutable; corrections create a new run or annotated interpretation.
