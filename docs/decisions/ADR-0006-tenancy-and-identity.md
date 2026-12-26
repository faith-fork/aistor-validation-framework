# ADR-0006: Tenancy by identity policy, with one Keycloak claim provider

- **Status:** Tenancy, separate buckets and MinIO KMS accepted by the owner on 2026-12-26. The Keycloak layout is **proposed, and deferred to the Keycloak stage**.
- **Date:** 2026-12-26

## Context

Tenants share bare-metal, systemd-managed clusters. Customers may bring their own Active Directory (AD) or use the operator's. Keycloak is deployed separately.

AIStor documentation, consulted 2026-12-26 through search results rather than a full page review, states:

- tenants are [users or groups with policies scoped to their buckets or prefixes](https://docs.min.io/aistor/administration/multi-tenancy/);
- bucket-level policy is the mechanism for [anonymous access](https://docs.min.io/aistor/reference/cli/mc-anonymous/);
- [only one OIDC provider per deployment can assign policies through a claim](https://docs.min.io/aistor/administration/iam/access/oidc-access/); other providers use one role policy for all their users;
- AIStor [assigns every policy the claim names, including administrative ones](https://docs.min.io/aistor/administration/iam/identity/keycloak-identity/).

Confirm each statement against the documentation for the release under test.

## Decision

1. Isolation rests on policies attached to users and groups. Bucket policies are tested as a feature, not relied on as the tenant boundary.
2. Each tenant gets its own buckets. Tenant, user and bucket counts are run inputs with no built-in maximum.
3. Built-in users are tested first, then Keycloak.
4. **Proposed:** one shared Keycloak realm connects the operator's AD and each customer's AD, and is the single claim-based provider. The policy claim comes from an operator-controlled mapping, never from an attribute or group a customer's AD administrator can edit.
5. The key manager is MinIO KMS.

6. The framework must not hard-code a realm layout. Identity-provider configuration must allow one shared realm or separate realms. Nothing for this is built in Phase 1A or 1B.

## To settle at the Keycloak stage

- **Federation or brokering.** User federation reads a directory such as AD over LDAP, so Keycloak needs network access to it. Identity brokering sends the user to the customer's own login service, for example over OIDC or SAML. They differ in who holds passwords, how groups arrive and how quickly a disabled user loses access. "Connected" above does not choose between them.
- Impact of one realm error or compromise on every customer.
- Username and group collisions, and customer onboarding and offboarding.

## Consequences

- The Keycloak phase needs attack tests: a customer AD user or administrator tries to obtain another tenant's policy or an administrative policy by changing groups, attributes or usernames.
- It also needs offboarding tests: how long sessions and access keys keep working after an AD user is disabled.
- Identical usernames in two customer ADs must not collide.
- Separate buckets still share one cluster-wide bucket namespace. Test what a tenant can learn from name conflicts.
- A shared realm concentrates risk. If that is unacceptable, realms per customer would each need a role policy, which removes per-user policies.
