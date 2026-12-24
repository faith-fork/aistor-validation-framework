# AWS S3 API operation coverage matrix

**Status:** Phase 0B working inventory
**AWS catalogue checked:** 2026-12-23
**AIStor compatibility reference checked:** 2026-12-23
**AWS IAM Service Reference snapshot:** retrieved 2026-12-24; provenance and checksum in `data/aws-service-reference/s3.provenance.json`.
**Target:** Standard AIStor S3 API mode unless a profile is stated

This matrix is the exhaustive operation-name comparison for the AWS S3 API Operations catalogue linked below. It is a documentation baseline, not a claim that every operation has been executed against a server.

## Classification contract

| Classification | Meaning | Framework behavior |
|---|---|---|
| `DOCUMENTED_SUPPORTED` | Operation is explicitly listed in the AIStor S3 API compatibility reference. | Generate positive, negative, permission, and state-verification tests as applicable. |
| `DOCUMENTED_UNSUPPORTED` | Operation is explicitly listed in AIStor's unsupported-operation section. | Do not treat expected rejection as a failure; retain a compatibility assertion for the documented behavior. |
| `DOCUMENTED_DIFFERENCE` | AIStor documents a behavioral difference or restriction. | Test the documented behavior and the relevant boundary cases. |
| `CONDITIONAL` | Support is explicitly mode-, feature-, build-, identity-, or configuration-dependent. | Require the corresponding profile/prerequisite before scheduling. |
| `UNKNOWN` | The AWS operation is not explicitly classified by the AIStor compatibility page, or evidence is ambiguous. | Do not infer unsupported. Investigate docs, prerequisites, SDK/HTTP behavior, and controlled execution. |
| `OUT_OF_SCOPE_PROFILE` | The operation belongs to a separate AWS product/API family or a profile not in the initial standard S3 scope. | Keep visible in the catalogue; do not silently drop it from coverage accounting. |

The matrix deliberately uses the AIStor compatibility page's explicit lists as the baseline. An API not appearing on that page is **UNKNOWN**, not unsupported. A result from a single failed request does not change this classification.

## Operation matrix

### Multipart and object operations

| AWS API operation | AIStor baseline | Notes / initial validation direction |
|---|---|---|
| AbortMultipartUpload | DOCUMENTED_SUPPORTED | Abort active upload; verify parts and final object state. |
| CompleteMultipartUpload | DOCUMENTED_SUPPORTED | Complete valid and invalid manifests; verify checksum/ETag and object bytes. |
| CopyObject | DOCUMENTED_SUPPORTED | Metadata/tag directives, source conditions, versioning, encryption, large-copy boundary. |
| CreateMultipartUpload | DOCUMENTED_SUPPORTED | Metadata, tags, encryption, checksum selection, conditional headers. |
| DeleteObject | DOCUMENTED_SUPPORTED | Unversioned delete, delete marker, explicit version delete, conditions. |
| DeleteObjects | DOCUMENTED_SUPPORTED | Multi-delete, quiet mode, per-key errors, conditional ETag element. |
| DeleteObjectAnnotation | UNKNOWN | Newer object annotation API; determine whether AIStor exposes this feature/API. |
| DeleteObjectTagging | DOCUMENTED_SUPPORTED | Current and version-specific tag deletion. |
| GetObject | DOCUMENTED_SUPPORTED | Full/range reads, conditions, metadata, encryption, checksums. |
| GetObjectAcl | DOCUMENTED_UNSUPPORTED | AIStor directs ACL use cases toward policies; test expected rejection separately from policy behavior. |
| GetObjectAnnotation | UNKNOWN | Newer object annotation API; investigate documentation and feature availability. |
| GetObjectAttributes | DOCUMENTED_SUPPORTED | Object size, parts, storage/checksum attributes and authorization. |
| GetObjectLegalHold | DOCUMENTED_SUPPORTED | Version-specific legal hold state. |
| GetObjectLockConfiguration | DOCUMENTED_SUPPORTED | Bucket-level Object Lock configuration. |
| GetObjectRetention | DOCUMENTED_SUPPORTED | Version-specific retention mode/date. |
| GetObjectTagging | DOCUMENTED_SUPPORTED | Current and version-specific tag retrieval. |
| GetObjectTorrent | UNKNOWN | Legacy torrent API; not classified by AIStor compatibility page. |
| GetPart | UNKNOWN | AWS catalogue operation; verify current API semantics and AIStor applicability. |
| HeadObject | DOCUMENTED_SUPPORTED | Metadata, conditions, ranges/partNumber where applicable, encryption. |
| ListMultipartUploads | DOCUMENTED_DIFFERENCE | AIStor documents that the exact object name is required as the prefix; test pagination and prefix boundaries. |
| ListObjectAnnotations | UNKNOWN | Newer object annotation listing API; investigate. |
| ListObjects | DOCUMENTED_SUPPORTED | V1 marker/delimiter/prefix/encoding behavior. |
| ListObjectsV2 | DOCUMENTED_SUPPORTED | Continuation token, start-after, delimiter, encoding and pagination. |
| ListObjectVersions | DOCUMENTED_SUPPORTED | Version/delete-marker listing and pagination. |
| ListParts | DOCUMENTED_SUPPORTED | Part listing and pagination. |
| PutObject | DOCUMENTED_SUPPORTED | Payload, metadata, tags, encryption, checksums, conditions and overwrite semantics. |
| PutObjectAcl | DOCUMENTED_UNSUPPORTED | AIStor directs ACL use cases toward policies. |
| PutObjectAnnotation | UNKNOWN | Newer object annotation API; investigate. |
| PutObjectLegalHold | DOCUMENTED_SUPPORTED | Legal hold enable/disable and authorization. |
| PutObjectLockConfiguration | DOCUMENTED_SUPPORTED | Bucket default retention and lock configuration. |
| PutObjectRetention | DOCUMENTED_SUPPORTED | Governance/compliance retention and bypass permissions. |
| PutObjectTagging | DOCUMENTED_SUPPORTED | Tag replacement, versioning and authorization. |
| RenameObject | UNKNOWN | Newer API; verify AIStor support and whether it is restricted to directory buckets. |
| RestoreObject | DOCUMENTED_SUPPORTED | Restore request behavior where applicable; validate storage-class prerequisites. |
| SelectObjectContent | DOCUMENTED_SUPPORTED | SQL expressions, supported formats, event-stream completion/errors. |
| UploadPart | DOCUMENTED_SUPPORTED | Part sizing, retries, overwrite, checksums and ordering where mode requires it. |
| UploadPartCopy | DOCUMENTED_SUPPORTED | Source ranges, source conditions, encryption and part boundaries. |
| UpdateObjectEncryption | UNKNOWN | Newer API; investigate AIStor encryption management support. |
| WriteGetObjectResponse | OUT_OF_SCOPE_PROFILE | S3 Object Lambda response API; treat Object Lambda as a separate integration profile, not a normal object-store operation. |

### Bucket operations

| AWS API operation | AIStor baseline | Notes / initial validation direction |
|---|---|---|
| CreateBucket | DOCUMENTED_SUPPORTED | Naming, location/configuration, Object Lock creation and idempotency/error behavior. |
| CreateBucketMetadataConfiguration | UNKNOWN | New metadata configuration API; investigate AIStor Tables/metadata feature mapping. |
| CreateBucketMetadataTableConfiguration | UNKNOWN | New metadata table configuration API; investigate AIStor Tables profile. |
| DeleteBucket | DOCUMENTED_SUPPORTED | Empty/non-empty, versioned bucket and framework-owned-resource cleanup. |
| DeleteBucketAnalyticsConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| DeleteBucketCors | DOCUMENTED_SUPPORTED | Remove CORS and verify subsequent preflight behavior. |
| DeleteBucketEncryption | DOCUMENTED_SUPPORTED | Remove encryption configuration; verify defaults and existing-object behavior. |
| DeleteBucketIntelligentTieringConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| DeleteBucketInventoryConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| DeleteBucketLifecycle | DOCUMENTED_SUPPORTED | Remove lifecycle configuration and verify. |
| DeleteBucketMetadataConfiguration | UNKNOWN | New metadata configuration API; investigate. |
| DeleteBucketMetadataTableConfiguration | UNKNOWN | New metadata table configuration API; investigate. |
| DeleteBucketMetricsConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| DeleteBucketOwnershipControls | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| DeleteBucketPolicy | DOCUMENTED_SUPPORTED | Policy removal and default-deny verification. |
| DeleteBucketReplication | DOCUMENTED_SUPPORTED | Remove replication configuration; distinguish configuration removal from backlog drain. |
| DeleteBucketTagging | DOCUMENTED_SUPPORTED | Remove bucket tags and verify. |
| DeleteBucketWebsite | UNKNOWN | AIStor explicitly lists PutBucketWebsite as unsupported, but does not list this delete operation in that section. Keep unknown until verified. |
| DeletePublicAccessBlock | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketAbac | UNKNOWN | Newer bucket ABAC API; investigate separately from AIStor PBAC/IAM policy support. |
| GetBucketAccelerateConfiguration | UNKNOWN | AIStor lists Put/Delete accelerate as unsupported, but not this Get operation. |
| GetBucketAcl | UNKNOWN | ACL alternative is documented as policies; exact Get operation is not explicitly named in the compatibility unsupported list. Verify behavior before reclassification. |
| GetBucketAnalyticsConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketCors | DOCUMENTED_SUPPORTED | Origin/method/header/expose/max-age behavior. |
| GetBucketDefaultStorageClass | UNKNOWN | Not explicitly classified by AIStor compatibility page. |
| GetBucketEncryption | DOCUMENTED_SUPPORTED | SSE-S3/SSE-KMS/SSE-C configuration as supported by the environment. |
| GetBucketIntelligentTieringConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketInventoryConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketLifecycle | DOCUMENTED_SUPPORTED | Legacy lifecycle API and response compatibility. |
| GetBucketLifecycleConfiguration | DOCUMENTED_SUPPORTED | Current lifecycle API, rule ordering and filters. |
| GetBucketLocation | DOCUMENTED_SUPPORTED | Region/location response and SDK compatibility. |
| GetBucketLogging | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketMetadataConfiguration | UNKNOWN | New metadata configuration API; investigate. |
| GetBucketMetadataTableConfiguration | UNKNOWN | New metadata table configuration API; investigate. |
| GetBucketMetricsConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketNotification | DOCUMENTED_SUPPORTED | Legacy notification configuration API. |
| GetBucketNotificationConfiguration | DOCUMENTED_SUPPORTED | Current notification API and target configuration. |
| GetBucketOwnershipControls | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| GetBucketPolicy | DOCUMENTED_SUPPORTED | Policy retrieval, canonicalization and authorization. |
| GetBucketPolicyStatus | DOCUMENTED_SUPPORTED | Public-policy status semantics; do not conflate with PublicAccessBlock API. |
| GetBucketReplication | DOCUMENTED_SUPPORTED | Replication rule readback and role/configuration state. |
| GetBucketRequestPayment | UNKNOWN | AIStor lists Put/Delete request-payment as unsupported, but not this Get operation. |
| GetBucketTagging | DOCUMENTED_SUPPORTED | Tag retrieval and authorization. |
| GetBucketVersioning | DOCUMENTED_SUPPORTED | Enabled/suspended/unversioned states and MFA-delete behavior if applicable. |
| GetBucketWebsite | UNKNOWN | AIStor lists PutBucketWebsite as unsupported; this Get operation is not explicitly named. |
| GetPublicAccessBlock | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| HeadBucket | DOCUMENTED_SUPPORTED | Existence, authorization and status/header behavior. |
| ListBucketAnalyticsConfigurations | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| ListBucketIntelligentTieringConfigurations | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| ListBucketInventoryConfigurations | UNKNOWN | AWS catalogue operation; AIStor lists Get/Put/Delete inventory as unsupported but does not explicitly list this List operation. |
| ListBucketMetricsConfigurations | UNKNOWN | AIStor lists Get/Put/Delete metrics as unsupported but does not explicitly list this List operation. |
| ListBuckets | DOCUMENTED_SUPPORTED | Tenant-scoped visibility and pagination where supported. |
| ListDirectoryBuckets | CONDITIONAL | Directory bucket/S3 Express profile; do not include in standard-mode expectations without confirming mode. |
| PutBucketAbac | UNKNOWN | Newer bucket ABAC API; separate from IAM policy-based tenancy until verified. |
| PutBucketAccelerateConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketAcl | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported; use policies for access control. |
| PutBucketAnalyticsConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketCors | DOCUMENTED_SUPPORTED | CORS rule validation and actual browser-style requests. |
| PutBucketDefaultStorageClass | UNKNOWN | Not explicitly classified by AIStor compatibility page. |
| PutBucketEncryption | DOCUMENTED_SUPPORTED | Encryption modes and KMS prerequisites. |
| PutBucketIntelligentTieringConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketInventoryConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketLifecycle | DOCUMENTED_SUPPORTED | Lifecycle rule behavior; AbortIncompleteMultipartUpload action is a documented difference/unsupported action. |
| PutBucketLifecycleConfiguration | DOCUMENTED_SUPPORTED | Current lifecycle API and supported action matrix. |
| PutBucketLogging | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketMetricsConfiguration | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketNotification | DOCUMENTED_SUPPORTED | Legacy notification configuration. |
| PutBucketNotificationConfiguration | DOCUMENTED_SUPPORTED | Current notification configuration and delivery. |
| PutBucketOwnershipControls | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketPolicy | DOCUMENTED_SUPPORTED | Positive/negative policy evaluation and policy size/condition boundaries. |
| PutBucketReplication | DOCUMENTED_SUPPORTED | Active-passive and bidirectional rules, versioning, filters, delete markers. |
| PutBucketRequestPayment | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| PutBucketTagging | DOCUMENTED_SUPPORTED | Tag set replacement and limits. |
| PutBucketVersioning | DOCUMENTED_SUPPORTED | Enable/suspend transitions and versioning prerequisites. |
| PutBucketWebsite | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported; external web server is the documented alternative. |
| PutPublicAccessBlock | DOCUMENTED_UNSUPPORTED | Explicitly listed unsupported. |
| UpdateBucketMetadataAnnotationTableConfiguration | UNKNOWN | New metadata/annotation table API; investigate AIStor Tables/metadata integration. |
| UpdateBucketMetadataInventoryTableConfiguration | UNKNOWN | New metadata/inventory table API; investigate. |
| UpdateBucketMetadataJournalTableConfiguration | UNKNOWN | New metadata/journal table API; investigate. |

### Session and directory-bucket operations

| AWS API operation | AIStor baseline | Notes / initial validation direction |
|---|---|---|
| CreateSession | CONDITIONAL | Explicitly listed by AIStor; associate with S3 Express/directory bucket session semantics and validate only in that profile. |

## Cross-cutting capabilities that are not standalone operations

These must be represented as test dimensions across applicable APIs rather than treated as one API test each:

- Conditional headers: `If-Match`, `If-None-Match`, `If-Modified-Since`, `If-Unmodified-Since`, and `x-amz-copy-source-if-*`.
- Checksums: CRC32, CRC32C, CRC64NVME, SHA1, SHA256, plus AIStor-documented MD5, SHA512, XXHASH64, XXHASH3 and XXHASH128 extensions.
- Addressing: path-style and virtual-host-style; TLS/SNI and endpoint routing.
- Authentication: SigV4, tenant-scoped access keys/service accounts, STS-issued credentials, expiry and revocation.
- Authorization: action/resource scoping, bucket/object ARN behavior, prefix restrictions, condition keys, explicit deny, default deny.
- Encryption: SSE-S3, SSE-KMS and SSE-C where supported; key-provider availability and error behavior.
- Versioning/Object Lock: current and non-current versions, delete markers, legal holds, retention and bypass permissions.
- Pagination: every operation with a marker, continuation token, upload marker or version marker.
- Error semantics: HTTP status, S3 error code, request ID, retryability and no-side-effect assertions.
- S3 Express: separate profile with its own supported/disabled API list and behavioral rules. Do not merge its support matrix into standard mode.

## Inventory findings and follow-up work

1. The AWS API page contains operations absent from the AIStor compatibility page, including metadata configuration/table operations, object annotations, ABAC, RenameObject, GetPart and UpdateObjectEncryption. They remain `UNKNOWN`.
2. The AIStor page explicitly documents only a subset. The compatibility page's unsupported section is not a universal inference rule for similarly named Get/List/Delete operations.
3. `ListDirectoryBuckets` and `CreateSession` must be tied to the S3 Express/directory-bucket profile. The S3 Express page documents a separate restricted API surface.
4. The Object Lambda `WriteGetObjectResponse` operation is kept visible as a separate integration profile and is not silently counted as ordinary object-store coverage.
5. This matrix contains 119 API operations. The AWS Service Reference snapshot includes a broader set of 198 operations, including S3 control-plane and adjacent APIs; the generated CSV identifies the 119 current matrix rows. AWS publishes mappings for 103 of those 119 operations. The other 16 remain uncertain, and AIStor-specific IAM behavior remains unqualified.
6. The next evidence pass must resolve ambiguous entries (for example GetBucketAcl, GetBucketWebsite, DeleteBucketWebsite, ListBucketInventoryConfigurations and ListBucketMetricsConfigurations) using release-specific docs and controlled requests.
7. For every test result, record the exact AIStor build, standard/S3 Express mode, server configuration, identity provider, KMS setup, SDK/CLI version and test-catalogue revision.

## Sources

- [AWS S3 API Operations](https://docs.aws.amazon.com/AmazonS3/latest/API/API_Operations_Amazon_Simple_Storage_Service.html) — operation-name baseline.
- [AIStor S3 API Compatibility](https://docs.min.io/aistor/developers/s3-api-compatibility/) — explicit supported/unsupported baseline and documented differences.
- [AIStor S3 Express Mode](https://docs.min.io/aistor/reference/aistor-server/s3-express/) — separate directory-bucket mode and mode-specific API restrictions.
- [AIStor Developers: S3 API subset statement](https://docs.min.io/aistor/developers/) — confirms the documented subset framing.
- [AWS S3 Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html) — IAM actions, resources and condition-key discovery; not a substitute for the API operation list.
- [Generated AWS S3 operation-to-IAM mapping](../../generated/iam/s3-api-operation-iam-mapping.csv) — AWS-published mappings only; uncertain rows are not inferred.

## Revision history

- 2026-12-23: First complete name-by-name comparison against the AWS API Operations page available on this date. Unknown and ambiguous entries intentionally remain unclassified pending evidence.
