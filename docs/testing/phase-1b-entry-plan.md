# Phase 1B entry plan: one narrow, real interaction

**Status:** the first probe (`S3-BKT-PROBE-001`) ran once on `cl1miniossl` on 2026-12-26 ([result](#result-of-the-first-run)). Its successor, `S3-BKT-PROBE-002`, tags after the create and passed there the same day ([result](#result-of-the-second-run)). `S3-OBJ-CRUD-001` then passed on its second run ([result](#result-of-the-second-object-run)). The owner closed the phase the same day ([exit criteria](#exit-criteria)). This document does not authorize a run.

Phase 1B proves that the safety model holds on a real cluster. It is not a feature phase.

## Entry gates, in order

1. A reviewer who did not write Phase 1A approves it, and the findings are resolved.
2. Phase 0B and Phase 0D are independently approved.
3. Each cluster has its own recorded attestation, and its expected identity is matched to an authoritative source.
4. The owner authorizes the run, naming the cluster and the credential alias. It is a dedicated credential, not root or admin, limited to `avf-` buckets and stored only on the runner host ([rule 6](../design/execution-and-dependencies.md#one-runner-host-per-cluster)).
5. *Approved at `2aadf25`.* Terminal output redacts the resolved credential values, not only recognized shapes, and a test proves it.
6. *Approved at `2aadf25`.* The [contracts marked "Phase 1B"](../design/execution-and-dependencies.md#implementation-status) and the [evidence package](../design/results-and-reporting.md#31-evidence-package) are implemented, tested against the fake and independently reviewed.

## The bucket ownership question

If a bucket create reaches the server but the reply is lost, the framework must prove ownership before deleting. It uses a marker: a random tag on the bucket.

| Fact | Source, accessed 2026-12-26 through search results |
|---|---|
| AWS accepts tags in the create request, with `s3:TagResource` | [CreateBucketConfiguration](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CreateBucketConfiguration.html), [creating buckets with tags](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-create-tag.html) |
| AIStor supports tagging an existing bucket | [mc tag set](https://docs.min.io/aistor/reference/cli/mc-tag/mc-tag-set/) |
| Whether AIStor accepts, ignores or rejects tags at creation | Accepted but **not stored** in [one run](#result-of-the-first-run). No documentation found |

### Probe, on one cluster, with one or two empty `avf-` buckets

First run [`check-target`](../guides/operator-guide.md#run-the-probe-on-a-real-cluster) and repeat the [credential checks](../operations/runner-credential.md#check-it). Stop if any result differs.

`S3-BKT-PROBE-002` does this with one bucket:

1. Create it. After a confirmed create, set the tag in a second request and read it back.
2. Create the same bucket again. If AIStor returns success instead of a conflict, a success reply does **not** prove that this run created the bucket.
3. Delete the bucket by its tag and verify that it is gone.

If the tagging request itself is refused, the probe stops before step 2 and leaves the bucket listed.

A lost create reply is tested only locally. The server sees a normal create, so a cluster adds no evidence, and the framework now leaves such a bucket for the operator.

### Decision after the probe

| Result | Rule |
|---|---|
| Tag stored at creation | Use it as the ownership marker |
| Tag sent with the create is ignored or rejected, repeat create conflicts | Tag straight after a confirmed create. An unanswered create stays `UNKNOWN` for operator review |
| Repeat create succeeds | A success reply alone is not ownership. Stop and redesign before any cleanup is automated |

The runs gave the second row, and the framework follows it ([ADR-0007](../decisions/ADR-0007-bucket-ownership-marker.md)). `FAIL` with `ownership_rule_not_supported` is a finding about the framework's rule, not a product defect: AWS, for example, is [documented](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CreateBucket.html) to accept a repeated create in `us-east-1`.

A random bucket name makes a collision unlikely. It is supporting evidence, not proof.

### Result of the first run

`cl1miniossl`, AIStor `2026-09-19T17:05:25Z`, 2026-12-26, one run with the limited credential:

| Step | Observed |
|---|---|
| Create with a tag | 200, but the bucket had no tags when read back |
| Repeat the create | 409 `BucketAlreadyOwnedByYou` |
| Create without seeing the reply, delete by marker | Not reached |

This matches the second row above. It is one observation, not proof that AIStor never supports this; a missing permission that AIStor does not report is also possible. The run left one empty bucket, because the framework does not delete without a marker. It was deleted by hand the same day, with the owner's approval.

### Result of the second run

Same cluster, release, credential and day, with `S3-BKT-PROBE-002`. One run, clean pass:

| Step | Observed |
|---|---|
| Create, then tag in a second request | 200 and 200; the tag was read back correctly |
| Repeat the create | 409 `BucketAlreadyOwnedByYou` |
| Delete by tag | 204, then 404 when looked up |

Every answer carried a request ID. No bucket was left.

### Result of the first object run

Same cluster, release, credential and day, with `S3-OBJ-CRUD-001`. One run, not a pass:

| Step | Observed |
|---|---|
| Create and tag the bucket | 200 and 200 |
| Store the object (about 30 bytes) | 507 `XMinioStorageFull` |
| Get, head and delete the object | Not reached |
| Cleanup | The object was absent; the bucket was deleted, then 404 when looked up |

AIStor said that its storage is full, and it was: every drive was 99-100% used by older data. This says nothing about whether object operations work. The report of that run says `FAIL / product_error`; the framework now reports this answer as `INCONCLUSIVE / storage_full`.

### Result of the second object run

Same cluster, release, credential and day, after the owner freed space. `S3-OBJ-CRUD-001`, one run, clean pass:

| Step | Observed |
|---|---|
| Create and tag the bucket | 200 and 200 |
| Store the object | 200 |
| Get and head the object | 200 and 200; content, size, metadata and marker matched |
| Delete the object | 204, then 404 when looked up |
| Delete the bucket | 204, then 404 when looked up |

Every answer carried a request ID. Nothing was left. During the run, an administrator's heal was removing leftover data from another bucket. All servers and drives were online, with at least 6 GB free on each drive.

This covers one small object in an unversioned bucket. It says nothing about large, concurrent or versioned objects, policies, encryption or replication.

### Evidence

The four runs were exported and verified on 2026-12-26. The packages are on the runner host, outside both clusters, and are deleted by 2 January 2027 ([rule](../design/results-and-reporting.md#32-access-retention-and-deletion)).

| Run | Scenario | Commit | Test / cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `cl1-probe-1` | `S3-BKT-PROBE-001` | `3c451c6` | `FAIL` / `FAILED` | `4f5075c8948bd30e9534103962af07e4245668d567f01a71d8069d7b4ed8c5e5` |
| `cl1-probe-2` | `S3-BKT-PROBE-002` | `28ab48c` | `PASS` / `SUCCEEDED` | `70360d322dc1c292ccb1caf1f22f6b0d95131e32741213475bc5d24ae04868d2` |
| `cl1-object-1` | `S3-OBJ-CRUD-001` | `b6f77e7` | `FAIL` / `SUCCEEDED` | `e2b903d84e6ce67f587acbdcf428b3d0a15fcada3f7c9793d9fe4fd0ca797015` |
| `cl1-object-2` | `S3-OBJ-CRUD-001` | `51798f8` | `PASS` / `SUCCEEDED` | `68abf1bcaf47486f538aec313fdae667cda254b9b30941a5a32777329dcac910` |

The commits come from the session that ran them; the reports hold only the framework version. The bucket left by `cl1-probe-1` was deleted by hand, so its report still says `FAILED`.

## Scope

In: one cluster, one tenant-scoped credential, the probe above, then one small object put, get, head and delete.

Out: the second cluster, IAM provisioning, KMS, Keycloak, replication, Object Lock, load, and any new scenario family.

## Exit criteria

| Criterion | Status on 2026-12-26 |
|---|---|
| Each step above has sanitized evidence tied to the AIStor release | Met: [exported runs](#evidence) |
| The dropped-reply case ends in an honest `UNKNOWN`, shown locally | Met: `tests/test_fake_execution.py`, `tests/test_s3_engine.py` |
| No bucket from the run remains, or each one is listed | Met: the one left bucket was listed and deleted by hand |
| The ownership decision is recorded as an ADR and independently reviewed | Met: [ADR-0007](../decisions/ADR-0007-bucket-ownership-marker.md), accepted |
| The owner closes the phase | **Closed on 2026-12-26 at `df775fc`,** on one condition: the fixes for the [fourth review](../reviews/phase-1b-safety-self-review.md#added-after-the-approval) (`00323bc`), so far checked only by their author, are independently reviewed before the next test on a cluster |
