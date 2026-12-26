# S3 API inventory — evidence baseline

**Inventory status:** AWS operation-name comparison and AWS IAM action/resource/condition-key snapshot are available; AIStor behavior and IAM-action qualification remain in progress.
**Reference checked:** AIStor S3 API Compatibility and AWS S3 API Operations, accessed 2026-12-23.

## 1. Exhaustive AWS operation-name comparison

The complete name-by-name comparison is maintained in [AWS S3 API operation coverage matrix](aws-s3-operation-matrix.md). That matrix is the source of truth for the current AWS API operation catalogue and each operation's initial AIStor classification.

This file remains the domain-level summary: it records documented API families, cross-cutting semantics, and the behavioral test areas that must be derived from the operation matrix. Do not duplicate the operation-level classification table here.

## 2. Classification rules

- **DOCUMENTED_SUPPORTED:** explicitly listed in AIStor's S3 compatibility reference.
- **DOCUMENTED_UNSUPPORTED:** explicitly listed as unsupported by AIStor.
- **DOCUMENTED_DIFFERENCE:** supported with a documented behavioral constraint.
- **CONDITIONAL:** requires a mode, feature, license, external service, identity provider, or deployment prerequisite.
- **UNKNOWN:** not explicitly classified by the AIStor compatibility page, or evidence is ambiguous. This is not proof of unsupported behavior.
- **OUT_OF_SCOPE_PROFILE:** belongs to a distinct integration/API profile not included in the initial standard S3 test scope.

A single failed request does not change a capability classification. Investigate product version, mode, feature prerequisites, authentication, authorization, request shape, and error details before changing the catalogue.

## 3. Documented object APIs

AIStor's compatibility page explicitly lists:
- CopyObject
- DeleteObject
- DeleteObjects
- DeleteObjectTagging
- GetObject
- GetObjectAttributes
- GetObjectTagging
- HeadObject
- ListObjects
- ListObjectsV2
- ListObjectVersions
- PutObject
- PutObjectTagging
- RestoreObject
- SelectObjectContent

The same page explicitly lists GetObjectAcl and PutObjectAcl as unsupported.

## 4. Documented Object Lock APIs

- GetObjectRetention
- PutObjectRetention
- GetObjectLegalHold
- PutObjectLegalHold
- GetObjectLockConfiguration
- PutObjectLockConfiguration

Test governance/compliance retention, legal hold, defaults, version-specific behavior, denied deletion, permitted delete-marker behavior, and replication interactions. Exact mode and policy expectations must be verified against the applicable AIStor release documentation.

## 5. Documented multipart APIs and differences

Explicitly listed:
- AbortMultipartUpload
- CompleteMultipartUpload
- CreateMultipartUpload
- ListMultipartUploads
- ListParts
- UploadPart
- UploadPartCopy

Documented differences:
- ListMultipartUploads requires the exact object name as a prefix.
- The AbortIncompleteMultipartUpload lifecycle action is not supported with PutBucketLifecycle.

Tests must cover part numbering, retries, overwrites of part numbers, incomplete uploads, abort, completion errors, copy parts, pagination, and lifecycle behavior.

## 6. Documented bucket APIs

AIStor explicitly lists the supported and unsupported bucket operations in its compatibility page. The exact AWS API operation mapping—including ambiguous and newly added AWS operations—is in the [operation matrix](aws-s3-operation-matrix.md).

The matrix deliberately does not infer that a Get/List/Delete counterpart is unsupported merely because a related Put operation is listed as unsupported.

## 7. Conditional request headers

| Header | Operations listed by AIStor |
|---|---|
| If-Match | GetObject, HeadObject, PutObject, CopyObject, DeleteObject, CreateMultipartUpload |
| If-None-Match | GetObject, HeadObject, PutObject, CopyObject, CreateMultipartUpload |
| If-Modified-Since | GetObject, HeadObject |
| If-Unmodified-Since | GetObject, HeadObject |
| x-amz-copy-source-if-match | CopyObject, UploadPartCopy |
| x-amz-copy-source-if-none-match | CopyObject, UploadPartCopy |
| x-amz-copy-source-if-modified-since | CopyObject, UploadPartCopy |
| x-amz-copy-source-if-unmodified-since | CopyObject, UploadPartCopy |

DeleteObjects also supports conditional deletes using the ETag element in the request body. Tests must validate matching and non-matching conditions, object existence, concurrent mutation, and no-side-effect behavior on rejected requests.

## 8. Checksums and extensions

AIStor documents CRC32, CRC32C, CRC64NVME, SHA1, SHA256, MD5, SHA512, XXHASH64, XXHASH3, and XXHASH128. MD5, SHA512 and the XXHASH family are documented as AIStor extensions beyond the algorithms AWS S3 defines.

Test write validation, read response, GetObjectAttributes, list responses, multipart composite/full-object semantics, encryption interaction, and permission-dependent checksum visibility.

## 9. Separate compatibility profiles

- **Standard S3 mode:** default operation matrix.
- **S3 Express/directory buckets:** separate profile. AIStor documents a different and more restricted API surface, including AppendObject behavior and CreateSession semantics. See [AIStor S3 Express Mode](https://docs.min.io/aistor/reference/aistor-server/s3-express/).
- **S3 over RDMA:** conditional on RDMA server build, client, hardware and fabric; documented transfer operations include GetObject, PutObject and UploadPart.
- **S3 Object Lambda:** separate integration profile; do not assume the Object Lambda API is part of ordinary object-store compatibility.
- **STS and AIStor Admin APIs:** separate control/authentication planes; do not mix them into the S3 operation count.

## 10. Remaining work by phase

Phase 0B covers AWS metadata only; the [roadmap](../roadmap/phase-plan.md) defines when it is done. The items below are not Phase 0B requirements.

| Work | Phase |
|---|---|
| Scenario catalogue for every supported operation and meaningful operation family | 0C |
| Negative authorization cases, least-privilege policy fixtures, request/response behavior and edge-case assertions | 0C design, 2–3 execution |
| Release/mode applicability and evidence provenance for every AIStor classification | 0C |
| AIStor qualification of IAM actions, resources and condition keys, including permission-only actions | 2 |
| Resolving ambiguous and unknown operations with authoritative evidence and controlled tests | 2–3 |

## Sources

- [AIStor S3 API Compatibility](https://docs.min.io/aistor/developers/s3-api-compatibility/)
- [AWS S3 API Operations](https://docs.aws.amazon.com/AmazonS3/latest/API/API_Operations_Amazon_Simple_Storage_Service.html)
- [AWS S3 Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html)
- [AIStor S3 Express Mode](https://docs.min.io/aistor/reference/aistor-server/s3-express/)

**Review rule:** Refresh this inventory against the AIStor documentation applicable to the tested release and record the exact server build, mode, and source access date.
