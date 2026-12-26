# Execution lifecycle and dependency model

## Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> Requested
    Requested --> Preflight
    Preflight --> Planned: valid target and inputs
    Preflight --> Aborted: unsafe or invalid
    Planned --> Provisioning
    Provisioning --> Running
    Provisioning --> Cleanup
    Running --> Verifying
    Verifying --> Recording
    Recording --> Cleanup
    Cleanup --> Completed
    Cleanup --> CompletedWithCleanupErrors
    Running --> CancelRequested
    CancelRequested --> Cleanup
    Aborted --> [*]
    Completed --> [*]
    CompletedWithCleanupErrors --> [*]
```

## Preflight

- Confirm cluster endpoints and cluster identities.
- Capture AIStor version/build and relevant topology metadata.
- Validate credentials without exposing them.
- Validate required feature prerequisites.
- Validate that the target environment is approved for the selected profile.
- Check existing run namespace collisions.
- Confirm sufficient free test namespace and configured workload limits.
- Refuse high-risk suites unless explicitly enabled.

Preflight evaluates documented support, runtime prerequisites, permission evidence, and environment safety independently. A missing prerequisite produces a visible skip/abort reason; it does not change a documented support classification.

## Resource ownership and recovery

Before issuing a create or mutation request, persist an ownership intent containing run ID, verified cluster identity, scenario ID, resource type, deterministic run-scoped name, and intended cleanup action. After the response, persist the returned identifiers and observed lifecycle state. Cleanup is allowed only for registry entries whose cluster identity and ownership state match the active run. Unknown or unregistered resources are never deleted.

Registry lifecycle states must distinguish at least `CREATE_INTENT`, `CREATE_CONFIRMED`, `DELETE_INTENT`, `DELETE_CONFIRMED`, `RETAINED_INTENTIONALLY`, `CLEANUP_FAILED`, and `STATE_UNKNOWN`. Phase 1A adds `NOT_CREATED`, `NOT_OWNED` (the name belongs to someone else) and `MISSING` (removed by something else). A name alone does not prove ownership: a delete also requires the run's ownership marker on the remote resource. On restart, reconcile remote state against the registry before resuming. Do not blindly repeat a non-idempotent create or delete when the prior request may have succeeded. Persist the scenario outcome and cleanup outcome separately.

## Environment disposition and high-risk gates

An environment marked `DISPOSABLE` requires a recorded operator attestation that no customer data or workloads requiring preservation are present. The profile also records the attestor and UTC time. High-risk scenarios require a separate per-run confirmation naming the environment/profile and selected risk scope. Both checks fail closed if absent or stale. These controls do not authorize cluster destruction by the framework.

For final teardown, the framework first exports and verifies required reports and sanitized evidence to storage outside all target clusters. The runner never destroys a cluster or sanitizes its disks. The operator performs cluster destruction; infrastructure owners handle disk sanitization separately.

## Dependency graph

Examples:
- Object version tests require a bucket and versioning enabled.
- Object Lock tests require versioning and an Object Lock-capable bucket/configuration.
- Replication tests require two clusters, versioned buckets, compatible AIStor versions, network reachability, and configured replication permissions.
- Site replication requires its own preflight: peer version compatibility, same identity provider/configuration, appropriate empty-site initial-state requirements, load balancer/reverse-proxy endpoints, and bidirectional connectivity.
- STS tests require the relevant identity provider and flow configuration.
- SSE-KMS tests require a configured, reachable KMS and valid key permissions.

## Scheduling

- Tests may run in parallel only when resources and configuration are isolated.
- Bucket configuration mutation, policy mutation, replication-rule changes, and identity lifecycle tests should use exclusive locks on affected resources.
- Per-cluster concurrency and request rate must be configurable.
- Replication tests must not share buckets unless the scenario explicitly tests interaction.

## Timeouts and retries

Use bounded timeouts at connection, request, scenario, and replication-convergence levels. Retry only operations declared retry-safe. Preserve every attempt in evidence. A retry that succeeds after an initial failure should be reported as a transient/retried outcome, not silently as a clean pass.

## Cancellation

Cancellation stops scheduling new tests, signals active tests to reach a safe boundary, and invokes scoped cleanup. Do not interrupt a non-idempotent operation in a way that leaves unknown state without recording it.

If the process or host exits unexpectedly, the next invocation marks in-flight operations `STATE_UNKNOWN`, performs read-only reconciliation using the registry and verified cluster identity, then either resumes a safe idempotent step, cleans a confirmed owned resource, or stops for operator review. It must not report the scenario as cleanly completed while cleanup remains unresolved.
