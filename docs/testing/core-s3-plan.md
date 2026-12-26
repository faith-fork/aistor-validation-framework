# Core S3 plan: the next tests

**Status:** the owner agreed to this order on 2026-12-26. Batches A and B are built and [reviewed](../reviews/phase-1b-safety-self-review.md). Batch [A](#result-of-batch-a) and batch [B](#result-of-batch-b) passed once on `cl1miniossl`. Batch [C](#batch-c-edge-cases) is built, [reviewed](../reviews/phase-1b-safety-self-review.md) and tried only against the local stand-in; it may not run on a cluster before the owner's approval. Another run needs the owner's request.

## Goal

Show which everyday S3 operations work on AIStor, which do not, and where they differ from AWS documentation. The [qualification plan](qualification-plan.md) puts tenancy before core S3. The owner agreed to do core S3 first, because it needs only the existing limited credential plus a few permissions, not an administrator credential. Tenancy and policies come straight after.

## Before the first new cluster run

1. *Done at `dc52f2c`.* An independent review of the changes in `00323bc` and later (condition of closing [Phase 1B](phase-1b-entry-plan.md#exit-criteria)). The fixes that followed were checked only by their author.
2. *Done.* The scenarios are in `scenarios.py`, separate from the engine.
3. *Done.* [`run-all`](../guides/operator-guide.md#run-every-test-with-one-summary-page) runs every allowed test, each as its own run, and writes one summary page. First used on a cluster on 2026-12-26: [result](#result-of-the-first-combined-run).
4. *Done for batch A.* Each check names the AWS page it is compared with ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md)).
5. *Done on `cl1miniossl`.* The policy of the runner's user also allows `s3:GetBucketPolicy`, `s3:GetObjectTagging`, `s3:PutObjectTagging` and `s3:DeleteObjectTagging`.

## Result of the second combined run

All 11 tests passed again on `cl1miniossl` on 2026-12-26 (`cl1-all-2`, framework commit `fdbe89d`, version `0.1.0+2f473bca3900`), AIStor release `2026-09-19T17:05:25Z`, after the fixes of the seventh review. Nothing was left behind. It ran inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). It is the same release and cluster as before.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `1110d84ccc2cd30c244d0793d3f5566ea18953be834e0c060fac22dfee83c342` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `2dc176bee904280d16882ed121e24e308b8c3f4a75c7dec402c1b9fdfa236485` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `417afd19459a53dcb53a7a6fffa21a2c2857d2729b6d17d44ff576e4693c3d87` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `2db9b8c210689b98337920d092b659660b43c622e2e38faf9b79aad0499a6cdc` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `1ec8e5aa82f84bfc044b9499d2f9a1b4915034febd99887ff829ef8f0fe5918c` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `c78fd0ca140c9b6aac4683cb5aa79648825431c8f681c6d8b2a2a04dd2ba3f4d` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `b52b5824d7aa197581a24b96be1ea448d8e5fc74bd855883d91453a7da394b84` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `fa03d76f7ec8a544371e18d8d1fc6597533883a8e9edecccd528285f9d2e0811` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `6a042693d93092d6e1d56c31411a6caf467dcd76e169d0e2314929511defd398` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `a6302498564ec294f2ed8ef41758f05ad4436aa44a8ccde39e50da14720047d6` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `88bd6766d4905253cd9e016af4b9b4b3311d34427c7493bcfccaa0abbbcd5a7d` |

## Result of the first combined run

All 11 allowed tests passed on `cl1miniossl` on 2026-12-26 in one `run-all` (`cl1-all-1`, framework commit `90f19ac`), AIStor release `2026-09-19T17:05:25Z`. Nothing was left behind. It ran inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). For these tests it is the second pass on the same release, so it says nothing about other releases or clusters.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `1c7f6365a492b3e315e23b863f9a7c3ea86c73a352dec7e37cf3ba4b357c3564` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `569a462e7bad71cddecb3cd8aa725d99674c3035b8bc08d3143ee3904daedb3d` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `8899289b704b5af35468d53888b953f1b75939d0d0f5460cd65534bfa35698a9` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `ad7d52454f230b62264f900366b9ae086d95c229e609de4e3d811f0a6047239e` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `80cfbaf363f28580f1987037ae0a639385acf1d6b83fe175156798219d02f72b` |
| `S3-OBJ-004` | 6 of 6 | `SAME` | `SUCCEEDED` | `d607fb3a2b0e44aa91fcba49263bac000f19b379213ae2d23ec2ce91cd436f2c` |
| `S3-OBJ-008` | 6 of 6 | `SAME` | `SUCCEEDED` | `ee264a9d2c3e4f8e057c9cede29c1e20a080f8145c6ab7fc7ac19b7e0f0379f9` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `fd5f232ddc74667ecbe7605a541d67985f545757422aec0cdc0df49bc1f23620` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `96a16091b2590b5e0ef052565ead4e1c17f5d18e8e7964b5240106a4b5e9944b` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `e95be30f6f5e68654c4580b450c90077adf701a71599655972a3bbac41259764` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `4964e422b8ebcc4da99514c00d445d328c1bb9494bd66810f4abaa02ca276b60` |

The first two are `UNKNOWN` because not every check in them cites an AWS page.

## Result of batch B

All four multipart tests passed on `cl1miniossl` on 2026-12-26, AIStor release `2026-09-19T17:05:25Z`, framework commit `6379465`, with the bucket ownership probe `cl1-probe-2`. Nothing was left behind. Each ran once.

| Run | Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|---|
| `cl1-mpu-001-1` | `S3-MPU-001` upload a large file in parts | 4 of 4 | `SAME` | `SUCCEEDED` | `a81cc264c8bca77809449326052bce64ca625220748be3867e304891fb60bffa` |
| `cl1-mpu-002-1` | `S3-MPU-002` cancel an upload in parts | 4 of 4 | `SAME` | `SUCCEEDED` | `f86589ddefc6874ae89762e1f24a0947dfaec9c25ea02845cadbb62503cd1db3` |
| `cl1-mpu-003-1` | `S3-MPU-003` replace a part of an upload | 2 of 2 | `SAME` | `SUCCEEDED` | `ca62231278832bea809e579ad0957641837c541a39a9e29f27afe50b0161126d` |
| `cl1-mpu-005-1` | `S3-MPU-005` refuse a wrong completion | 4 of 4 | `SAME` | `SUCCEEDED` | `3c46287bccbe08b32b97af42602895734be1a5dba0d87faef8bc4f132fb86e72` |

The largest file was 5 MiB and 990 bytes, in two parts, sent one after the other. This says nothing about very large files, many or parallel parts, checksums or encryption. "Same" has the same meaning as for [batch A](#result-of-batch-a). The packages were exported and verified, and are deleted by 2 January 2027.

Not seen: whether this release deletes a bucket that still holds an unfinished upload. The framework never tries that.

What was required before the run:

1. *Done at `35851dd`.* An independent review, also of the fixes made after `dc52f2c`. The fixes that followed were checked only by their author.
2. *Done on 2026-12-26.* The owner approves three more permissions for the runner's user: `s3:AbortMultipartUpload`, `s3:ListBucketMultipartUploads` and `s3:ListMultipartUploadParts` ([steps](../operations/runner-credential.md#change-the-policy)).
3. *Done on 2026-12-26.* The owner approves the larger object size and attests the changed profile.
4. *Done on 2026-12-26.* The owner authorizes the run. `S3-MPU-002` goes first: it is the smallest, and it shows whether cancelling is allowed, which cleanup depends on.

The AWS pages read on 2026-12-26 do not state what listing the parts of a cancelled upload returns, or whether an upload can be completed correctly after a refused attempt. Those are not checked.

## Result of batch A

All five tests passed on `cl1miniossl` on 2026-12-26, AIStor release `2026-09-19T17:05:25Z`, framework commit `b327e6e`, with the bucket ownership probe `cl1-probe-2`. Nothing was left behind. Each ran once.

| Run | Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|---|
| `cl1-obj-002-1` | `S3-OBJ-002` overwrite an object | 4 of 4 | `SAME` | `SUCCEEDED` | `a7ac1b112ac3991900e5d6d097fc7a8f79c5d1563c3122be22177b90ac892f6b` |
| `cl1-obj-006-1` | `S3-OBJ-006` list objects | 9 of 9 | `SAME` | `SUCCEEDED` | `e96460dd566a0d74fc3f1742a6fff18b99755f35ac07cf0ad019ed93fc5f7728` |
| `cl1-obj-004-1` | `S3-OBJ-004` copy an object | 6 of 6 | `SAME` | `SUCCEEDED` | `9c6895728d3c57590cd13e1130e939e5267ec714fe207495989f1ab4324c2aa4` |
| `cl1-obj-008-1` | `S3-OBJ-008` partial and conditional reads | 6 of 6 | `SAME` | `SUCCEEDED` | `f326d3404fe5583e7e181d3afb98ca3c18d16ecb165fc6668b96e07684dab5ab` |
| `cl1-obj-010-1` | `S3-OBJ-010` object tags | 3 of 3 | `SAME` | `SUCCEEDED` | `b4d59d3ac19d28798779cb83bf06c6853a732bd97057b9cec482a10d28823ed4` |

This covers small files in an unversioned bucket, one request at a time. "Same" means only that these checks match the AWS pages they cite. It is not a statement of support by MinIO.

Also seen on this release:

- The limited user can read its own policy through the AccountInfo request, and the report shows it. It matches the policy that was set.
- The new buckets had no bucket policy.
- The permission names in the runner's policy work for object tags and bucket policies.
- Reading the tags of a file without tags answers 200 with an empty list. AWS does not document this case.

The packages were exported and verified, and are deleted by 2 January 2027 like [the earlier ones](phase-1b-entry-plan.md#evidence).

## Order

IDs are from the [scenario catalogue](scenario-catalogue.md).

| Batch | Scenarios | What it answers | New permissions for the runner (AWS names; not confirmed for AIStor) |
|---|---|---|---|
| A. Everyday objects | `S3-OBJ-002` overwrite, `S3-OBJ-006` list, `S3-OBJ-004` copy, `S3-OBJ-008` ranges and conditional reads, `S3-OBJ-010` object tags | Do normal applications work? | `s3:PutObjectTagging`, `s3:GetObjectTagging`, `s3:DeleteObjectTagging` |
| B. Multipart uploads | `S3-MPU-001` basic, `S3-MPU-002` abort, `S3-MPU-003` replace and list parts, `S3-MPU-005` invalid completion | Do large uploads work, and fail safely? | `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts`, `s3:ListBucketMultipartUploads` |
| C. Edge cases | `S3-OBJ-005` multi-delete, `S3-OBJ-007` unusual names, `S3-OBJ-009` conditional writes, `S3-OBJ-011` checksums, `S3-OBJ-012` presigned URLs, `S3-MPU-004` copy parts, `S3-MPU-006` list uploads | Where does AIStor differ from AWS in detail? | None expected |

`S3-OBJ-001` and `S3-OBJ-003` are largely covered by `S3-OBJ-CRUD-001`; batch A adds what is missing. Bucket policies, CORS and encryption (`S3-BKT-002`, `S3-BKT-003`) belong to the tenancy and KMS stages.

Batch A leaves out what the AWS pages read on 2026-12-26 do not state: copying an object onto itself, the error for a range outside the object, and what happens to tags when an object is overwritten.

## Batch C: edge cases

Built on 2026-12-26, **never run on a cluster**. Expected results come from the AWS pages named in each check, read on 2026-12-26.

| Test | What it answers | Left out |
|---|---|---|
| `S3-OBJ-005` | Does one request delete several files, and only those? | Files that may not be deleted (needs a second policy), large batches |
| `S3-OBJ-007` | Do 13 unusual names and an empty file work? | Names that do not start with `avf-`, control characters, backslash, `.` and `..` |
| `S3-OBJ-009` | Are writes refused if the file exists or has changed? | Two writes at the same moment; conditional copies |
| `S3-OBJ-011` | Is an upload refused if it does not match its checksum? | The error code, which the AWS pages read do not name for this case; algorithms other than SHA-256 and MD5; `GetObjectAttributes`, which needs a new permission |
| `S3-OBJ-012` | Do links work, and only for one file, one kind of request and a limited time? | Policies that restrict links |
| `S3-MPU-004` | Can a file be copied in parts? | Conditions, wrong ranges, other buckets |
| `S3-MPU-006` | Can unfinished uploads be found? | Several uploads of one file |

- **Permissions:** by the AWS names, the runner's current policy covers all seven. This is not confirmed for AIStor.
- **Expected failure:** MinIO [documents](https://docs.min.io/aistor/developers/s3-api-compatibility/) that `ListMultipartUploads` needs the exact object name as prefix, unlike AWS. Three of the four checks of `S3-MPU-006` will then fail, and its result will be `DIFFERENT`. Cleanup always asks with the exact name.
- **`S3-OBJ-012` stays `UNKNOWN` against AWS:** the AWS page about signatures in links could not be read, and the others do not say what happens without a link or with a link for another file or request. Links are not written to any run file. The test waits 5 seconds for a link of 1 second to expire, so clocks that differ by more than about 4 seconds can make that check fail.

## New safety work

- **Deleting several files.** *Built.* The request names only registered files that carried this run's marker just before, plus one name of this run that did not exist just before. Each registered file is marked for deletion first, and cleanup confirms each separately. The extra name is not registered: an object that someone else wrote at exactly that name in this run's own bucket, in the moment before the request, would be deleted. Whether to accept this exception to safety rule 2 is the owner's decision.

- **Unfinished uploads are resources.** *Built.* They take space but do not show up in a normal listing. Each is registered before it starts and aborted in cleanup. An upload cannot carry our marker, so it counts as ours only if it is for the registered key in a bucket that carries this run's marker. Cleanup finds it by listing, not by its ID, so a lost reply does not hide it. Each test first checks that it may list uploads.
- **Size.** Every part except the last must be at least 5 MiB on [AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html). `S3-MPU-001`, `S3-MPU-003` and `S3-MPU-005` therefore need a profile that allows 6 MiB per object (`max_object_size_bytes`: 6291456). Changing a profile needs a new attestation by the owner.
- **Unusual names.** The credential and the adapter only allow object names starting with `avf-`. Names that start differently, such as a leading slash, stay out unless the owner widens that rule.
- **Free space.** Check that every drive has room before a run. The first object test failed because the cluster was full.

## The report

Each run writes `report.html`. It shows what the test is about, the outcome, each check with expected and observed values, every request in order with its answer, time and request ID, the equivalent AWS CLI command, the permissions the test needs, the result compared with AWS documentation, and the policies attached to the bucket and to the test user. Reading the user's own policy uses the request that `mc` calls AccountInfo, which worked in batch A. If a cluster does not answer it, the report says that the policy could not be read.

| Still missing | Added with |
|---|---|
| Policies that the tests set, for each user and bucket, and which requests they allowed or refused | The tenancy stage |
| A real [comparison with the previous AIStor release](../operations/upgrade-regression.md#compare-the-two-runs); built, but tried only on simulated releases | The first rerun on a new release |

## Done when

- Each scenario passes, or its failure is explained, on `cl1miniossl`, with nothing left behind.
- Each scenario has local tests for a lost reply, a refused request and an interruption after each write.
- The changes are independently reviewed before each batch runs on the cluster, and the owner authorizes each batch.
