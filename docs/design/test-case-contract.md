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

## Test structure

A test consists of:
1. Preflight: verify target, credentials, prerequisites, and resource namespace.
2. Setup: create only registered test resources.
3. Action: execute the API or workflow.
4. Assertion: verify protocol response and independent state.
5. Negative side-effect check: where applicable, verify denied actions changed nothing.
6. Cleanup: remove only registered resources, respecting versioning and retention.
7. Evidence: persist sanitized request/response metadata and timings.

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

The example is a schema illustration, not executable configuration. Final field names and validation rules are to be decided before implementation.
