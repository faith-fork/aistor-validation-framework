# Execution lifecycle and dependency model

These are requirements. The [implementation status](#implementation-status) table says what exists today.

## Run lifecycle

```mermaid
stateDiagram-v2
    [*] --> Requested
    Requested --> Preflight
    Preflight --> Planned: valid target and inputs
    Preflight --> Aborted: unsafe or invalid
    Preflight --> Cancelled: nothing to clean
    Planned --> Cancelled: nothing to clean
    Preflight --> Interrupted: process or host died
    Planned --> Interrupted: process or host died
    Planned --> Provisioning
    Provisioning --> Running
    Provisioning --> Cleanup
    Running --> Verifying
    Verifying --> Recording
    Recording --> Cleanup
    Cleanup --> Completed
    Provisioning --> CancelRequested
    Running --> CancelRequested
    Verifying --> CancelRequested
    CancelRequested --> CancelCleanup
    CancelCleanup --> Cancelled
    Provisioning --> Interrupted: process or host died
    Running --> Interrupted: process or host died
    Cleanup --> Interrupted: process died or cleanup was stopped
    CancelCleanup --> Interrupted: process died or cleanup was stopped
    Interrupted --> Interrupted: reconcile
    Aborted --> [*]
    Completed --> [*]
    Cancelled --> [*]
    Interrupted --> [*]
```

## Preflight

- Confirm cluster endpoints and cluster identities.
- Capture AIStor version/build and relevant topology metadata.
- Validate credentials without exposing them.
- Validate required feature prerequisites.
- Validate that the target environment is approved for the selected profile.
- Check existing run namespace collisions.
- Confirm sufficient free test namespace and configured workload limits.
- Refuse high-risk suites unless explicitly enabled.

Preflight evaluates documented support, runtime prerequisites, permission evidence, and environment safety independently. A missing prerequisite produces a visible skip/abort reason; it does not change a documented support classification.

## Resource ownership and recovery

Before issuing a create or mutation request, persist an ownership intent containing run ID, verified cluster identity, scenario ID, resource type, run-scoped name, and intended cleanup action. The name includes the run's random ownership marker. The marker is saved before the first create, so names stay the same through recovery but cannot be worked out from the run ID alone. After the response, persist the returned identifiers and observed lifecycle state. Cleanup is allowed only for registry entries whose cluster identity and ownership state match the active run. Unknown or unregistered resources are never deleted.

A name alone does not prove ownership: a delete also requires the run's ownership marker on the remote resource. On restart, reconcile remote state against the registry before resuming. Do not blindly repeat a non-idempotent create or delete when the prior request may have succeeded. Persist the scenario outcome and cleanup outcome separately.

### Resource states

| State | Meaning | What cleanup or reconcile does | Resolved? |
|---|---|---|---|
| `CREATE_INTENT` | The create may have been sent; the process then died | Becomes `STATE_UNKNOWN` | No |
| `CREATE_CONFIRMED` | The create succeeded | Our marker: delete. Absent: `MISSING`. Other or no marker: refuse, cleanup `FAILED` | No |
| `STATE_UNKNOWN` | No clear answer, or a name conflict that may be our own earlier create | Our marker: delete. Another marker: `NOT_OWNED`. No marker, or a versioned bucket: leave it, and `MISSING` if it later disappears. Never seen, and absent for the settle period: `NOT_CREATED` | No |
| `DELETE_INTENT`, `CLEANUP_FAILED` | A delete was sent or failed | Absent: `DELETE_CONFIRMED`, or `MISSING` if the bucket turned out to be versioned. Our marker: delete again. After an unanswered change to an object or its versions, it stays `DELETE_INTENT` until its bucket is gone, because the change could still bring it back | No |
| `MISSING` | Something else removed it | Looks again each time, and deletes it if it reappears with our marker | Only by the operator |
| `RETAINED_INTENTIONALLY` | Object Lock or another retention rule forbids deletion | Nothing. **Not implemented:** no code sets this state | At the end of retention |
| `DELETE_CONFIRMED`, `NOT_CREATED`, `NOT_OWNED` | Finished | Nothing | Yes |

- **Unfinished multipart uploads** are registered as `upload`. Completing one sets it to `DELETE_INTENT`, because success makes it disappear; after a refusal it is `CREATE_CONFIRMED` again. Its bucket is not deleted while an upload in it is unresolved, because the upload could then no longer be found. After an unanswered part, an upload stays `DELETE_INTENT` for the settle period. An abort is noted before it is sent. So an upload whose completion got no answer, and that is gone later without a file, is `DELETE_CONFIRMED` after an abort and `MISSING` without one.
- **Versions.** In a bucket that keeps versions, one `versions` record covers all versions and delete markers of one name. Cleanup lists them, deletes each by its ID, and lists again. It does so only if the bucket and every stored version carry our marker: one foreign version, or a bucket that lost its mark, stops the delete of all. A delete marker cannot carry our marker, so for it the marked bucket and our random name decide. The bucket's record notes the request to switch versioning on, before it is sent. From then on the bucket is deleted only after a list of all its versions is empty, whether or not the service would refuse.
- **Replicated files.** `replicated` records come in pairs, one for each cluster, for a name in a fixed bucket. Rules and order of the deletes: [ADR-0008](../decisions/ADR-0008-fixed-replication-buckets.md). While a copy may still arrive, the record of the copy is `STATE_UNKNOWN` and nothing is deleted. An `upload` in a fixed bucket is ended before its file is looked at. If the first delete was refused or never sent, both records keep their earlier state, so a file that vanishes later is `MISSING`.
- **Operator resolution.** For `MISSING`, or `STATE_UNKNOWN` without a marker, the operator finds out what happened. They then write the resource name, explanation, time and their name in the deletion record. After that the recovery files may be deleted. The framework never changes such a resource by itself.
- **Retention contract**, required before any scenario may retain a resource: the scenario declares it in its cleanup contract; the registry record gets a reason and a `retain_until_utc` read back from the cluster; the run is not a clean pass; and after that time `reconcile` checks the marker and deletes the resource like any other. Until this is built, such scenarios may not be added.

## Environment disposition and high-risk gates

An environment marked `DISPOSABLE` requires a recorded operator attestation that no customer data or workloads requiring preservation are present. The profile also records the attestor and UTC time. High-risk scenarios require a separate per-run confirmation naming the environment/profile and selected risk scope. Both checks fail closed if absent or stale. These controls do not authorize cluster destruction by the framework.

### High-risk confirmation

A confirmation records who confirmed, the UTC time, run ID, a digest of the output directory's path, profile content digest, cluster identities, AIStor version/build of each cluster, catalogue revision, and the exact scenario IDs and risk levels. It is a JSON file, mode 0600, in the exact form of the [schema](../../schemas/high-risk-confirmation-v1.schema.json) ([example](../../examples/high-risk-confirmation.json)). Its path is given when the run starts; the runner reads it once and keeps a copy in the run directory.

The [`confirm` command](../guides/operator-guide.md#confirm-a-high-risk-run) writes it from what the clusters report. One run holds one scenario, so each high-risk run needs its own file. The runner checks it twice: before the first request, without the releases, and again with them just before the test starts. This finds mistakes, not forgery by someone who can write as the runner.

| Rule | Requirement |
|---|---|
| Age | Valid for 60 minutes from the confirmation time (owner decision, 2026-12-26). Checked immediately before **each** high-risk scenario starts; a scenario already running may finish |
| Clock difference | A time more than five minutes ahead is refused |
| Single use | Bound to one run ID in one output directory. Its use is saved before the first high-risk request, and run IDs cannot be reused there. If someone deletes the run directory, the file could be used again within its 60 minutes |
| Invalidated by | Any change to a recorded value, cancellation, or interruption |
| After it expires or is invalidated | Remaining high-risk scenarios are `SKIPPED` with reason `confirmation_not_valid`. Continuing needs a new run and a new confirmation |
| Cleanup | Never needs a confirmation and is never blocked by an expired one. It still needs proven ownership |

For final teardown, the framework first exports and verifies required reports and sanitized evidence to storage outside all target clusters. The runner never destroys a cluster or sanitizes its disks. The operator performs cluster destruction; infrastructure owners handle disk sanitization separately.

## Dependency graph

Examples:
- Object version tests require a bucket and versioning enabled.
- Object Lock tests require versioning and an Object Lock-capable bucket/configuration.
- Replication tests require two clusters, versioned buckets, compatible AIStor versions, network reachability, and configured replication permissions.
- Site replication requires its own preflight: peer version compatibility, same identity provider/configuration, appropriate empty-site initial-state requirements, load balancer/reverse-proxy endpoints, and bidirectional connectivity.
- STS tests require the relevant identity provider and flow configuration.
- SSE-KMS tests require a configured, reachable KMS and valid key permissions.

## Scheduling

- Tests may run in parallel only when resources and configuration are isolated.
- Bucket configuration mutation, policy mutation, replication-rule changes, and identity lifecycle tests should use exclusive locks on affected resources.
- Per-cluster concurrency and request rate must be configurable.
- Replication tests must not share buckets unless the scenario explicitly tests interaction.

### One runner host per cluster

Only one host may run the framework against a given cluster, with one run at a time. There is no distributed lock. The owner confirmed this rule on 2026-12-26.

These are checks on the host itself. They cannot see a second host that has its own profile, so keeping to one host is a rule for operators, not something the cluster enforces.

1. **Host check.** The profile names the permitted host as `runner_id_sha256`: the SHA-256 of `avf-runner-v1:` followed by the contents of `/etc/machine-id`, without the newline. The runner refuses to start if the value is missing, the machine ID is missing, or they do not match. The value is part of the profile content that attestations cover.
2. **Cluster lock.** Before any request that changes a cluster, `run` and `reconcile` take a non-blocking `flock` on a file named after the SHA-256 of the profile's expected cluster identity. The run stops before any change if the cluster's verified identity differs. The directory is `/run/lock/aistor-validation`, fixed for the host, writable only by the runner account, and cannot be changed by the profile or command line. Never delete a lock file there while a run is active. A different output directory therefore cannot bypass it.
3. **Several clusters.** Take every lock before starting, in sorted order of cluster identity. If one is held, release the rest and refuse.
4. **Release.** The lock lasts until cleanup ends. The operating system releases it if the process dies, so there is no expiry to tune.
5. **Moving to another host.** Finish or reconcile every run on the old host, then change the profile, record new attestations, and move the credential file instead of copying it.
6. **Dedicated credential.** The framework uses its own user on each cluster, limited to `avf-` names ([policy and commands](../operations/runner-credential.md)). Its secret is stored only on the runner host.

**No address rule.** An earlier version required the cluster to refuse the credential from any other address, and a record proving it. The owner removed that on 2026-12-26: the first lab cluster is behind a load balancer, so every caller appears with the same address and the rule could not tell hosts apart. Address-based policies remain an AIStor feature to test later.

**Limits.** This prevents accidental overlap, not a deliberate bypass. Someone who copies the secret can use it from any host, within the limits of its policy. Cloned machines may share a machine ID, and a container may have its own machine ID and `/run/lock`. Run the framework directly on the host. Ownership markers still stop one run from deleting another run's resources. Using several hosts needs a new design decision first.

### Changing existing configuration

Creating a resource and configuring it within the same run is covered by ownership: the configuration is removed with the resource. Every other configuration change is **deferred and refused**. That covers any setting on something the run did not create, all replication configuration, and cluster-wide identity-provider, KMS and site settings.

A phase that needs one of these must first have an independently reviewed protocol covering:

- **Snapshot:** save the complete prior configuration, or its confirmed absence, before the change.
- **Compare:** read the configuration again immediately before restoring. Restore only if it still equals what this run wrote; otherwise stop for operator review.
- **Race:** state what happens if someone changes it between that read and the restore, given what the API can guarantee.
- **Restore:** verify the result with a separate read.
- **Recovery:** resume safely after a crash at any point, including an unanswered change or restore.
- **Irreversible settings:** list them and require disposal instead of restoration.

## Timeouts and retries

Use bounded timeouts at connection, request, scenario, and replication-convergence levels. Retry only operations declared retry-safe. Preserve every attempt in evidence. A retry that succeeds after an initial failure should be reported as a transient/retried outcome, not silently as a clean pass.

## Cancellation

Cancellation stops scheduling new tests, signals active tests to reach a safe boundary, and invokes scoped cleanup. Do not interrupt a non-idempotent operation in a way that leaves unknown state without recording it.

Each run ends with one `run_status`, separate from every scenario's outcome and from cleanup:

| `run_status` | Meaning |
|---|---|
| `COMPLETED` | Every selected scenario reached an outcome and cleanup ran to its end |
| `CANCELLED` | An operator stopped the run, and the framework stopped in an orderly way |
| `INTERRUPTED` | The process or host died, or cleanup itself was stopped. Set when the run is reconciled; stays `INTERRUPTED` afterwards |
| `ABORTED` | Preflight refused the run before any change |

A run without a `run_status` is unfinished: treat it as interrupted and reconcile it.

| Scenario when the run stopped | `observed_test_outcome` | Reason |
|---|---|---|
| Outcome already recorded | Kept | Kept |
| In progress, cancelled | `INCONCLUSIVE` | `run_cancelled`; recorded assertions are kept, including failed ones |
| Finished, a check failed, then a request failed | `FAIL` | `assertion_failed`; the later error is in the evidence |
| In progress, process died | `INCONCLUSIVE` | `runner_interrupted_before_scenario_completed` |
| Not started | `SKIPPED` | `run_cancelled` or `run_interrupted` |

- `cleanup_outcome` is reported beside `run_status` and never changes it. For example, `CANCELLED` with cleanup `UNKNOWN` means the operator stopped the run and a resource still needs reconciling.
- A cancel request received after every scenario has an outcome does not change `COMPLETED`. A second request stops cleanup, which makes the run `INTERRUPTED`.
- Only a `COMPLETED` run can be a clean pass or serve as release-gate evidence. A failure found in a cancelled or interrupted run still counts and must be investigated.
- `run` exits with 130 for `CANCELLED`, and when it is stopped before finishing. `reconcile` exits by the cleanup result.
- The first SIGINT, SIGTERM or SIGHUP (a closed terminal) is a cancel request, unless the parent process set that signal to be ignored, as `nohup` does. The request in progress finishes first, within its timeout.

If the process or host exits unexpectedly, the next invocation marks in-flight operations `STATE_UNKNOWN`, performs read-only reconciliation using the registry and verified cluster identity, then either resumes a safe idempotent step, cleans a confirmed owned resource, or stops for operator review. It must not report the scenario as cleanly completed while cleanup remains unresolved.

## Implementation status

| Contract | Today | Needed before |
|---|---|---|
| Ownership, recovery and per-run lock | Implemented against the fake | Done for Phase 1A |
| `run_status`, cancellation and report version 2 | Implemented against the fake. `aws_parity` follows [ADR-0005](../decisions/ADR-0005-aws-parity-model.md) | Review before Phase 1B |
| One runner host per cluster | Implemented in `runner.py`. A simulation uses a lock beside its simulated cluster; the fixed host directory is used only by a real target, first used by the probe runs | Done |
| Dedicated runner credential | Created on the first lab cluster; read-only checks passed on 2026-12-26. Not created on the second. Used by the probe runs | Done for the first cluster |
| Terminal redaction of resolved credentials | Implemented. The credential is read from its private file and registered before anything is printed. Tested with synthetic values and used by the probe runs | Done |
| Real S3 adapter | `s3_adapter.py`. Approved at `2aadf25`; later changes were [reviewed](../reviews/phase-1b-safety-self-review.md) up to `35851dd` | Owner's decision on the later changes |
| Gate in front of real clusters | Implemented and tested against a local https server: attested `DISPOSABLE` profile, named host, `--real-cluster`, deployment ID, limited credential, and only scenarios with `on_real_cluster` set, after the probe has passed there. Used by all real runs | Owner's decision on the later changes |
| Retained resources | Not implemented. No code sets `RETAINED_INTENTIONALLY` | First scenario that retains a resource |
| High-risk confirmation | Implemented in `confirmation.py`, tested against two local https servers and [reviewed](../reviews/phase-1b-safety-self-review.md). [Used once](../testing/bucket-replication-plan.md#result-of-the-first-copy-test) on the real clusters | Owner's approval of each high-risk run |
| Changing existing configuration | Deferred; no code does it | First phase that needs it |
