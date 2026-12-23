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
