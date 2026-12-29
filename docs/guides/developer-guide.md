# Developer guide

Read [AGENTS.md](../../AGENTS.md) first; its rules are not repeated here.

## Modules

| Module | Responsibility |
|---|---|
| `cli.py` | Commands, exit codes, safe error output |
| `config.py` | Profile validation and attestation digest |
| `engine.py` | Run lifecycle, cleanup, recovery, gate for real clusters |
| `confirmation.py` | The 60-minute confirmation of a high-risk run: read, check, write |
| `replication.py` | Steps of the replication tests, and cleanup of files on two clusters |
| `outage.py` | How a test asks `tools/replication_outage.py` to interrupt the replication |
| `identity.py`, `change_steps.py` | How a test asks `tools/identity_changes.py` for changes to users, and the steps of those tests |
| `compare.py` | `compare`: two summaries, before and after an upgrade |
| `suite.py` | `run-all`: every allowed test in a row, and the summary page |
| `scenarios.py` | Each test: what it is about, its checks and steps |
| `registry.py` | Ownership records and their integrity |
| `credentials.py` | Reads the test credential from its private file |
| `fake_s3.py` | Simulated cluster, fault injection, on-disk variant |
| `errors.py` | Adapter error categories |
| `evidence.py` | Redaction and evidence storage |
| `reporting.py` | JSON and HTML reports |
| `runner.py` | Permitted host and the lock for each cluster |
| `package.py` | Evidence manifest, export and verification |
| `atomicio.py` | The only way run files are written |

## How a mutation works

1. The registry saves `CREATE_INTENT`.
2. Evidence records `STARTED`.
3. The adapter sends the request. An object carries this run's ownership marker; a bucket is tagged with it right after a confirmed create.
4. The registry saves what is known:

| Result | State | Cleanup |
|---|---|---|
| Success | `CREATE_CONFIRMED` | Delete if the marker matches |
| Already exists | `STATE_UNKNOWN` | It may be our own create whose answer was lost: delete only if the marker matches; another marker means `NOT_OWNED` |
| Never sent | `NOT_CREATED` | Nothing to do |
| Refused by the service | `NOT_CREATED` only if a look right after shows it is absent, else `STATE_UNKNOWN` | As for that state |
| Anything else | `STATE_UNKNOWN` | Inspect; delete only if the marker matches |

Inspecting a bucket takes two requests. Evidence stores the ID and status of the last one.

Every delete goes through `_delete_owned`, which needs a registry record and our marker, read just before. S3 has no way to make that check and the delete one step, so something that replaces the resource in between is not noticed.

A delete is `DELETE_CONFIRMED` only after a separate read shows the resource is gone.

## Adapter errors

Raise a subclass from `errors.py`. `category` sets the outcome: `product` gives `FAIL`; `authorization`, `connectivity` and `conflict` give `INCONCLUSIVE`; anything else gives `ERROR`. Leave `may_have_applied` as `True` unless the request certainly had no effect.

## The S3 adapter

`s3_adapter.py` uses `boto3`. Runs against `tests/s3_stub.py`, a test server on this machine, are tagged `LOCAL_STAND_IN`. **A profile with an `https` endpoint reaches a real cluster (`AISTOR`).** The engine refuses that unless every condition in the [gate](../design/execution-and-dependencies.md#implementation-status) is met, and it allows only scenarios with `on_real_cluster` set in `scenarios.py`.

- A stand-in uses plain `http` on a loopback address. A local port could be a tunnel to a real cluster, so the server must also identify itself with a header before anything is written.
- The engine refuses the adapter if its credentials are not registered for redaction, or its limits differ from the profile's.

- It sends each request once. Retries and region redirects are blocked, because either could repeat a write without the framework knowing.
- It ignores `~/.aws`, `AWS_*` variables and proxy settings, and refuses to start when a variable is set that would load code or write TLS keys. Endpoint, credential and certificate bundle are passed in.
- It changes only buckets and objects whose names start with `avf-`.
- A bucket counts as gone only when `HeadBucket` answers 404; no other request can show that. Each operation accepts only its own success status; tagging accepts 200 and 204.
- An answer without an S3 request ID proves nothing, so a load balancer's 404 is not taken as "gone".
- Error text from the service is dropped. Only a plain error code is kept.

`boto3` is pinned exactly because two of these guards depend on its internals. After changing the version, run `tests.test_s3_adapter` and `tests.test_s3_engine`.

## Tests

```sh
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m unittest tests.test_fake_execution.OwnershipTests   # one group
.venv/bin/python -m unittest tests.test_run_safety                      # cancellation, locks, evidence, secrets
.venv/bin/python -m unittest tests.test_s3_adapter tests.test_s3_engine  # boto3 adapter, alone and with the engine
```

When you change a report field, update the schema in `schemas/`; `tests/test_schemas.py` compares the two. `FakeFaults` injects failures by operation name. `ProcessKillTests` kills a real process with `SIGKILL` before and after every file write, then recovers it. When you add a safety check, remove it temporarily and confirm that a test fails.

## Known limits before a real run

- **Buckets are marked in a second request.** AIStor did not store a tag sent with the create. If a create is unanswered, or the run stops before the tag is set, the bucket is listed and left for the operator.
- **Existence checks.** The S3 adapter tells "not found" from "access denied" against the stand-in. AIStor's own answers are unconfirmed, including whether it always sends a request ID.
- **Versioned buckets.** Scenarios that store objects stop with `bucket_is_versioned` when an answer carries a version ID or delete marker, and leave the object for an administrator. Only tests written for versions use such buckets, with the resource type `versions` and `_Versions` in `scenarios.py`; see [recovery](../design/execution-and-dependencies.md). `put_object` and the other normal methods still refuse them. A list of more than 1,000 versions is refused as incomplete, so keep the number small.
- **Timeouts.** The fake only simulates them. In the S3 adapter the limit applies to connecting, to each silent gap and to a downloaded body, but a server that sends headers, or an error or XML body, very slowly can exceed it. The size of an error or XML body is not limited either.
- **Two clusters.** Only a profile with `replication` has a second adapter. Everything inside `with run.on_peer():` goes to that cluster and is recorded as its own. A lambda must run inside the block, not only be written there.
- **Unfinished uploads are found by listing.** Cleanup trusts one complete listing for the exact key. Whether all AIStor nodes agree at once is unconfirmed, and so is whether AIStor deletes a bucket that still has unfinished uploads; the framework does not rely on either answer to the second.
- **The settle period is an assumption.** Five minutes is not based on AIStor evidence. A create that takes effect later leaves an empty bucket recorded as `NOT_CREATED`.
- **One scenario per run.** `run-all` starts one run per scenario and sums them up. The in-process fake supports only the first scenarios; the others need the S3 stand-in in `tests/`.
- **The probe requirement is not tamper-proof** either: someone who can write to the output directory can fake a passing probe run.
- **The AIStor release is read once,** at the start of a run. A change during the run is not noticed.
- **Policies are read for the report only.** If the answer is not understood, the report says so, and the outcome does not change. The report omits options of a request, such as a byte range, and the read-only identity and credential checks at the start of a run.
- **Bucket quotas.** A refusal because of a quota is reported as `FAIL / product_error`. AIStor's error code for it is not confirmed.
- **The registry digest is not tamper-proof.** It detects damage and casual edits. Someone who can rewrite the file can recompute it, so protect the run directory.
- **Redaction recognizes shapes and known values.** A random secret passed as an ordinary label or path cannot be detected, and is printed as given.
- **The credential limit check is partial.** It refuses a credential that can look at any bucket. One that covers some other names, or can delete but not list, passes. The policy is the real control; the adapter also refuses to change anything outside `avf-` names.
- **The cluster's identity is read once,** at the start of a run or reconcile. Deletes also need the marker.
- **Reading the deployment ID is confirmed on one release only.** The framework asks `/minio/admin/v4/info`, the request `mc` was seen to send, and expects JSON with a top-level `deploymentID`. Any other answer stops the run. Confirmed on 2026-12-26 with `2026-09-19T17:05:25Z`.
- **A repeated create that gets no answer** could in theory take effect after cleanup and leave an empty `avf-` bucket. Only the probe repeats a create.
- **Known secrets are matched in common forms only:** URL, JSON, XML, HTML, base64, hex and Python bytes. A secret that is split, truncated or encoded another way is not detected. Recognized shapes also have gaps, such as nested JSON lists, percent-encoded or `&quot;` JSON, and quoted command-line values with spaces. A credential that a scenario creates (IAM or STS) must be added to the known secrets before its value is used.
- **A killed export** can leave a private `.<run-id>.<pid>.partial` directory at the destination. Delete it by hand.
- **The host-wide lock** has been used by real runs, but two real runs at once have only been tried with another directory.
- **`flock` on network filesystems** is untested. Keep run directories on local disk.
- **Power loss is untested.** Files are fsynced, but only process death is exercised.
