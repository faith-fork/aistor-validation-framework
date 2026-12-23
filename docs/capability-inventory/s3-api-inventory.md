# S3 API inventory — initial AIStor evidence baseline

**Inventory status:** Seed catalogue; not yet exhaustive  
**Reference checked:** AIStor S3 API Compatibility page, accessed 2026-12-23  
**Normative discovery reference:** [AWS S3 API Operations](https://docs.aws.amazon.com/AmazonS3/latest/API/API_Operations_Amazon_Simple_Storage_Service.html)

## 1. Classification rules

This file distinguishes:
- **Documented supported:** explicitly listed in AIStor's S3 compatibility reference.
- **Documented unsupported:** explicitly listed as unsupported.
- **Documented difference:** supported with a documented behavioral constraint.
- **Not listed / unknown:** not present in the compatibility page; this is not proof of unsupported behavior and requires investigation.
- **Conditional:** requires a mode, feature, license, external service, or deployment prerequisite.

The AIStor compatibility page states that it documents APIs supported by AIStor and links to AWS API references. The list below is a snapshot of that published page, not a promise that every API is supported in every AIStor release or mode.

## 2. Object APIs listed as supported

| API operation | Initial classification | Initial test focus |
|---|---|---|
| CopyObject | Documented supported | metadata directives, tags, conditions, large-copy path |
| DeleteObject | Documented supported | simple delete, version-specific delete, delete marker |
| DeleteObjects | Documented supported | multi-delete, partial errors, conditional ETag element |
| DeleteObjectTagging | Documented supported | version-aware tag removal |
| GetObject | Documented supported | bytes, ranges, conditions, metadata, encryption |
| GetObjectAttributes | Documented supported | attributes, checksums, permissions |
| GetObjectTagging | Documented supported | tags and version selection |
| HeadObject | Documented supported | headers, metadata, conditions |
| ListObjects | Documented supported | prefix, delimiter, marker, encoding |
| ListObjectsV2 | Documented supported | continuation token, start-after, pagination |
| ListObjectVersions | Documented supported | versions, markers, pagination |
| PutObject | Documented supported | payload, metadata, tags, encryption, checksums, conditions |
| PutObjectTagging | Documented supported | tag set, replacement, version |
| RestoreObject | Documented supported | restore request behavior where applicable |
| SelectObjectContent | Documented supported | supported formats and expression behavior |

## 3. Object Lock APIs listed as supported

- GetObjectRetention
- PutObjectRetention
- GetObjectLegalHold
- PutObjectLegalHold
- GetObjectLockConfiguration
- PutObjectLockConfiguration

Test governance/compliance retention, legal hold, defaults, version-specific behavior, denied deletion, permitted delete-marker behavior, and replication interactions. Exact mode and policy expectations must be verified against the applicable AIStor release documentation.

## 4. Multipart APIs listed as supported

- AbortMultipartUpload
- CompleteMultipartUpload
- CreateMultipartUpload
- ListMultipartUploads
- ListParts
- UploadPart
- UploadPartCopy

Documented differences:
- AIStor documents that ListMultipartUploads requires the exact object name as a prefix.
- The AbortIncompleteMultipartUpload lifecycle action is documented as unsupported with PutBucketLifecycle.

Tests must cover part numbering, retries, overwrites of part numbers, incomplete uploads, abort, completion errors, copy parts, pagination, and lifecycle behavior.

## 5. Bucket APIs listed as supported

- CreateBucket
- DeleteBucket
- DeleteBucketEncryption
- DeleteBucketTagging
- GetBucketEncryption
- GetBucketLocation
- GetBucketTagging
- GetBucketVersioning
- HeadBucket
- ListBuckets
- ListDirectoryBuckets
- PutBucketEncryption
- PutBucketTagging
- PutBucketVersioning
- PutBucketCors
- DeleteBucketCors
- CreateSession
- GetBucketReplication
- PutBucketReplication
- DeleteBucketReplication
- GetBucketLifecycle
- GetBucketLifecycleConfiguration
- PutBucketLifecycle
- PutBucketLifecycleConfiguration
- DeleteBucketLifecycle
- GetBucketNotification
- GetBucketNotificationConfiguration
- PutBucketNotification
- PutBucketNotificationConfiguration
- GetBucketPolicy
- GetBucketPolicyStatus
- PutBucketPolicy
- DeleteBucketPolicy

Some operations are conditional on features or deployment configuration. S3 Express/directory bucket operations must be treated as a separate mode profile, not assumed to apply to the default object-store mode.

## 6. Operations explicitly listed as unsupported by the AIStor compatibility page

### Object ACL
- GetObjectAcl
- PutObjectAcl

### Bucket inventory
- GetBucketInventoryConfiguration
- PutBucketInventoryConfiguration
- DeleteBucketInventoryConfiguration

### Bucket metrics
- GetBucketMetricsConfiguration
- PutBucketMetricsConfiguration
- DeleteBucketMetricsConfiguration

### Website and logging
- PutBucketWebsite
- GetBucketLogging
- PutBucketLogging

### Other bucket configuration
- PutBucketAccelerateConfiguration
- DeleteBucketAccelerateConfiguration
- PutBucketRequestPayment
- DeleteBucketRequestPayment
- PutBucketAcl
- HeadBucketAcl
- GetPublicAccessBlock
- PutPublicAccessBlock
- DeletePublicAccessBlock
- GetBucketOwnershipControls
- PutBucketOwnershipControls
- DeleteBucketOwnershipControls
- GetBucketIntelligentTieringConfiguration
- PutBucketIntelligentTieringConfiguration
- ListBucketIntelligentTieringConfigurations
- DeleteBucketIntelligentTieringConfiguration
- GetBucketAnalyticsConfiguration
- PutBucketAnalyticsConfiguration
- ListBucketAnalyticsConfigurations
- DeleteBucketAnalyticsConfiguration

AIStor documentation describes alternatives for some areas: use policies instead of ACL operations; use an external web server such as Caddy/nginx for website hosting; and use bucket notifications for some logging/metrics/analytics use cases. These alternatives are not equivalent S3 API implementations and must be recorded separately.

## 7. Documented conditional request headers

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

## 8. Documented checksum algorithms and extensions

AIStor documents CRC32, CRC32C, CRC64NVME, SHA1, SHA256, MD5, SHA512, XXHASH64, XXHASH3, and XXHASH128. The latter four (MD5, SHA512, XXHASH64, XXHASH3, XXHASH128) are described as AIStor extensions beyond the algorithms AWS S3 defines.

Test write validation, read response, GetObjectAttributes, list responses, multipart composite/full-object semantics, encryption interaction, and permission-dependent checksum visibility.

## 9. Inventory gaps to resolve

The published compatibility page is not a complete list of all AWS S3 operations. The next inventory pass must compare the entire AWS operation catalogue against the AIStor page and add every AWS operation not already represented to an **unclassified / needs investigation** section. Do not label an unlisted operation unsupported without further authoritative evidence or controlled testing.

Also inventory:
- S3 control-plane and account-level APIs where relevant;
- STS APIs separately from S3 object/bucket operations;
- AIStor administrative APIs separately from S3;
- S3 Express mode as a distinct compatibility profile;
- AIStor-specific extensions and error codes.

## 10. Sources

- [AIStor S3 API Compatibility](https://docs.min.io/aistor/developers/s3-api-compatibility/)
- [AWS S3 API Operations](https://docs.aws.amazon.com/AmazonS3/latest/API/API_Operations_Amazon_Simple_Storage_Service.html)

**Review rule:** Before a release qualification, refresh this page against the AIStor documentation applicable to the tested release and record the exact server build.
