# Multi-tenancy and IAM test strategy

The first tests, with exact users and policies, are in the [tenant isolation plan](tenant-isolation-plan.md). Access keys, temporary credentials and withdrawn permissions have [their own plan](tenant-credentials-plan.md); its first part passed on one cluster.

## 1. Model

The initial deployment uses logical tenants within a shared AIStor cluster. Tenant boundaries are enforced through IAM/PBAC policies that scope users and groups to dedicated buckets or prefixes. The framework must not assume that a tenant is a separate AIStor deployment.

Tenant count and per-tenant resource counts are configurable. The agreed production model gives each tenant separate buckets; shared-bucket prefixes are tested as a feature. See [ADR-0006](../decisions/ADR-0006-tenancy-and-identity.md).

## 2. Initial built-in IAM lab fixture

The first IAM test profile uses AIStor's built-in identity manager. It does not use Keycloak/OIDC.

This is a starter example, not a tenant limit. `tenant_count` is a runtime test input. Two tenants are the minimum needed to exercise cross-tenant isolation; larger runs generate the requested number. `users_per_tenant` is also configurable and may have per-tenant overrides.

Example runtime inputs:

```yaml
identity_fixture:
  provider: builtin
  tenant_count: 2
  users_per_tenant: 2
  username_email_template: "tenant{tenant}user{user}@example{tenant}.com"
```

This example generates usernames/emails `tenant1user1@example1.com`, `tenant1user2@example1.com`, `tenant2user1@example2.com`, and `tenant2user2@example2.com`. For a different run, changing `tenant_count` and `users_per_tenant` changes the generated identities without code changes. Tenant names and email-domain templates should be configurable too; the email string is only an identity attribute and the fixture sends no email.

Fixture rules:
- Generate one group, policy, and resource namespace per configured tenant, plus the configured users for that tenant.
- Create each user, group, policy, and test access key separately on each selected cluster. AIStor built-in identities are not assumed to synchronize between clusters.
- Use run-scoped bucket or prefix names. Never use the email address as a bucket, policy, or resource-ownership identifier.
- Create one tenant group and least-privilege policy per tenant. Group membership and policy attachment must be administrator-controlled.
- Use tenant-scoped SigV4 credentials for ordinary S3 requests. Keep setup credentials in the admin adapter and out of data-plane assertions.
- Keep passwords, access keys, secret keys, and session tokens outside source control and test reports.
- This fixture is a design contract only. It does not authorize creating users or other resources on the configured clusters.

## 3. Proposed generated topology

For each run, generate a configurable set of tenants (minimum two when cross-tenant isolation is selected). Each tenant may have:
- one tenant owner/admin identity (only if the chosen IDP and policy model support the intended role);
- multiple ordinary users;
- multiple restricted users;
- multiple application access keys/service accounts;
- multiple dedicated buckets or isolated prefixes;
- one or more policies and optional groups.

Names must include a run-specific namespace and avoid collision with customer resources.

## 4. Test dimensions

### Provisioning and lifecycle
- create/delete user;
- create/delete group and membership;
- create/update/delete policy;
- attach/detach policy;
- create/disable/rotate/delete application access key;
- create tenant buckets and optional prefix namespaces;
- verify cleanup and credential revocation behavior.

### Positive authorization
- permitted bucket listing;
- permitted object PUT/GET/HEAD/COPY/DELETE;
- permitted multipart operations;
- permitted version-specific operations;
- permitted tagging, retention, and lifecycle operations when assigned;
- allowed actions through group and service-account policy paths.

### Negative authorization and isolation
- cross-tenant bucket list/access;
- cross-tenant object read/write/delete/copy;
- access to versions and delete markers;
- discovery or manipulation of another tenant's multipart uploads;
- access to bucket policy, tagging, lifecycle, encryption, notification, and replication configuration;
- attempts to create or modify identities/policies outside granted scope;
- administrative API access;
- explicit Deny precedence over Allow;
- prefix escape and object-key edge cases.

### Credential lifecycle
- invalid key/secret;
- disabled/deleted identity;
- rotated credentials;
- expired/invalid STS token;
- session token omitted or mismatched;
- service-account inherited policy and additional restriction;
- policy update after credential creation.

### Resource governance
- quota behavior and reporting where enabled;
- request-rate/concurrency QoS where enabled;
- noisy-neighbor tests as optional qualification, not routine correctness checks.

## 5. Policy test matrix

For each test identity, test:
- read-only;
- write-only;
- read-write;
- list-only;
- bucket-scoped;
- prefix-scoped;
- group-inherited;
- explicit deny;
- multiple policy composition;
- condition-key behavior for each documented supported condition;
- denied S3 actions and denied administrative actions.

Maintain a separate allowlist of action names and condition keys supported by the target AIStor version. Do not assume every AWS IAM action or condition is implemented identically.

## 6. Expected security assertions

An unauthorized request must be denied and must not cause a side effect. Verify with an authorized observer that object contents, versions, tags, policies, and configuration remain unchanged.

Do not treat bucket invisibility and access denial as interchangeable; test the documented response semantics and ensure no information leak.

## 7. Identity-provider profiles

The current first-pass profile is AIStor built-in identity management. Defer Keycloak/OIDC until the OIDC test phase. LDAP/Active Directory and other providers remain separate profiles.

Keep external identity-provider administration separate from the core S3 suite. Do not reconfigure an enterprise identity provider as part of routine bucket/object tests.

## 8. Sources

- [AIStor Multi-Tenancy](https://docs.min.io/aistor/administration/multi-tenancy/)
- [AIStor Identity and Access Management](https://docs.min.io/aistor/administration/iam/)
- [AIStor Access Control with Policy Management](https://docs.min.io/aistor/administration/iam/access/)
