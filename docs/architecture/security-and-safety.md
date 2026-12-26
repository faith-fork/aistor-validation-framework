# Security and safety architecture

## 1. Security objectives

- Prevent cross-tenant access and privilege escalation.
- Keep root and administrative credentials out of ordinary S3 test execution.
- Protect credentials and object payloads in logs and reports.
- Ensure destructive operations are limited to framework-owned test resources.
- Make all administrative mutations auditable.
- Fail closed when target identity or resource ownership is uncertain.

## 2. Credential classes

| Credential class | Intended use |
|---|---|
| Cluster administrator | Initial test resource provisioning and approved admin inspection |
| Tenant administrator | Tenant-specific user/policy setup when supported |
| Tenant application user | Normal S3 positive tests |
| Restricted tenant user | Negative authorization tests |
| Replication identity | Replication configuration/operation where required |
| External IDP/KMS identity | Only in suites configured for those integrations |

The framework must never use root credentials for ordinary customer-like S3 tests. Prefer short-lived credentials where the configured identity provider supports them.

## 3. Secret handling

- Resolve credentials at runtime from environment variables, protected files, or a supported secret manager.
- Do not commit secrets, sample real credentials, or store them in YAML checked into Git.
- Redact Authorization headers, secret keys, session tokens, passwords, presigned URL query credentials, and sensitive request bodies.
- Reports should identify a credential alias, not the credential value.
- Ensure exception traces and SDK debug logs cannot leak signed headers.

## 4. Resource ownership model

Every created resource is registered with:
- run ID;
- cluster ID;
- resource type and name;
- creating test;
- creation timestamp;
- expected cleanup operation;
- current lifecycle state;
- cleanup result.

Cleanup is permitted only when the registry proves the resource belongs to the framework. Unknown resources are never deleted.

## 5. Destructive-operation policy

Allowed in routine runs only against registered test resources:
- object PUT/overwrite/delete;
- multipart initiate/abort/complete;
- bucket configuration changes on framework-owned buckets;
- creation/deletion of framework-owned test users, policies, and groups (changing anything the run did not create is [deferred](../design/execution-and-dependencies.md#changing-existing-configuration));
- test bucket deletion after safe emptiness and retention checks.

Not allowed in routine runs:
- deleting or modifying customer resources;
- changing root credentials;
- changing global IDP/KMS configuration;
- cluster-wide site replication setup/removal;
- shutting down nodes or removing disks;
- changing production load balancer or DNS configuration.

High-risk scenarios—including Object Lock compliance retention, legal-hold interactions, replication of locked objects, cross-cluster configuration changes, and infrastructure fault tests—require a dedicated disposable qualification environment, an operator attestation that customer data/workloads needing preservation are absent, a separate per-run confirmation, and a preflight checklist. The `DISPOSABLE` profile value alone is not approval.

Framework cleanup and final environment teardown are separate. The framework deletes only registered resources when product semantics allow it. Compliance-retained objects that cannot safely be deleted are recorded as intentionally retained or as cleanup failures; the framework never shortens retention or removes a legal hold merely to make cleanup succeed. Before teardown, export and verify reports and sanitized evidence outside all target clusters. Only the operator controls final cluster destruction. Disk sanitization is a separate infrastructure procedure.

## 6. Tenant isolation security assertions

Negative tests must assert denial, not merely failure. They should verify the expected error family and confirm that no side effect occurred. Cross-tenant tests should cover bucket listing, object access, versions, multipart upload discovery, tags, retention, policy mutation, and administrative endpoints where applicable.

## 7. Safe failure behavior

- Abort setup if target fingerprints do not match the selected environment.
- Refuse to run if the configured endpoint resolves to an unapproved target.
- Stop cleanup if resource ownership is missing or ambiguous.
- Treat cleanup failures as first-class results.
- Persist scenario outcome and cleanup outcome independently; a passing test with failed cleanup is not a clean run.
- Never retry a non-idempotent destructive action without determining whether the prior attempt took effect.
