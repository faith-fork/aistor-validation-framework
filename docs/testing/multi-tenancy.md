# Multi-tenancy and IAM test strategy

## 1. Model

The initial deployment uses logical tenants within a shared AIStor cluster. Tenant boundaries are enforced through IAM/PBAC policies that scope users and groups to dedicated buckets or prefixes. The framework must not assume that a tenant is a separate AIStor deployment.

Tenant count and per-tenant resource counts are configurable.

## 2. Proposed generated topology

For each run, generate a configurable set of tenants. Each tenant may have:
- one tenant owner/admin identity (only if the chosen IDP and policy model support the intended role);
- multiple ordinary users;
- multiple restricted users;
- multiple application access keys/service accounts;
- multiple dedicated buckets or isolated prefixes;
- one or more policies and optional groups.

Names must include a run-specific namespace and avoid collision with customer resources.

## 3. Test dimensions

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

## 4. Policy test matrix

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

## 5. Expected security assertions

An unauthorized request must be denied and must not cause a side effect. Verify with an authorized observer that object contents, versions, tags, policies, and configuration remain unchanged.

Do not treat bucket invisibility and access denial as interchangeable; test the documented response semantics and ensure no information leak.

## 6. Identity-provider profiles

Support separate profiles for:
- AIStor built-in identity manager;
- LDAP/Active Directory;
- OIDC;
- other documented identity providers only when configured.

Identity-provider administration is external to the core S3 suite. The framework should consume preconfigured provider settings rather than reconfigure an enterprise IDP.

## 7. Sources

- [AIStor Multi-Tenancy](https://docs.min.io/aistor/administration/multi-tenancy/)
- [AIStor Identity and Access Management](https://docs.min.io/aistor/administration/iam/)
- [AIStor Access Control with Policy Management](https://docs.min.io/aistor/administration/iam/access/)
