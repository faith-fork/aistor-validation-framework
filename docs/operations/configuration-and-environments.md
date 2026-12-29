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
- expected cluster identity and the authoritative source used to match a discovered identity;
- environment disposition (`PRESERVATION_REQUIRED` by default, or `DISPOSABLE` with the attestation described below);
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
- Treat environment disposition as an operator-supplied safety assertion, not a fact the runner can infer from an alias or topology.

## 4.1 Disposable environment attestation and high-risk approval

`environment_disposition: DISPOSABLE` is valid only when an operator records that the environment contains no customer data or workloads requiring preservation. Record the attestor identity, UTC time, and profile revision. If the attestation is absent, stale for the profile revision, or invalid, treat the environment as `PRESERVATION_REQUIRED` and refuse high-risk scenarios.

The profile contract requires these fields when `DISPOSABLE` is selected:

```yaml
environment:
  profile_revision: qualification-profile-v2
  environment_disposition: DISPOSABLE
  clusters:
    - alias: cluster-a            # other cluster fields omitted
      expected_identity: deployment-a
      disposable_attestation:     # required separately on every cluster
        cluster_identity: deployment-a
        attested_by: operator-alias
        attested_at_utc: "2026-12-26T12:00:00Z"
        profile_revision: qualification-profile-v2
        profile_content_sha256: <output of the profile-digest command>
        no_customer_data_or_preservation_workloads: true
```

The example is illustrative and is not an attestation for the current clusters. One cluster's attestation never applies to the other. The digest covers the whole profile except the attestations, so any later edit invalidates it. The time must be UTC. Times up to five minutes ahead are accepted, to allow for clock differences between machines; anything later is refused.

`environment.runner_id_sha256` names the only host allowed to use the profile. It is optional for a simulation and required for a real target; see [one runner host per cluster](../design/execution-and-dependencies.md#one-runner-host-per-cluster).

The Phase 1A validator accepts JSON only. It refuses unknown fields, duplicate fields and any credential reference that is not a plain `fake://` or `secretref://` path.

Every high-risk or critical scenario also requires a separate per-run confirmation tied to the selected environment profile, cluster identities, scenario/risk set, and run ID. It is valid for 60 minutes and for one run; the [execution design](../design/execution-and-dependencies.md#high-risk-confirmation) defines every rule. The confirmation is evidence of operator approval; it does not grant the framework permission to destroy a cluster. No scenario may infer approval from the `DISPOSABLE` label alone.

Before operator-controlled final cluster destruction, export and verify the required machine-readable and human-readable reports and sanitized evidence to storage outside all target clusters. The framework never performs cluster destruction or disk sanitization.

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

See [`examples/fake-environment.json`](../../examples/fake-environment.json), which the validator accepts.

### Profile for a real cluster

Start from the example, keep it outside the repository, and change these fields:

| Field | Value |
|---|---|
| `test_identity_alias` | The same `secretref://NAME` as below |
| `environment.name`, `profile_revision` | Your own labels. They appear in the report |
| `clusters` | Exactly one cluster, for Phase 1B |
| `clusters[0].alias` | The cluster's name, for example `cl1miniossl` |
| `clusters[0].endpoint` | `https://` and a host, with an optional port. Nothing else |
| `clusters[0].ca_bundle` | Only if the certificate is not publicly trusted: absolute path of a PEM file |
| `clusters[0].expected_identity` | The deployment ID, confirmed by the owner |
| `clusters[0].credentials` | Only `"tenant": "secretref://NAME"`. This is the private file `/root/.config/aistor-validation/NAME.json` |
| `clusters[0].tenant_users` | Optional, for the [tenant isolation tests](../testing/tenant-isolation-plan.md): `tenant-a`, `tenant-b`, `tenant-a-reader` and `tenant-a-keeper`, each a `secretref://NAME` with its own credential, whose access key is `avf-` plus that name. Name all four or leave the field out. A fifth, `tenant-c`, is optional and only for the [tests of access keys and temporary credentials](../testing/tenant-credentials-plan.md) |
| `runner_id_sha256` | Output of `runner-id` on this host |
| `environment_disposition` | `DISPOSABLE`, with the cluster's attestation. Add the attestation last: `profile-digest` prints the digest it needs |

The credential file must contain only `access_key` and `secret_key`. The file and its directory must be private to the runner account.

To qualify a disposable profile, an operator must explicitly change the disposition and provide a profile-bound attestation. Do not put real customer or personal data in the attestation; an operator identity and timestamp are sufficient for audit linkage.
