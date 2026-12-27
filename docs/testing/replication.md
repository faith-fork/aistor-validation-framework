# Cross-cluster replication test strategy

The first tests are proposed in the [bucket replication plan](bucket-replication-plan.md).

## 1. Replication mechanisms are separate test tracks

| Mechanism | Scope | Framework treatment |
|---|---|---|
| Bucket replication | Selected source/destination buckets | Core cross-cluster suite |
| Site replication | Peer deployments and deployment configuration | Separate high-impact qualification |
| Batch replication | Selected object sets/backfill | Separate workflow suite |
| mc mirror | Client-side bucket/directory sync | Optional comparison tool, not server-side replication |

## 2. Bucket replication topologies

### Active-passive (one-way)
Configure Cluster A bucket to replicate to Cluster B bucket. The suite validates source writes, destination convergence, destination outage/recovery, replication status, and controlled application failover/failback as a separate integration test.

### Active-active (two-way)
Configure A→B and B→A. Validate writes from both sites, concurrent writes to distinct keys, same-key concurrent mutations, deletes, versions, metadata, tags, and convergence. Do not assume conflict-free behavior for concurrent writes to the same key; characterize and document observed behavior.

## 3. Prerequisites

AIStor documentation states that server-side bucket replication is between separate AIStor clusters running matching Object Store versions and requires versioning. Object Lock replication requires Object Lock enabled on both buckets. Record replication permissions, network connectivity, encryption/KMS prerequisites, and bucket configuration.

## 4. Bucket replication scenario groups

- rule create/read/update/delete;
- one-way new-object replication;
- existing-object replication enabled/disabled;
- prefix and tag filters;
- priority and overlapping rules;
- metadata and user metadata;
- tags;
- object versions and overwrite history;
- delete marker replication;
- specific-version deletion;
- multipart and large objects;
- Object Lock retention and legal hold;
- source/destination encryption;
- destination unavailable and recovery;
- replication backlog, status, retry, resynchronization;
- destination bucket policy and credential failures;
- multiple destinations where supported;
- lifecycle interactions and expiry on each site.

Important documented behavior to encode:
- AIStor documents that lifecycle-created delete markers are not replicated by bucket replication; configure and test lifecycle independently at each site.
- AIStor documents that active-active replication can produce duplicate delete markers in certain concurrent or outage scenarios. Tests should characterize this behavior, not assume a single marker.
- Existing-object replication can be configured; versionless objects may be excluded.
- The source/destination buckets must satisfy version and Object Lock prerequisites.

## 5. Site replication suite

Site replication is a deployment-wide feature and is not interchangeable with bucket replication. The AIStor documentation states that peer sites must use the same identity provider and configuration, matching AIStor versions, and appropriate load-balancer/reverse-proxy endpoints. Initial setup requires only one site to contain data; other peer sites must be empty of buckets and objects. It also enables bucket versioning across replicated sites.

Therefore:
- do not run site-replication setup against a cluster containing customer data;
- use a disposable qualification environment or explicitly approved empty test clusters;
- capture and review bucket/IAM configuration backups before setup;
- validate bidirectional server-to-server connectivity;
- test IAM, users, groups, policies, bucket configuration, object data, recovery and resynchronization;
- test application routing/failover separately from data replication.

## 6. Replication measurements

For every object mutation record:
- source operation timestamp;
- source version ID;
- source replication status where exposed;
- destination first-visible timestamp;
- destination version ID;
- destination payload digest;
- metadata/tags/retention comparison;
- convergence duration;
- retry or failure status.

Report replication lag distributions (min/median/p95/max) separately from functional pass/fail.

## 7. Sources

- [AIStor Replication overview](https://docs.min.io/aistor/administration/replication/)
- [AIStor Bucket Replication](https://docs.min.io/aistor/administration/replication/bucket-replication/)
- [AIStor Bucket Replication Requirements](https://docs.min.io/aistor/administration/replication/bucket-replication/bucket-replication-requirements/)
- [AIStor Site Replication](https://docs.min.io/aistor/administration/replication/site-replication/)
