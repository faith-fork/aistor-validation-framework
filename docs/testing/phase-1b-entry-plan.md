# Phase 1B entry plan: one narrow, real interaction

**Status:** the probe (`S3-BKT-PROBE-001`) ran once on `cl1miniossl` on 2026-12-26 ([result](#result-of-the-first-run)). This document does not authorize another run.

Phase 1B proves that the safety model holds on a real cluster. It is not a feature phase.

## Entry gates, in order

1. A reviewer who did not write Phase 1A approves it, and the findings are resolved.
2. Phase 0B and Phase 0D are independently approved.
3. Each cluster has its own recorded attestation, and its expected identity is matched to an authoritative source.
4. The owner authorizes the run, naming the cluster and the credential alias. It is a dedicated credential, not root or admin, limited to `avf-` buckets and stored only on the runner host ([rule 6](../design/execution-and-dependencies.md#one-runner-host-per-cluster)).
5. *Built on `phase-1b-safety-foundations`; needs independent review.* Terminal output redacts the resolved credential values, not only recognized shapes, and a test proves it.
6. *Built on the same branch; needs independent review.* The [contracts marked "Phase 1B"](../design/execution-and-dependencies.md#implementation-status) and the [evidence package](../design/results-and-reporting.md#31-evidence-package) are implemented, tested against the fake and independently reviewed.

## The bucket ownership question

If a bucket create reaches the server but the reply is lost, the framework must prove ownership before deleting. The fake does this with a marker stored at creation.

| Fact | Source, accessed 2026-12-26 through search results |
|---|---|
| AWS accepts tags in the create request, with `s3:TagResource` | [CreateBucketConfiguration](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CreateBucketConfiguration.html), [creating buckets with tags](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-create-tag.html) |
| AIStor supports tagging an existing bucket | [mc tag set](https://docs.min.io/aistor/reference/cli/mc-tag/mc-tag-set/) |
| Whether AIStor accepts, ignores or rejects tags at creation | Accepted but **not stored** in [one run](#result-of-the-first-run). No documentation found |

### Probe, on one cluster, with one or two empty `avf-` buckets

First run [`check-target`](../guides/operator-guide.md#run-the-probe-on-a-real-cluster) and repeat the [credential checks](../operations/runner-credential.md#check-it). Stop if any result differs.

1. Create a bucket with a tag, then read the tag back. An accepted request whose tag is missing means "ignored".
2. Create the same bucket again with the same credential. If AIStor returns success instead of a conflict, a success reply does **not** prove that this run created the bucket.
3. Create a second bucket, and have the adapter send the request but discard the reply. The server sees a normal create; the framework sees a lost connection. Confirm that the framework records `STATE_UNKNOWN`, then resolves it only through the marker.
4. Delete the buckets and verify that they are gone.

### Decision after the probe

| Result | Rule |
|---|---|
| Tag stored at creation | Use it as the ownership marker |
| Tag ignored or rejected, repeat create conflicts | Tag straight after a confirmed create. An unanswered create stays `UNKNOWN` for operator review |
| Repeat create succeeds | A success reply alone is not ownership. Stop and redesign before any cleanup is automated |

The probe answers the first and third rows, and an ignored tag. If AIStor **rejects** the tagged create, the probe stops there, and a second probe with an untagged create is needed. `FAIL` with `ownership_rule_not_supported` is a finding about the framework's rule, not a product defect: AWS, for example, is [documented](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CreateBucket.html) to accept a repeated create in `us-east-1`.

A random bucket name makes a collision unlikely. It is supporting evidence, not proof.

### Result of the first run

`cl1miniossl`, AIStor `2026-09-19T17:05:25Z`, 2026-12-26, one run with the limited credential:

| Step | Observed |
|---|---|
| Create with a tag | 200, but the bucket had no tags when read back |
| Repeat the create | 409 `BucketAlreadyOwnedByYou` |
| Create without seeing the reply, delete by marker | Not reached |

This matches the second row above. It is one observation, not proof that AIStor never supports this; a missing permission that AIStor does not report is also possible. The run left one empty bucket, because the framework does not delete without a marker.

## Scope

In: one cluster, one tenant-scoped credential, the probe above, then one small object put, get, head and delete.

Out: the second cluster, IAM provisioning, KMS, Keycloak, replication, Object Lock, load, and any new scenario family.

## Exit criteria

- Each step above has sanitized evidence tied to the AIStor release.
- The dropped-reply case ends in verified cleanup or an honest `UNKNOWN`.
- No bucket from the run remains, or each one is listed.
- The ownership decision is recorded as an ADR and independently reviewed.
