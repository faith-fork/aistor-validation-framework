# AIStor feature capability matrix

**Status:** Initial feature map; detailed scenario IDs to be added.

| Domain | Capability areas | Prerequisites / notes | Initial priority |
|---|---|---|---|
| Versioning | enable, suspend, version listing, version GET/delete, delete markers, null versions | bucket and version state | P0 |
| Object Lock | governance, compliance, legal hold, default retention, per-version retention | versioning; retention-specific setup | P0 |
| Bucket replication | one-way, two-way, existing objects, tags/metadata, delete markers, version deletes, resync | two AIStor clusters, matching object-store versions, versioning, network and permissions | P0 |
| Site replication | peer-site synchronization, IAM/config sync, recovery/resync | same IDP/configuration and AIStor version; special initial-state and load-balancer prerequisites | P1 / high impact |
| Batch replication | selected-object backfill, retry, status | replication target and batch framework | P1 |
| Multipart | part lifecycle, copy, abort, list, completion | dedicated test bucket | P0 |
| Lifecycle | current/noncurrent expiration, markers, filters, rule updates | versioning interactions; some actions documented unsupported | P1 |
| Encryption | SSE-S3, SSE-C, KMS-backed paths as configured | key provider and credentials where applicable | P1 |
| Checksums | standard and AIStor extension algorithms, full/composite | SDK and raw protocol verification | P1 |
| Notifications | event rules and actual target delivery | disposable webhook/queue target | P1 |
| CORS | origin/method/header behavior | browser-like OPTIONS/HTTP checks | P2 |
| IAM/PBAC | users, groups, policies, service accounts, policy conditions | built-in IDP or external provider | P0 |
| STS | temporary credentials and supported identity-provider flows | configured IDP and flow-specific setup | P1 |
| Quotas | bucket quota enforcement and usage reporting | configured quota feature; account for documented evaluation behavior | P2 |
| QoS | request-rate/concurrency and network bandwidth controls | AIStor QoS components/configuration | P2 |
| S3 over RDMA | GetObject, PutObject, UploadPart RDMA path and fallback | RDMA build, supported client, RDMA hardware/network | Optional profile |
| S3 Express mode | mode-specific APIs and AppendObject behavior | separate AIStor mode profile | Separate profile |
| Presigned requests | GET/PUT, expiry, signature and policy behavior | client-generated signatures | P1 |
| Object Select | expressions and supported input/output formats | supported object formats | P2 |

## Important replication distinctions

- Bucket replication synchronizes objects between selected buckets on separate AIStor clusters.
- Two-way bucket replication requires rules configured in both directions.
- Site replication is deployment-wide and synchronizes more than object data, including selected IAM and bucket configuration.
- Batch replication is for selected or backfill data movement.
- `mc mirror` is client-side synchronization and does not preserve all object history/metadata; it is not a substitute for server-side replication.

## Version-sensitive evidence

Record version applicability for every feature. For example, site-replication behavior and lifecycle interactions have changed across releases. Do not hard-code a timeless expectation from a current documentation page.

## Sources

- [AIStor S3 API Compatibility](https://docs.min.io/aistor/developers/s3-api-compatibility/)
- [AIStor Bucket Replication](https://docs.min.io/aistor/administration/replication/bucket-replication/)
- [AIStor Site Replication](https://docs.min.io/aistor/administration/replication/site-replication/)
- [AIStor Versioning](https://docs.min.io/aistor/administration/objects-and-versioning/versioning/)
- [AIStor Object Lock](https://docs.min.io/aistor/administration/object-locking-and-immutability/)
- [AIStor IAM](https://docs.min.io/aistor/administration/iam/)
- [AIStor Multi-Tenancy](https://docs.min.io/aistor/administration/multi-tenancy/)
