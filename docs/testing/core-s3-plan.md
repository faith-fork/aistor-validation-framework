# Core S3 plan: the next tests

**Status:** the owner agreed to this order on 2026-12-26. Batch A is built and tested only locally. It may not run on a cluster yet: that needs an independent review and the owner's authorization.

## Goal

Show which everyday S3 operations work on AIStor, which do not, and where they differ from AWS documentation. The [qualification plan](qualification-plan.md) puts tenancy before core S3. The owner agreed to do core S3 first, because it needs only the existing limited credential plus a few permissions, not an administrator credential. Tenancy and policies come straight after.

## Before the first new cluster run

1. An independent review of the changes in `00323bc` and later (condition of closing [Phase 1B](phase-1b-entry-plan.md#exit-criteria)).
2. *Done.* The scenarios are in `scenarios.py`, separate from the engine.
3. Let one run hold several scenarios, with one report. Today each run holds one.
4. *Done for batch A.* Each check names the AWS page it is compared with ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md)).
5. The owner updates the policy of the runner's user: `s3:GetBucketPolicy`, `s3:GetObjectTagging`, `s3:PutObjectTagging` and `s3:DeleteObjectTagging`.

## Order

IDs are from the [scenario catalogue](scenario-catalogue.md).

| Batch | Scenarios | What it answers | New permissions for the runner (AWS names; not confirmed for AIStor) |
|---|---|---|---|
| A. Everyday objects | `S3-OBJ-002` overwrite, `S3-OBJ-006` list, `S3-OBJ-004` copy, `S3-OBJ-008` ranges and conditional reads, `S3-OBJ-010` object tags | Do normal applications work? | `s3:PutObjectTagging`, `s3:GetObjectTagging`, `s3:DeleteObjectTagging` |
| B. Multipart uploads | `S3-MPU-001` basic, `S3-MPU-002` abort, `S3-MPU-003` replace and list parts, `S3-MPU-005` invalid completion | Do large uploads work, and fail safely? | `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts`, `s3:ListBucketMultipartUploads` |
| C. Edge cases | `S3-OBJ-005` multi-delete, `S3-OBJ-007` unusual names, `S3-OBJ-009` conditional writes, `S3-OBJ-011` checksums, `S3-OBJ-012` presigned URLs, `S3-MPU-004` copy parts, `S3-MPU-006` list uploads | Where does AIStor differ from AWS in detail? | To be listed with the design of each scenario |

`S3-OBJ-001` and `S3-OBJ-003` are largely covered by `S3-OBJ-CRUD-001`; batch A adds what is missing. Bucket policies, CORS and encryption (`S3-BKT-002`, `S3-BKT-003`) belong to the tenancy and KMS stages.

Batch A leaves out what the AWS pages read on 2026-12-26 do not state: copying an object onto itself, the error for a range outside the object, and what happens to tags when an object is overwritten.

## New safety work

- **Unfinished uploads are resources.** They take space but do not show up in a normal listing. Each is registered with its upload ID and aborted in cleanup. If the reply to the create is lost, the upload has no marker; it can only be found by listing uploads for this run's exact key in this run's own bucket.
- **Size.** Every part except the last must be at least 5 MiB on [AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html). The profile allows 1 MiB per object now. Batch B needs about 16 MiB, and changing the profile needs a new attestation.
- **Unusual names.** The credential and the adapter only allow object names starting with `avf-`. Names that start differently, such as a leading slash, stay out unless the owner widens that rule.
- **Free space.** Check that every drive has room before a run. The first object test failed because the cluster was full.

## The report

Each run writes `report.html`. It shows what the test is about, the outcome, each check with expected and observed values, every request in order with its answer, time and request ID, the equivalent AWS CLI command, the permissions the test needs, the result compared with AWS documentation, and the policies attached to the bucket and to the test user. Reading the user's own policy uses the request that `mc` calls AccountInfo; whether AIStor answers it as expected is not confirmed. If not, the report says that the policy could not be read.

| Still missing | Added with |
|---|---|
| Several scenarios on one page, with a summary | Step 3 above |
| Policies that the tests set, for each user and bucket, and which requests they allowed or refused | The tenancy stage |
| Comparison with the previous AIStor release | The first rerun on a new release |

## Done when

- Each scenario passes, or its failure is explained, on `cl1miniossl`, with nothing left behind.
- Each scenario has local tests for a lost reply, a refused request and an interruption after each write.
- The changes are independently reviewed before each batch runs on the cluster, and the owner authorizes each batch.
