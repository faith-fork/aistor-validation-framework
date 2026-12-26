# Components and responsibility boundaries

## Component responsibilities

| Component | Owns | Must not own |
|---|---|---|
| CLI | User intent, profile and target selection | Secret persistence or test logic |
| Configuration loader | Schema validation and environment resolution | Logging secret values |
| Secret provider | Runtime credential retrieval | Writing secrets into reports |
| Catalogue | Capability and test metadata | Runtime credentials |
| Planner | Dependencies, prerequisites, selection | S3 request execution |
| Orchestrator | Run lifecycle, scheduling, cancellation | Product-specific assertions |
| S3 adapter | SigV4 requests and response capture | Tenant provisioning through admin APIs |
| Admin adapter | AIStor-specific setup and inspection | Claiming S3 API coverage |
| Assertion library | Semantic and state checks | Mutating target resources except explicit test actions |
| Resource registry | Ownership, lifecycle, cleanup eligibility | Broad wildcard cleanup |
| Evidence collector | Sanitized diagnostics and timings | Secret or payload leakage |
| Result store | Runs and results within the [7-day evidence limit](../design/results-and-reporting.md#32-access-retention-and-deletion), plus decision records | Rewriting historical outcomes |
| Reporter | Presentation and exports | Recomputing raw test semantics |
| Comparator | Cross-run matching and delta classification | Comparing incompatible runs as if equivalent |

## Adapter strategy

### S3 adapter
Use a maintained AWS SDK (initial candidate: boto3/botocore) for normal S3 operations. Add a signed low-level HTTP path for behaviors where exact wire-level control is required, such as conditional headers, malformed requests, unusual query combinations, or response-header inspection. SDK success alone is not proof of protocol behavior.

### AIStor administration adapter
Use documented AIStor administrative interfaces for test setup, identity provisioning, replication configuration, and inspection when those operations are not S3 APIs. Keep this adapter separate from S3 test coverage.

### Identity and external services
Identity-provider, KMS, notification-target, and load-balancer integrations are optional environment capabilities. Their prerequisites must be declared. The framework must not silently reconfigure external services.

## Concurrency and isolation

Parallel execution is allowed only when test resource namespaces are independent and the target operation is safe to parallelize. Tests that modify shared bucket configuration, identity policy, replication rules, or global settings must declare exclusive resource locks.

## Failure domains

A run must distinguish:
- product/API failure;
- unmet test prerequisite;
- environment/connectivity failure;
- credential or authorization setup failure;
- framework execution error;
- cleanup failure.

This prevents an unreachable cluster from generating hundreds of misleading API failures.
