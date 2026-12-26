# Phase 1B entry plan: one narrow, real interaction

**Status:** Proposed. Not started, and not authorized by this document.

Phase 1B proves that the safety model holds on a real cluster. It is not a feature phase.

## Entry gates, in order

1. A reviewer who did not write Phase 1A approves it, and the findings are resolved.
2. Phase 0B and Phase 0D are independently approved.
3. Each cluster has its own recorded attestation, and its expected identity is matched to an authoritative source.
4. The owner authorizes the run, naming the cluster and the credential alias. It is a dedicated credential, not root or admin, limited to `avf-` buckets and to the runner host ([rule 6](../design/execution-and-dependencies.md#one-runner-host-per-cluster)).
5. *Built on `phase-1b-safety-foundations`; needs independent review.* Terminal output redacts the resolved credential values, not only recognized shapes, and a test proves it.
6. *Built on the same branch; needs independent review.* The [contracts marked "Phase 1B"](../design/execution-and-dependencies.md#implementation-status) and the [evidence package](../design/results-and-reporting.md#31-evidence-package) are implemented, tested against the fake and independently reviewed.

## The bucket ownership question

If a bucket create reaches the server but the reply is lost, the framework must prove ownership before deleting. The fake does this with a marker stored at creation.

| Fact | Source, accessed 2026-12-26 through search results |
|---|---|
| AWS accepts tags in the create request, with `s3:TagResource` | [CreateBucketConfiguration](https://docs.aws.amazon.com/AmazonS3/latest/API/API_CreateBucketConfiguration.html), [creating buckets with tags](https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucket-create-tag.html) |
| AIStor supports tagging an existing bucket | [mc tag set](https://docs.min.io/aistor/reference/cli/mc-tag/mc-tag-set/) |
| Whether AIStor accepts, ignores or rejects tags at creation | **Unknown.** No documentation found |

### Probe, on one cluster, with one or two empty `avf-` buckets

First show that the credential works from the runner host and is denied from another host. Stop if it is not denied.

1. Create a bucket with a tag, then read the tag back. An accepted request whose tag is missing means "ignored".
2. Create the same bucket again with the same credential. If AIStor returns success instead of a conflict, a success reply does **not** prove that this run created the bucket.
3. Create a bucket through a local proxy that forwards the request and drops the reply. Confirm that the framework records `STATE_UNKNOWN`, then resolves it only through the marker.
4. Delete the buckets and verify that they are gone.

### Decision after the probe

| Result | Rule |
|---|---|
| Tag stored at creation | Use it as the ownership marker |
| Tag ignored or rejected, repeat create conflicts | Tag straight after a confirmed create. An unanswered create stays `UNKNOWN` for operator review |
| Repeat create succeeds | A success reply alone is not ownership. Stop and redesign before any cleanup is automated |

A random bucket name makes a collision unlikely. It is supporting evidence, not proof.

## Scope

In: one cluster, one tenant-scoped credential, the probe above, then one small object put, get, head and delete.

Out: the second cluster, IAM provisioning, KMS, Keycloak, replication, Object Lock, load, and any new scenario family.

## Exit criteria

- Each step above has sanitized evidence tied to the AIStor release.
- The dropped-reply case ends in verified cleanup or an honest `UNKNOWN`.
- No bucket from the run remains, or each one is listed.
- The ownership decision is recorded as an ADR and independently reviewed.
