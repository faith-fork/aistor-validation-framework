# AIStor Validation Framework

A documentation-first engineering project for validating MinIO AIStor S3 API behavior, platform features, security boundaries, multi-tenancy, replication, resilience, and release-to-release regressions.

## Project status

**Current milestone:** Phase 1B is closed; building the [core S3 tests](docs/testing/core-s3-plan.md); the Phase 0C review gate remains open
**Implementation status:** Phase 1A fake-adapter slice independently approved ([record](docs/reviews/phase-1a-independent-review.md)); the S3 adapter is approved. 26 small scenarios can run on a real cluster behind [several checks](docs/guides/operator-guide.md#run-the-probe-on-a-real-cluster); 24 passed and two showed accepted differences from AWS, with the same result on [both clusters](docs/testing/core-s3-plan.md#result-on-the-second-cluster) and one AIStor release ([first two](docs/testing/phase-1b-entry-plan.md#evidence), [everyday objects](docs/testing/core-s3-plan.md#result-of-batch-a), [multipart uploads](docs/testing/core-s3-plan.md#result-of-batch-b))
**Target platform:** MinIO AIStor on Linux bare metal
**Observed topology:** The owner confirms the reported counts as expected: `cl1miniossl` has 9 servers and 46 drives; `cl2miniossl` has 4 servers and 96 drives. This supersedes the initial 4-node × 4-drive-per-node planning assumption. Admin-info deployment fingerprints differ, while expected human-readable cluster identities remain to be matched.

Phase 0B AWS IAM metadata normalization, mapping and classification corrections are committed in the branch ancestry, and Phase 0B is independently approved for AWS metadata only ([record](docs/reviews/phase-0b-0d-review-brief.md)). AWS metadata does not establish AIStor behavior. Read-only S3 and `mc admin info` checks succeeded through `cl1miniossl` and `cl2miniossl` when run locally. The admin-info report shows different deployment-ID fingerprints and matching version/build fields; the owner confirms the reported topology counts are expected. Expected identities, AIStor edition, credential roles and feature configurations remain unverified. The Phase 1A fake-adapter slice exercises orchestration only; live cluster mutations remain separately gated.

## Initial objectives

The agreed test stages and the rule for blocking an AIStor upgrade are in the [qualification plan](docs/testing/qualification-plan.md).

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

## Run the fake-adapter slice

This command validates the example two-cluster profile, then runs one PutObject → GetObject → HeadObject → DeleteObject scenario against an simulated cluster stored in a local file. It does not contact AIStor or prove product compatibility.

```sh
python3.11 -m venv .venv && .venv/bin/python -m pip install boto3==1.45.8   # once
.venv/bin/python -m aistor_validation run \
  --profile examples/fake-environment.json \
  --output-dir .local/runs
```

The run writes `run.json`, `report.html`, `registry.json`, `evidence.json`, and `run-state.json` under `.local/runs/<run-id>/`. Finish an interrupted run with the `reconcile` command. See the [operator guide](docs/guides/operator-guide.md) for results, exit codes and recovery, and the [developer guide](docs/guides/developer-guide.md) to change the code. The profile contains fake credential references only. The sample targets are fake deployment identities and must not be replaced with live cluster endpoints for this milestone.

Run all repository tests with:

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## Documentation map

The `architecture-baseline` branch is the reviewed architecture base. Current work proceeds on dedicated milestone branches. The repository contains:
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
| Initial cluster layout assumption | 4 nodes × 4 drives per cluster; superseded by the owner-confirmed observed counts below |
| Cluster aliases | `cl1miniossl`, `cl2miniossl`; available in current Codex `mc` configuration |
| Owner-confirmed cluster 1 | 9 servers, 46 drives; deployment-ID fingerprint `a3034e8f97866bc1` |
| Owner-confirmed cluster 2 | 4 servers, 96 drives; deployment-ID fingerprint `3f9fdbeddebfd7cd` |
| Observed server version field | `2026-09-19T17:05:25Z` on both; commit ID `cea38c7e83d1ebafea7b9b5d1be53878deaa9772` |
| S3 access | Authenticated `ListBuckets` succeeded through both aliases on 2026-12-25 |
| Tenancy | Logical tenants enforced through policies |
| Identity provider | Built-in AIStor users for the current IAM test track; Keycloak OIDC deferred |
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
