# Test-case contract

Every automated test case must be declarative and reviewable before execution.

## Required fields

| Field | Purpose |
|---|---|
| id | Stable unique test identifier |
| title | Short human-readable name |
| domain | API/feature/security/replication/etc. |
| capability_ids | Capabilities exercised |
| operations | APIs or admin operations invoked |
| profiles | smoke, full, extended |
| risk | low, medium, high, critical |
| prerequisites | Required product/configuration/identity state |
| required_roles | Credential aliases and permissions |
| resources | Resources created or mutated |
| steps | Ordered actions |
| assertions | Response and state postconditions |
| expected_negative_result | Expected denial/error, if negative test |
| cleanup | Safe cleanup contract |
| timeout | Per-step or overall timeout |
| evidence | Required sanitized artifacts |
| references | Specification and product documentation |

### Risk levels

Use the highest level that applies. If unsure, choose the higher one.

| Level | A scenario is at this level if it can |
|---|---|
| low | Change only resources it created, all of which it can delete at once |
| medium | Create identities, policies or credentials, or leave its own resources behind for a limited time |
| high | Affect another run or tenant, cause heavy load, create data that cannot be deleted before a retention date, or change replication |
| critical | Change cluster-wide settings, KMS keys or identity providers, stop nodes or disks, or risk data the run did not create |

High and critical need the [per-run confirmation](execution-and-dependencies.md#high-risk-confirmation). A reviewer who did not write the scenario checks the level.

## Test structure

A test consists of:
1. Preflight: verify target, credentials, prerequisites, and resource namespace.
2. Setup: create only registered test resources.
3. Action: execute the API or workflow.
4. Assertion: verify protocol response and independent state.
5. Negative side-effect check: where applicable, verify denied actions changed nothing.
6. Cleanup: remove only registered resources, respecting versioning and retention.
7. Evidence: persist sanitized request/response metadata and timings.

## Run-safety and outcome contract

At execution time, evaluate target identity, credential-role prerequisites, environment disposition, risk approval, and resource namespace independently. Persist the preflight result and reason for every blocked or skipped scenario. A configured alias or successful connectivity check is not proof of expected cluster identity or credential scope.

Before a remote create/mutation, persist a resource-ownership intent. Bind each registry entry to the run ID, verified cluster identity, test ID, resource type/name, intended cleanup, and lifecycle state. Refuse deletion when ownership is absent or ambiguous. Changing configuration the run did not create is [deferred](execution-and-dependencies.md#changing-existing-configuration). Reconcile uncertain operations after interruption before retrying.

Every test result stores separate fields for documented support, observed execution, AWS parity ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md); `UNKNOWN` unless every check cites an AWS page), and cleanup. None overwrites another. A `DOCUMENTED_SUPPORTED` claim may coexist with a failed test. A passed test may coexist with failed cleanup. Observed behavior may differ from AWS while the test passes. Reports must preserve every field and must not call the latter a clean run.

Evidence must be redacted before it is persisted. Store request/response metadata, relevant nonsensitive headers, request IDs, timing, assertions, and references to sanitized artifacts; do not retain secret headers, signed query values, credentials, or object bodies by default. Required campaign evidence must be exported and verified outside the clusters before operator-controlled teardown.

The environment profile declares `PRESERVATION_REQUIRED` by default. `DISPOSABLE` requires an operator attestation that customer data/workloads needing preservation are absent. High-risk/critical scenarios need a separate per-run confirmation. Neither setting authorizes the runner to destroy a cluster.

## Assertion principles

- Assert exact semantics, not only HTTP status.
- Validate response fields, headers, XML/JSON bodies, object bytes, checksums, metadata, and version IDs as relevant.
- For asynchronous replication, poll documented status and verify destination state within a bounded timeout.
- Avoid arbitrary fixed sleeps where a state-based poll is possible.
- Treat eventual consistency and asynchronous behavior according to documented product semantics.
- A negative test passes only when the operation is denied as expected and no unauthorized side effect occurred.

## Idempotency and retries

Each step declares whether it is idempotent and whether retry is safe. For non-idempotent actions, inspect state before retrying. The framework must not turn transient errors into duplicate resources or repeated destructive operations.

## Example (conceptual)

```yaml
id: S3-OBJ-PUT-001
title: PutObject creates readable object
domain: object
capability_ids:
  - S3-PUT-OBJECT
profiles: [smoke, full]
risk: low
prerequisites:
  - framework-owned bucket exists
required_roles:
  - tenant_writer
steps:
  - action: PutObject
    assertions:
      - response_success
      - returned_version_id_recorded_if_present
  - action: HeadObject
    assertions:
      - content_length_matches
      - metadata_matches
  - action: GetObject
    assertions:
      - payload_sha256_matches
cleanup:
  - delete_registered_object_versions
```

The scenario example remains illustrative, not executable configuration. Its declarative test-case schema and validation rules remain open and are separate from the initial JSON environment-profile validator used by the Phase 1A fake adapter.
