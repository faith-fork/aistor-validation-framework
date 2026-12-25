# Environment and configuration contract

## 1. Environment profiles

An environment profile identifies two or more AIStor clusters and their permitted test scope. Secrets are referenced by alias and resolved at runtime.

## 2. Required cluster attributes

- stable cluster alias;
- S3 endpoint URL;
- TLS verification policy and optional CA bundle reference;
- administrative endpoint/connection alias, if used;
- credential aliases by role;
- expected AIStor edition and optional version constraint;
- cluster topology metadata (nodes, drives, deployment mode);
- approved environment classification (lab, qualification, staging);
- permitted test profiles and risk level.

## 3. Optional feature attributes

- identity provider type and test-user provisioning capability;
- KMS/encryption capability;
- notification target aliases;
- replication peer alias and network validation;
- quota/QoS configuration;
- S3 Express/RDMA profile flags;
- external metrics source alias.

Do not infer feature availability solely from a configured endpoint. Preflight must verify it.

## 4. Configuration principles

- Validate configuration against a versioned schema.
- Do not store plaintext credentials in the repository.
- Allow separate credentials for admin setup and tenant S3 traffic.
- Support different endpoints and TLS settings per cluster.
- Make concurrency, timeout, retry, payload-size, and cleanup limits explicit.
- Default to safe, low-impact values.
- Require explicit opt-in for extended qualification and high-risk operations.

## 5. Runtime IAM fixture inputs

The built-in IAM test profile must accept tenant and user counts at run time. `tenant_count` is not a compile-time constant. `users_per_tenant` may be a default count with per-tenant overrides. Identity templates generate unique tenant and user names; username and email can use the same generated value. Two tenants are required only when the selected scenario asserts cross-tenant isolation.

Illustrative test-run inputs:

```yaml
identity_fixture:
  provider: builtin
  tenant_count: 2
  users_per_tenant: 2
  username_email_template: "tenant{tenant}user{user}@example{tenant}.com"
```

The final field names and accepted template tokens are part of the versioned run-profile schema, not an implementation decision hidden in test code.

## 6. Example environment profile (illustrative, non-secret)

```yaml
environment:
  name: lab-aistor-pair
  classification: qualification
  clusters:
    - alias: cluster-a
      s3_endpoint: https://a.example.invalid
      admin_credential_ref: secret://lab/cluster-a/admin
      tenant_credential_ref: secret://lab/cluster-a/tenant
      topology:
        servers: 9
        drives_total: 46
    - alias: cluster-b
      s3_endpoint: https://b.example.invalid
      admin_credential_ref: secret://lab/cluster-b/admin
      tenant_credential_ref: secret://lab/cluster-b/tenant
      topology:
        servers: 4
        drives_total: 96
  limits:
    max_workers: 8
    max_object_size_bytes: 1073741824
    request_timeout_seconds: 30
    cleanup_required: true
```

This is a conceptual example. The final schema, secret URI mechanism, and admin adapter are implementation decisions still to be reviewed.
