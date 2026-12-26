# Qualification plan: stages and release gate

**Status:** Direction agreed with the owner on 2026-12-26. Nothing here has run against AIStor.

## Purpose

Test every S3 operation and the platform features around it on AIStor, compare the behavior with AWS documentation, and repeat the suite for each AIStor release before production is upgraded. Verified results later feed the production design reference, technical service guide and user guide.

## Stage order

The order matters because some changes are hard or impossible to undo.

| Stage | Scope | Why here |
|---|---|---|
| 1 | Tenancy with built-in users, then core S3, on each cluster | Everything later depends on isolation and basic S3 |
| 2 | Versioning, Object Lock, lifecycle, notifications, quotas | Single-cluster features |
| 3 | MinIO KMS and encryption; repeat affected stage 1–2 tests | AIStor documents that [backend encryption cannot be disabled once enabled](https://docs.min.io/aistor/reference/aistor-server/settings/server-side-encryption/) |
| 4 | Keycloak and AD; repeat the tenancy tests | Requires the [ADR-0006](../decisions/ADR-0006-tenancy-and-identity.md) layout |
| 5 | Bucket replication, one-way then two-way | Primary production replication method |
| 6 | Site replication | Lower priority; needs [the same identity provider and version on every site, and data on only one](https://docs.min.io/aistor/administration/replication/site-replication/) |

Stage 6 requires emptying one cluster. That is an operator action, never framework cleanup.

## Owner inputs recorded on 2026-12-26

| Topic | Answer |
|---|---|
| AWS reference | AWS documentation only |
| `cl1miniossl`, `cl2miniossl` | Dedicated lab clusters with nothing to preserve; may be destroyed after validation |
| Key manager | MinIO KMS |
| Tenancy | Separate buckets; no fixed limit on users or buckets |
| Production replication | Primarily bucket replication |
| Upgrade blockers | The three listed below |
| Evidence retention | At most 7 days, except recovery files for unfinished cleanup, release decision summaries and deletion records |
| Runner | One host per cluster |
| High-risk confirmation | Expires after 60 minutes |
| Real adapter | May use `boto3` |

This statement is not a runtime safety control. Before any cluster write, an operator must record a separate attestation for each cluster in the profile.

## Release gate

An AIStor release is blocked for production by any of:

1. a tenant-isolation failure;
2. a data-integrity failure, including replicated or encrypted data;
3. a core S3 scenario that passed on the previous release and now fails.

New differences from AWS, newly unsupported operations and incomplete runs need review, but do not block on their own. A run with unresolved cleanup is not a clean run. Only a run with `run_status: COMPLETED` can support a release.

## What a release run includes

- A baseline run on the current release, no more than 7 days before the comparison, using the same scenarios, profile and catalogue revision.
- **Upgrade persistence:** data written on the old release stays readable and correct, including versions, retention, legal holds, tags and encrypted objects.
- **Mixed versions:** replication while the clusters briefly run different releases. AIStor requires [matching versions](https://docs.min.io/aistor/administration/replication/bucket-replication/bucket-replication-requirements/), so this characterizes upgrade-window risk rather than supported behavior.
- **New features:** existing tests cannot find them. Compare the release notes and API compatibility page with the previous snapshot, and add catalogue entries.

## Areas still needing scenarios

- Access after an AD user is disabled.
- Audit log content for allowed and denied requests.
- TLS certificate rotation.
- Behavior while MinIO KMS or Keycloak is unavailable.
- Client compatibility: AWS CLI, boto3 and the AWS Java SDK.
