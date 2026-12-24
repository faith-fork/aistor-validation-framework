# AIStor Validation Framework

A documentation-first engineering project for validating MinIO AIStor S3 API behavior, platform features, security boundaries, multi-tenancy, replication, resilience, and release-to-release regressions.

## Project status

**Current milestone:** Phase 0B — AWS IAM metadata snapshot and normalization prepared for independent review
**Implementation status:** Not started
**Target platform:** MinIO AIStor on Linux bare metal
**Planned topology:** Two independent clusters, each intended to have 4 nodes and 4 drives per node (16 drives per cluster). The clusters are not yet configured or available; this topology is a plan, not a confirmed deployment.

The project remains documentation-first. The AWS S3 operation-name matrix and IAM authorization test design are committed on the architecture baseline. The Phase 0B AWS IAM metadata snapshot and generated inventory are prepared on a separate milestone branch for independent review. Implementation and destructive automation remain gated on completion and review of the full capability inventory and scenario design.

## Initial objectives

- Establish an evidence-based inventory of AWS S3 operations and MinIO AIStor's documented S3 API surface.
- Validate supported behavior with positive, negative, and state-verification scenarios.
- Exercise versioning, Object Lock, lifecycle, encryption, notifications, multipart operations, and checksums.
- Validate policy-based tenant isolation, user/group/service-account permissions, and credential lifecycle.
- Test bucket replication in active-passive and active-active configurations, and evaluate site replication separately.
- Produce repeatable smoke, full-regression, and optional extended-qualification runs.
- Preserve results and compare releases to identify regressions, behavior changes, and newly supported capabilities.

## Key principles

1. **Evidence before classification:** support status must cite versioned AIStor documentation or an observed, reproducible result.
2. **Unsupported is not failed:** distinguish unsupported, conditional, unknown, skipped, inconclusive, and failed behavior.
3. **API coverage is not behavior coverage:** report both independently.
4. **Least privilege:** ordinary S3 tests never use root credentials.
5. **Isolated test resources:** destructive tests operate only on framework-owned buckets, users, policies, and objects.
6. **No implicit production impact:** fault injection and extended qualification require explicit opt-in and a separately approved target.
7. **Reproducibility:** record product version, configuration profile, test-catalogue revision, client/SDK versions, timestamps, and evidence.
8. **No hidden assumptions:** two-way bucket replication, site replication, and application failover are separate capabilities and test tracks.

## Documentation map

The `architecture-baseline` branch is the active documentation workstream. It contains:
- Product requirements and scope
- Architecture and security boundaries
- Test-case, execution and reporting designs
- AWS S3 operation coverage matrix and AIStor evidence baseline
- AIStor feature, IAM, multi-tenancy and replication strategies
- Environment/configuration, roadmap and engineering handoff

## Initial deployment assumptions

| Item | Initial assumption |
|---|---|
| Product | MinIO AIStor |
| Deployment | Linux bare metal |
| Planned cluster layout | 4 nodes × 4 drives per cluster |
| Planned clusters | 2; not configured or available yet |
| Tenancy | Logical tenants enforced through policies |
| Tenant scale | Configurable |
| Replication | Active-passive and active-active |
| Execution modes | Smoke and full regression; extended qualification optional |
| Destructive scope | Dedicated framework-owned test resources only |

These are project inputs, not claims about every AIStor deployment. Actual versions, endpoints, identity providers, KMS, network topology, and feature entitlements must be captured per test environment.

## Status vocabulary

- `PASS`: expected behavior and postconditions verified.
- `FAIL`: documented/declared supported behavior did not meet the test contract.
- `UNSUPPORTED`: explicitly outside the tested product/version capability.
- `PARTIAL`: behavior is only partly supported or only some assertions passed.
- `SKIPPED`: intentionally not run due to profile, selection, or missing optional prerequisite.
- `INCONCLUSIVE`: evidence is insufficient to determine the outcome.
- `ERROR`: the framework itself could not execute or interpret the test reliably.

Do not turn an undocumented operation into `UNSUPPORTED` merely because one request returned an error. Investigate the error, prerequisites, permissions, and exact product version first.

## External references

- [AIStor S3 API Compatibility](https://docs.min.io/aistor/developers/s3-api-compatibility/)
- [AIStor Identity and Access Management](https://docs.min.io/aistor/administration/iam/)
- [AIStor Multi-Tenancy](https://docs.min.io/aistor/administration/multi-tenancy/)
- [AIStor Bucket Replication](https://docs.min.io/aistor/administration/replication/bucket-replication/)
- [AIStor Site Replication](https://docs.min.io/aistor/administration/replication/site-replication/)
- [AIStor Object Locking and Immutability](https://docs.min.io/aistor/administration/object-locking-and-immutability/)
- [AWS S3 API Operations](https://docs.aws.amazon.com/AmazonS3/latest/API/API_Operations_Amazon_Simple_Storage_Service.html)
- [AWS S3 Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html)

Documentation is version-sensitive. The links above are discovery references; every capability classification must record the exact source revision/access date and the AIStor release to which it applies.
