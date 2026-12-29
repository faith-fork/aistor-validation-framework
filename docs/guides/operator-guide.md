# Operator guide

By default this runs **against a simulated cluster** and cannot contact AIStor. Some small scenarios can run [against a real lab cluster](#run-the-probe-on-a-real-cluster). Requires Linux, Python 3.11 or later and `boto3`. Set up once:

```sh
python3.11 -m venv .venv && .venv/bin/python -m pip install boto3==1.45.8   # once
```

## Run

```sh
.venv/bin/python -m aistor_validation run \
  --profile examples/fake-environment.json \
  --output-dir .local/runs
```

The run ID is printed to stderr when generated. Use `--run-id` to choose one; IDs cannot be reused. Never put a secret in a run ID, `--output-dir` or any other argument. Report paths are printed as given; only recognized credential shapes are refused or redacted. If a path contains `[REDACTED]`, the real directory still has its original name. `--simulated-identity NAME` makes a **newly created** fake cluster report another identity, to see the identity check refuse. Use a fresh `--output-dir` for that: an existing fake cluster keeps its identity.

## Exit codes

| Code | Meaning |
|---:|---|
| 0 | Clean: `run` passed and cleaned up, or another command finished |
| 1 | Completed, but not clean: read the report. For `export` and `verify`: the package was rejected |
| 2 | Refused: invalid input, reused run ID, or a mismatch |
| 3 | Framework error |
| 130 | Cancelled or interrupted: check `run_status` in the output. If there is none, reconcile the run |

## Files

`<output-dir>/fake-cluster.<alias>.json` is the simulated cluster. Each run directory contains:

| File | Content |
|---|---|
| `run.json`, `report.html` | The result; both come from the same data. Open `report.html` in a browser to see each check and each request in order |
| `evidence.json` | Each request and assertion, sanitized |
| `registry.json` | Every resource the run may own, and its state |
| `run-state.json` | Progress, used for recovery |
| `manifest.json` | Size and SHA-256 of every other file, written last |

Do not edit these files. A changed registry fails its integrity check, and cleanup is refused.

## Read a result

Check **both** outcomes. Only `PASS` with `SUCCEEDED` or `NOT_REQUIRED` is a clean pass.

| Test outcome | Meaning |
|---|---|
| `PASS` | Every required assertion was true |
| `FAIL` | The service answered incorrectly. With the reason `ownership_rule_not_supported` it only means that the framework's ownership rule does not work there. `product_error` means that a request was refused |
| `INCONCLUSIVE` | Identity, permission, connectivity, name conflict, full storage or a versioned bucket, and no check had failed before that; says nothing about the product |
| `SKIPPED` | A prerequisite was missing |
| `ERROR` | The framework or adapter misbehaved |

| Cleanup outcome | Meaning | Action |
|---|---|---|
| `SUCCEEDED` | Every created resource was verified absent | None |
| `NOT_REQUIRED` | The run created nothing | None |
| `FAILED` | A resource could not be removed | Fix the cause, then reconcile |
| `UNKNOWN` | The framework cannot prove the final state | See below |
| `RETAINED_INTENTIONALLY` | Kept by policy | Follow the retention plan |

## Confirm a high-risk run

Tests on two clusters, and tests that change users, are high-risk. On real clusters each such run needs a confirmation, which is valid for 60 minutes and for that one run. **Only the person who accepts the risk decides this.** An agent may run the command only after that person has agreed to exactly this run.

```sh
.venv/bin/python tools/no_internet.py --profile <profile> -- confirm --profile <profile> --output-dir <runs> \
  --real-cluster <alias> --real-peer <alias> --scenario REPL-BKT-001 --run-id <new-id> \
  --confirmed-by <label> --confirmation <new-file>
```

It only reads from the clusters. It does not check the two probe runs; `run` does. Check what it prints, then start `run` with the same scenario, run ID and output directory and with `--confirmation <new-file>`. If a cluster was upgraded or the 60 minutes are over, the test is `SKIPPED` with `confirmation_not_valid`; confirm a new run ID. `reconcile` needs no confirmation.

The critical tests with an [outage](../testing/bucket-replication-plan.md#run-one) also need `tools/replication_outage.py` and `--outage-control`. The tests of [withdrawn permissions](../testing/tenant-credentials-plan.md#run-one) need `tools/identity_changes.py` and `--identity-control`; they have one cluster, so leave out `--real-peer`.

## Stop a run

Press Ctrl-C **once**. The run finishes its current request, cleans up and reports `CANCELLED`. A second Ctrl-C stops immediately and leaves cleanup to `reconcile`.

`run_status` says how the run ended: `COMPLETED`, `CANCELLED`, `INTERRUPTED` or `ABORTED`. Only `COMPLETED` can be a clean pass.

## Export the evidence

Evidence is kept for [at most 7 days](../design/results-and-reporting.md#32-access-retention-and-deletion). The destination must be outside every tested cluster, the output directory and any other run or package.

```sh
.venv/bin/python -m aistor_validation export --profile examples/fake-environment.json \
  --output-dir .local/runs --run-id <run-id> --destination <directory> --exported-by <your-label>
.venv/bin/python -m aistor_validation verify --package <directory>/<run-id> --manifest-sha256 <digest from the receipt>
```

Save the printed receipt somewhere the runner account cannot change. Without it, `verify` cannot show that the package is unchanged.

## Choose the runner host

Only one host may test a cluster. On that host, run `.venv/bin/python -m aistor_validation runner-id` and put the value in the profile as `environment.runner_id_sha256`. A simulation may leave it out; a real target may not. If another run is using the cluster, the command is refused.

Real runs lock in `/run/lock/aistor-validation`, which is normally cleared at boot. If the runner account is not root, have an administrator create `/etc/tmpfiles.d/aistor-validation.conf`, so that it is created at each boot:

```text
d /run/lock/aistor-validation 0700 <runner-account> <runner-group> -
```

## Recover an interrupted run

```sh
.venv/bin/python -m aistor_validation reconcile \
  --profile examples/fake-environment.json \
  --output-dir .local/runs \
  --run-id <run-id>
```

Use the **same, unmodified** profile. Reconciling never repeats the scenario; it only finishes cleanup. A settled run is only checked: exit code 1 with `evidence_package_rejected` means its files were changed after it finished. If evidence is missing or damaged, cleanup still runs, but the report says `evidence_status: INCOMPLETE` and is never a clean pass. An altered `run-state.json` is refused.

If cleanup is `UNKNOWN`, or `FAILED` again after a reconcile:

- **A resource is `STATE_UNKNOWN`:** a create got no answer and the resource is absent. Reconcile again after five minutes. `--settle-seconds` changes that wait; lower it only when a late create is impossible.
- **A resource is `MISSING`:** something else removed it. Find out what, and [record it](../design/execution-and-dependencies.md#resource-states).
- **A resource is `STATE_UNKNOWN` but exists:** it has no ownership marker, so the framework leaves it. This happens when a create got no answer.
- **A bucket is `CREATE_CONFIRMED` and cleanup says `OwnershipViolation`:** the run stopped, or failed, before the tag was set.

  In both cases check that the bucket is empty and that its name and creation time match the run. Then delete it with a plain bucket delete, which fails if it is not empty.
- **An object is left, and cleanup says `OwnershipViolation` or `BucketVersioned`:** reconciling again does not help. In `run.json` find the object's exact bucket and key. Check that its size and time match the run and that the bucket holds nothing else. Delete that one object by its exact name, then the bucket with a plain delete. If the bucket keeps versions, an administrator must delete every version and delete marker of that key. **Never use a forced or recursive delete.**
- **An `upload` is left:** it is an unfinished upload, which `mc ls` shows only with `--incomplete`. Reconcile first. If cleanup says `UNKNOWN`, wait five minutes and reconcile again: the bucket is kept on purpose until the upload is accounted for. If that does not help, find its ID with `aws s3api list-multipart-uploads --bucket <bucket> --prefix <key>` and abort that one with `aws s3api abort-multipart-upload --bucket <bucket> --key <key> --upload-id <id>`. The framework does not record the ID.
- **`versions` are left:** a file in a bucket that keeps versions. Reconcile first. With `OwnershipViolation`, one version does not carry this run's marker; with `BucketNotEmpty`, the bucket holds another file, version or delete marker. Look with `aws s3api list-object-versions --bucket <bucket>` and find out where it came from before deleting anything. It can be this run's own first write, if that arrived after a reconcile had recorded it as `NOT_CREATED`; reconciling again does not help then.
- **`replicated` files are left:** they are in a fixed bucket on two clusters. Reconcile with both aliases (`--real-cluster`, `--real-peer`). If it stays `UNKNOWN`, a copy has not arrived: repair the replication and reconcile again. Only if a copy is really lost, delete exactly the listed names, version by version, on the source and then on the destination. Keep the buckets and the rule.
- **Replication cleanup stays `UNKNOWN` or `FAILED` after an upload in parts:** the second cluster may still hold an unfinished upload of the copy. If replication works again and it is still there later, look on the second cluster with `aws s3api list-multipart-uploads --bucket <bucket> --prefix <key>`. Abort only the one with exactly the registered key, then reconcile. The framework never aborts it, because the first cluster sends it. Whether AIStor removes it by itself is not confirmed.
- **`ResourceRegistryUntrusted`:** the registry is missing or altered. Nothing was deleted. Identify leftovers manually by the `avf-` prefix **and** the run's `ownership_marker` in `run-state.json`.

After removing something by hand, reconcile once more. The resource usually becomes `MISSING`, and cleanup stays `UNKNOWN`, because the framework did not remove it. If the framework had already sent its own delete and that failed, absence counts as `DELETE_CONFIRMED`; but not for `replicated` files and uploads if the delete was clearly refused or never sent. Record the removal by hand in both cases.

## Attest a disposable environment

1. Finish the profile, including `profile_revision` and `"environment_disposition": "DISPOSABLE"`.
2. Run `.venv/bin/python -m aistor_validation profile-digest --profile <file>`.
3. Add a `disposable_attestation` to **each** cluster, naming that cluster's identity, with the digest as `profile_content_sha256`. Fields are listed in the [configuration contract](../operations/configuration-and-environments.md).

Any later profile change invalidates both attestations. An attestation never enables high-risk tests by itself.

## Run the probe on a real cluster

Only scenarios with `on_real_cluster` set in `scenarios.py` are allowed: the two below and the [everyday S3, multipart and edge-case tests](../testing/core-s3-plan.md). `S3-BKT-PROBE-002` creates one empty `avf-` bucket, tags it, checks the tag, and deletes it. `S3-OBJ-CRUD-001` also stores, reads and deletes one small object. The owner must authorize each run ([entry plan](../testing/phase-1b-entry-plan.md)).

1. Create the [limited credential](../operations/runner-credential.md).
2. Write a profile **outside the repository**, as described in [profiles for a real cluster](../operations/configuration-and-environments.md#profile-for-a-real-cluster).
3. Check the target. This only reads:

   ```sh
   .venv/bin/python -m aistor_validation check-target --profile <profile> --real-cluster <alias>
   ```

   Continue only if it exits with 0 and `identity_matches` is `true`.
   `false` or an error means: stop. Exit code 0 does not prove how narrow the credential is; the policy decides that.
4. Run the probe:

   ```sh
   .venv/bin/python -m aistor_validation run --scenario S3-BKT-PROBE-002 \
     --profile <profile> --real-cluster <alias> --output-dir .local/runs --run-id <run-id>
   ```

5. For the object test, use `--scenario S3-OBJ-CRUD-001 --probe-run <run-id of the probe>` and a new run ID. The probe must have passed on the same cluster and AIStor release, and its run directory must be in the same `--output-dir`, unchanged. Otherwise the run stops before writing, with `ownership_probe_not_passed_here`.

### Block all other network traffic

Put `tools/no_internet.py --profile <profile> --` in front of a command to let it reach only the clusters in the profile:

```sh
.venv/bin/python tools/no_internet.py --profile <profile> -- run-all --profile <profile> \
  --real-cluster <alias> --output-dir .local/runs --summary-id <name>
```

The kernel drops everything else that the command sends, including DNS. It needs root and systemd, and the cluster's name in `/etc/hosts`. It starts nothing if the cluster has a public address or if its own check finds that the block does not work. It covers the traffic of this one command, not other programs on the host. With `--outage-tool` it starts `tools/replication_outage.py` instead of the framework, and with `--identity-tool` `tools/identity_changes.py`. A local service that the command asks through a socket file, such as a name cache, could still send a request of its own.

### Run every test, with one summary page

```sh
.venv/bin/python -m aistor_validation run-all --profile <profile> --real-cluster <alias> \
  --output-dir .local/runs --summary-id <name>
```

This runs a new ownership probe first and then every allowed test, one after the other. Each test is a separate run named `<name>-<test ID>`, with its own directory, report and recovery. The summary is `<output-dir>/<name>/summary.html`, and the same data is in `summary.json`. It is updated after every test and links to the reports. To move it, keep its directory beside the run directories.

- **It goes on** after a failed test, if that test cleaned up after itself.
- **It stops** if something is left behind, a run is cancelled or aborted, or the probe does not pass. The tests that did not run are listed with the reason. Reconcile the named run, then start again with a new name. `reconcile` does not change the summary.
- **Ctrl+C** or a stop signal ends the whole sequence, also during cleanup or between two tests: the current test cleans up, and nothing new starts. The exit code is 130. A second signal stops at once; then reconcile the run named in the summary.
- **It skips** the other multipart tests if cancelling an upload (`S3-MPU-002`) did not pass, because their cleanup depends on it.
- Exit code 0 means that every test ran, passed and cleaned up. The other codes are the same as for a single run.
- The owner must authorize it like any other run. Every test in the list then runs.
- Export each run. The summary is not part of any package, and only repeats what the runs recorded. It falls under the same 7 days.

`--real-cluster` must repeat the alias in the profile, so a real run cannot start by accident. `reconcile` needs it too. If the tag is not stored, or the run stops between create and tag, one empty bucket is left, because the framework never deletes without proof. The report names it.
