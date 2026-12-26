# Developer guide

Read [AGENTS.md](../../AGENTS.md) first; its rules are not repeated here.

## Modules

| Module | Responsibility |
|---|---|
| `cli.py` | Commands, exit codes, safe error output |
| `config.py` | Profile validation and attestation digest |
| `engine.py` | Run lifecycle, scenario, cleanup, recovery |
| `registry.py` | Ownership records and their integrity |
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
3. The adapter sends the request with this run's ownership marker.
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

`s3_adapter.py` uses `boto3`. The engine accepts it only against `tests/s3_stub.py`, a test server on this machine; those runs are tagged `LOCAL_STAND_IN`. **Real targets (`AISTOR`) are refused in code**, and no command creates the adapter.

- A stand-in uses plain `http` on a loopback address. A local port could be a tunnel to a real cluster, so the server must also identify itself with a header before anything is written.
- The engine refuses the adapter if its credentials are not registered for redaction, or its limits differ from the profile's.

- It sends each request once. Retries and region redirects are blocked, because either could repeat a write without the framework knowing.
- It ignores `~/.aws`, `AWS_*` variables and proxy settings, and refuses to start when a variable is set that would load code or write TLS keys. Endpoint, credential and certificate bundle are passed in.
- It changes only buckets and objects whose names start with `avf-`.
- A bucket counts as gone only when `HeadBucket` answers 404; no other request can show that. Each operation accepts one exact success status.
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

- **Ownership marker on buckets.** The fake stores a marker atomically with the bucket. Phase 1B must establish how AIStor can do this. Without it, an unanswered bucket create must stop for operator review.
- **Existence checks.** The S3 adapter tells "not found" from "access denied" against the stand-in. AIStor's own answers are unconfirmed, including whether it always sends a request ID.
- **Versioned buckets.** A 404 for a deleted object counts as gone, although older versions may remain. Handle this before adding a versioning scenario.
- **Timeouts.** The fake only simulates them. In the S3 adapter the limit applies to connecting, to each silent gap and to a downloaded body, but a server that sends headers, or an error or XML body, very slowly can exceed it. The size of an error or XML body is not limited either.
- **The settle period is an assumption.** Five minutes is not based on AIStor evidence.
- **The engine contains its only scenario.** Extract a scenario interface when adding the second.
- **The registry digest is not tamper-proof.** It detects damage and casual edits. Someone who can rewrite the file can recompute it, so protect the run directory.
- **Redaction recognizes shapes and known values.** A random secret passed as an ordinary label or path cannot be detected, and is printed as given.
- **Before a real run, code must still be written for:** the endpoint in the profile, resolving credentials, checking the cluster's identity, and refusing writes without a valid [restriction record](../design/execution-and-dependencies.md#one-runner-host-per-cluster).
- **No real credential is resolved yet.** `_resolve_known_secrets` in `cli.py` returns nothing for simulated references. A real adapter must resolve its credentials there, so terminal output and run files are protected before first use.
- **Known secrets are matched in common forms only:** URL, JSON, XML, HTML, base64, hex and Python bytes. A secret that is split, truncated or encoded another way is not detected. Recognized shapes also have gaps, such as nested JSON lists, percent-encoded or `&quot;` JSON, and quoted command-line values with spaces. A credential that a scenario creates (IAM or STS) must be added to the known secrets before its value is used.
- **A killed export** can leave a private `.<run-id>.<pid>.partial` directory at the destination. Delete it by hand.
- **The host-wide lock is untested in real use.** Simulations lock beside their simulated cluster.
- **`flock` on network filesystems** is untested. Keep run directories on local disk.
- **Power loss is untested.** Files are fsynced, but only process death is exercised.
