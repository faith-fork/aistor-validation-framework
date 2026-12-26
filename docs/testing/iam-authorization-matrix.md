# IAM action, resource and condition-key qualification design

**Status:** Phase 0B AWS metadata snapshot and generated mapping available; AIStor-observed support mapping remains pending.
**AWS snapshot retrieved:** 2026-12-24T03:03:05Z
**Primary implementation target:** AIStor IAM/PBAC with logical tenants; AWS S3 authorization semantics are the reference model, not an assumption of perfect parity.

## 1. Why this is a separate inventory

An S3 API operation is not equivalent to one IAM action. AWS may publish multiple authorizer associations for an operation, and one IAM action can authorize multiple operations. These associations do not establish that every listed action is required for every request context. The minimum permissions for an operation remain `UNKNOWN` unless request-specific evidence establishes them. AWS also defines permission-only actions that are not invoked directly through an API. Resource types and condition keys can vary by action and resource type.

Therefore the framework must maintain three linked inventories:

1. **API operation inventory:** what the client calls (see [AWS S3 API operation matrix](../capability-inventory/aws-s3-operation-matrix.md)).
2. **Authorization inventory:** IAM action, resource type, condition keys and permission-only classification; include access level only after separately sourced evidence is captured.
3. **AIStor behavior inventory:** whether the target AIStor release accepts and enforces each action/resource/condition combination.

Do not derive an authorization result solely from an API name or SDK method name.

## 2. Authoritative metadata sources

AWS publishes machine-readable Service Authorization Reference data. The S3 service document is:

- [AWS S3 Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html)
- [AWS programmatic service reference documentation](https://docs.aws.amazon.com/service-authorization/latest/reference/service-reference.html)
- [AWS S3 service JSON](https://servicereference.us-east-1.amazonaws.com/v1/s3/s3.json)
- [AWS S3 API operation catalogue](https://docs.aws.amazon.com/AmazonS3/latest/API/API_Operations_Amazon_Simple_Storage_Service.html)

The preserved machine-readable JSON is the ingestion source for:
- `Actions[].Name`;
- `Actions[].ActionConditionKeys`;
- `Actions[].Resources[].Name`;
- `Actions[].Annotations` and `Actions[].SupportedBy`;
- resource ARN formats and resource condition-key references;
- service condition-key names and types;
- operation-to-authorized-action mappings where supplied;
- operation SDK names, methods and packages;
- action classifications based on either a published operation association, explicit permission-only evidence, or no operation mapping.

This snapshot does **not** contain resource-required indicators or access levels in the normalized fields. Do not infer them. Treat enrichment from the separate AWS Service Authorization Reference action/resource and operation tables as future work, with separately recorded source provenance.

The original response is preserved at [`data/aws-service-reference/s3.json`](../../data/aws-service-reference/s3.json). Its provenance and SHA-256 are recorded in [`s3.provenance.json`](../../data/aws-service-reference/s3.provenance.json). The recorded retrieval command used `curl --fail --silent --show-error --location` against the AWS endpoint; the UTC timestamp was captured immediately before the request. The SHA-256 test checks snapshot/sidecar consistency. It does not independently authenticate that AWS served the file. Deterministic normalized output and the operation mapping are in [`generated/iam/`](../../generated/iam/), produced by [`tools/generate_iam_inventory.py`](../../tools/generate_iam_inventory.py). Regenerate with `python3 tools/generate_iam_inventory.py`; validate with `python3 -m unittest discover -s tests -v`.

The captured AWS source contains 183 actions, 13 resource types, 64 condition keys and 198 service-reference operations. The 198 rows include S3 control-plane and adjacent API operations beyond the 119 operations in this repository's current S3 operation matrix; the CSV marks those 119 rows with `in_operation_matrix=True`. Of the current matrix operations, 103 have an AWS-published S3 authorizer association and 16 remain uncertain. Across all 198 source operations, 175 have one or more `s3:` authorizer associations and 23 have none; 19 operations have multiple S3 authorizer associations. CSV status `AWS_PUBLISHED` means the snapshot contains an S3 `AuthorizedActions` entry. It does not mean that the actions are all required for every request, and it does not mean AIStor supports them. Each row therefore records `minimum_permissions_status=UNKNOWN` and an empty `minimum_required_actions` field. Uncertain operation names and reasons are recorded in the CSV. The generator stops without writing output if a matrix row is malformed or repeated, if an operation is not in the snapshot, or if the row count differs from the count the matrix declares.

The action classification has three states: 150 `HAS_OPERATION_MAPPING`, 2 `PERMISSION_ONLY`, and 31 `NO_OPERATION_MAPPING`. `PERMISSION_ONLY` is assigned only from the separately recorded AWS reference evidence in [`s3-permission-only-evidence.json`](../../data/aws-service-reference/s3-permission-only-evidence.json), whose explicit action list is `InitiateReplication` and `PauseReplication`. A [dated excerpt](../../data/aws-service-reference/s3-permission-only-capture.json) of that AWS section, captured on 2026-12-26, lists the same two actions. Absence of an `AuthorizedActions` entry alone produces `NO_OPERATION_MAPPING`, not `PERMISSION_ONLY`. The current matrix's uncertain operations are `CreateSession`, `DeleteObjectAnnotation`, `GetBucketAbac`, `GetBucketDefaultStorageClass`, `GetObjectAnnotation`, `GetPart`, `ListDirectoryBuckets`, `ListObjectAnnotations`, `PutBucketAbac`, `PutBucketDefaultStorageClass`, `PutBucketNotification`, `PutObjectAnnotation`, `RenameObject`, `UpdateBucketMetadataAnnotationTableConfiguration`, `UpdateObjectEncryption` and `WriteGetObjectResponse`.

The snapshot action records do not document any `DependentActions` fields; the generated dependency lists are therefore empty, not inferred. AWS notes that operation-to-action data is not available for every service/operation and that Forward Access Session permissions may not be represented. Treat missing mappings as uncertain and revisit after source refresh.

AWS metadata is a reference for test design. AIStor's actual supported IAM actions, resource ARN forms, condition keys, and semantics must be independently documented or observed for each AIStor build.

## 3. Normalized authorization record

Each record in the future generated inventory must contain:

| Field | Meaning |
|---|---|
| `name` | Canonical S3 action name without the `s3:` prefix. |
| `action_kind` | `HAS_OPERATION_MAPPING`, `PERMISSION_ONLY` only when named by explicit evidence, or `NO_OPERATION_MAPPING` when neither condition is established. |
| `api_operations` | AWS service-reference operations associated with this action; empty when none are listed. |
| `annotations` | AWS action properties when present. |
| `supported_by` | AWS Access Analyzer and action-last-accessed support flags. |
| `resource_types` | Resource type names listed for the action. Required-resource indicators are unavailable in this snapshot. |
| `condition_keys` | Condition-key names listed for the action; request-specific minimum policy semantics are not inferred. |
| `dependent_actions` | AWS-documented dependent actions when present; this snapshot has no `DependentActions` field. |
| `aws_source_version` | Retrieval timestamp and source document revision/hash. |
| `aistor_version` | AIStor build against which behavior was qualified. |
| `aistor_status` | DOCUMENTED_SUPPORTED / DOCUMENTED_UNSUPPORTED / CONDITIONAL / OBSERVED_SUPPORTED / OBSERVED_UNSUPPORTED / UNKNOWN. |
| `evidence_refs` | Documentation URL, test ID, run ID and evidence artifact references. |

The source JSON must be retained unmodified. Generated normalized data must be reproducible from that snapshot plus the separately recorded permission-only evidence. Resource-required indicators and access levels are not currently represented in the generated contract; add them only after separately sourced AWS evidence is captured and reviewed.

## 4. Required authorization test patterns

Every action/resource combination that is in scope should be evaluated through a consistent policy fixture set, where meaningful:

| Pattern | Policy intent | Assertion |
|---|---|---|
| Explicit allow | Grant exactly one action on one resource | Operation succeeds; expected state change occurs. |
| Default deny | No matching allow | Operation is denied; no side effect occurs. |
| Explicit deny | Matching allow plus explicit deny | Deny wins; no side effect occurs. |
| Wrong resource | Action allowed on a different bucket/object | Target resource remains inaccessible. |
| Wrong prefix | Allow one prefix, request sibling/outside prefix | Out-of-scope key denied; no data leak. |
| Wrong resource type | Use bucket ARN where object ARN is required, and vice versa | Policy does not accidentally grant access. |
| Group inheritance | Grant via group membership | Expected access is inherited and revoked after membership removal. |
| Multiple policies | Combine applicable policies | Effective access matches documented policy composition. |
| Condition match | Condition evaluates true | Request allowed only where intended. |
| Condition mismatch | Condition evaluates false or key absent | Request denied where condition is required. |
| Credential revocation | Disable/delete identity or revoke access key | Subsequent requests fail; old credentials do not remain usable beyond documented propagation. |
| Session expiry | Expired or malformed STS session | Request rejected; no side effect. |
| Policy mutation | Change policy after credential issuance | Effective permissions follow documented update semantics. |

For negative cases, use a separate authorized observer identity to verify that object bytes, versions, tags, multipart state, and bucket configuration did not change.

## 5. Mandatory tenant-isolation scenarios

For two tenants A and B, test at minimum:

- A cannot list B's buckets or discover B's prefixes.
- A cannot GET, HEAD, PUT, COPY, DELETE, tag, or enumerate versions in B's namespace.
- A cannot enumerate, abort, complete, or upload parts into B's multipart uploads.
- A cannot read or mutate B's bucket policy, versioning, lifecycle, CORS, encryption, notification, replication, tagging, or Object Lock configuration.
- A cannot create, modify, attach, or delete B's users, groups, policies, service accounts, or credentials.
- A cannot use an access key or STS credential after it is disabled, revoked, expired, or otherwise invalid.
- A cannot escape an allowed prefix through unusual key names, encoded separators, dot segments, repeated separators, or copy-source parsing.
- B's authorized observer verifies that denied requests made no state changes.

Do not assume that hiding a bucket from ListBuckets is equivalent to denying access to its contents. Test discovery and direct resource access independently.

## 6. High-value S3 authorization combinations

The initial scenario catalogue should prioritize:

- Bucket listing versus object listing.
- Object GET/HEAD versus object PUT/DELETE.
- Version listing versus GetObjectVersion/DeleteObjectVersion.
- Multipart create/upload/list/abort/complete.
- CopyObject source-read and destination-write permissions, including versioned source objects.
- Object tagging and version-specific tagging.
- Object Lock retention/legal hold and governance bypass.
- Bucket policy read/write/delete.
- Bucket replication read/write/delete.
- Bucket encryption and lifecycle configuration.
- Notification and CORS configuration.
- Checksums and GetObjectAttributes.
- Conditional request headers under both allowed and denied policies.
- Presigned URL generation/use, expiry, signature age and policy changes.
- STS session token use, expiration, identity-provider claim mapping and revocation behavior.

Some operations have multiple AWS-published authorizer associations. These lists are not proof that all listed actions are required together. Test individual actions where meaningful, and keep the minimum-required-permissions result `UNKNOWN` until request-specific AWS evidence or controlled authorization evidence establishes a minimum set. Record the difference between API permission and configuration/administrative permission.

## 7. AIStor-specific authorization considerations

AIStor documents policy-based access control and identity integrations including its built-in identity manager, OIDC and LDAP/Active Directory. The framework must model the selected provider as an environment profile.

Important separation:
- **S3 data plane:** ordinary tenant-scoped S3 API calls.
- **IAM/identity administration:** users, groups, policies, service accounts, access keys and identity-provider integration.
- **AIStor Admin API:** cluster administration; separate adapter and test profile.
- **STS:** temporary credentials and federation flows; separate authentication test group.

Root credentials may be used only by the setup/teardown adapter for explicitly approved framework-owned resources. They must not be used for ordinary S3 authorization assertions.

## 8. Acceptance criteria for this inventory

The [roadmap](../roadmap/phase-plan.md) defines when each phase is done. This section only assigns the work.

**Phase 0B, AWS metadata only:**
1. The raw AWS S3 service JSON is snapshotted with retrieval date and SHA-256.
2. All AWS S3 IAM actions, permission-only actions, resources and condition keys are normalized.
3. API-operation-to-action mappings are retained where AWS publishes them; missing mappings remain explicitly uncertain.
4. AWS metadata is never presented as AIStor support, including for condition keys.
5. An independent review decision is recorded.

**Later phases, not needed for Phase 0B:**

| Work | Phase |
|---|---|
| Positive and negative authorization scenarios designed for each in-scope action, where meaningful | 0C |
| Tenant-isolation scenarios covering bucket and object/prefix boundaries | 0C design, 2 execution |
| AIStor-documented and observed support for actions, resources and condition keys, recorded separately | 2 |
| Reports showing API operation coverage and IAM action coverage independently | 2 |

## 9. Sources

- [AIStor IAM](https://docs.min.io/aistor/administration/iam/)
- [AIStor Multi-Tenancy](https://docs.min.io/aistor/administration/multi-tenancy/)
- [AIStor policy-based access control](https://docs.min.io/aistor/administration/iam/access/)
- [AWS S3 Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html)
- [AWS programmatic Service Authorization Reference](https://docs.aws.amazon.com/service-authorization/latest/reference/service-reference.html)
- [AWS S3 service JSON](https://servicereference.us-east-1.amazonaws.com/v1/s3/s3.json)

## Revision history

- 2026-12-26: Separated Phase 0B acceptance criteria from later-phase work; added a dated permission-only excerpt.
- 2026-12-23: Initial authorization inventory schema, test patterns and acceptance criteria. Raw AWS JSON ingestion and AIStor action-level evidence remain pending.
