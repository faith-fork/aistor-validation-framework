# Scope and non-goals

## In scope for the initial product

- AWS S3 API inventory and AIStor compatibility classification.
- S3 bucket and object operations.
- Multipart uploads and multipart copy.
- Versioning and version-specific operations.
- Object Lock, retention, and legal hold.
- Bucket lifecycle, tagging, encryption, CORS, and notifications where supported/configured.
- Conditional requests, checksums, metadata, range requests, and presigned URLs.
- IAM/PBAC, users, groups, service accounts/access keys, and applicable STS flows.
- Logical tenant isolation using bucket and prefix policies.
- Bucket-level quota/QoS validation where enabled and documented.
- One-way and two-way bucket replication.
- Site replication qualification as a separate, high-impact test track.
- Basic resilience and workload qualification as opt-in activities.
- Upgrade regression and capability-delta reporting.

## Explicitly out of scope for initial implementation

- Production data validation or modification.
- Automatic node shutdown, disk removal, or destructive infrastructure fault injection.
- Automatic upgrade or rollback of AIStor itself.
- Performance benchmarking as a substitute for functional correctness.
- Full conformance certification against every AWS S3 behavior without a defined normative specification and test corpus.
- Other object-store vendors as initial targets.
- AIStor Tables/Iceberg REST Catalog and SFTP functional suites. These may be future product modules, not part of the initial S3 scorecard.
- Automatic configuration of enterprise identity providers or KMS infrastructure.

## Important boundaries

- Bucket replication is not site replication.
- Replication is not application failover; client routing and failover behavior require separate infrastructure and application tests.
- API compatibility is not identical to SDK compatibility.
- A documented unsupported operation is not a defect unless the project explicitly defines a product requirement that it be available.
- A feature that requires a license, KMS, IDP, or special build must be classified as conditional until the prerequisite is verified.

## Safety boundary

The framework may create, mutate, and delete only resources it has created and recorded as belonging to the current run or its managed test namespace. It must refuse cleanup if ownership cannot be proven. Global IAM, root credentials, cluster topology, and production buckets are not routine test targets.
