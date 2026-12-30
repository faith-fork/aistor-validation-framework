# Project instructions

These rules apply to every coding agent and contributor. Keep them short; details belong in `docs/`.

## What this is

A framework that tests MinIO AIStor's S3 API and platform features on two lab clusters, compares the behavior with AWS documentation, and is rerun for each AIStor release before production is upgraded. Direction: `docs/testing/qualification-plan.md`. Current state: `docs/handoff/engineering-handoff.md`.

**Only the [ownership probe, one small object test](docs/testing/phase-1b-entry-plan.md#evidence), [five everyday S3 tests](docs/testing/core-s3-plan.md#result-of-batch-a), [four multipart tests](docs/testing/core-s3-plan.md#result-of-batch-b), [five of seven edge-case tests](docs/testing/core-s3-plan.md#result-of-the-third-combined-run), [five tenant isolation tests](docs/testing/tenant-isolation-plan.md#result) and [three versioning tests](docs/testing/core-s3-plan.md#result-of-the-sixth-combined-run) have passed on a real cluster: on `cl1miniossl` and [`cl2miniossl`](docs/testing/core-s3-plan.md#result-on-the-second-cluster), with one AIStor release. [Four replication tests](docs/testing/bucket-replication-plan.md#result-of-step-1) and [two](docs/testing/bucket-replication-plan.md#result-of-the-outage-tests) and [one more](docs/testing/bucket-replication-plan.md#result-of-the-longer-test) with an outage have passed between the two. [Three tests of access keys and temporary credentials](docs/testing/tenant-credentials-plan.md#result-of-part-a), [one of withdrawn policies](docs/testing/tenant-credentials-plan.md#result-of-iam-ten-012), [one of groups](docs/testing/tenant-credentials-plan.md#result-of-iam-ten-006) and [one of withdrawn credentials](docs/testing/tenant-credentials-plan.md#result-of-iam-ten-007), without revoking temporary logins, have passed on `cl1miniossl` only.** Every other result is simulated and is not evidence about AIStor. Only scenarios with `on_real_cluster` set may run on a real cluster, after `S3-BKT-PROBE-002` has passed there, and only when the owner asks for it.

## Commands

```sh
python3.11 -m venv .venv && .venv/bin/python -m pip install boto3==1.45.8   # once
.venv/bin/python -m unittest discover -s tests
.venv/bin/python -m aistor_validation run --profile examples/fake-environment.json --output-dir .local/runs
```

Linux, Python 3.11+. `boto3` is the only dependency, pinned in `pyproject.toml` and used only by `s3_adapter.py`. Ask before adding or upgrading one.

## Never, without the owner's explicit request in the current task

- Contact `cl1miniossl` or `cl2miniossl`, including read-only `mc` commands and `tools/readonly_*` probes.
- Read `.local/`, credential files, `mc` configuration or environment variables that may hold secrets.
- Push, merge, or open a pull request. The owner wants no data to leave this machine for the internet.
- Run anything on a real cluster without [`tools/no_internet.py`](docs/guides/operator-guide.md#block-all-other-network-traffic).
- Record a phase as approved. Authors cannot approve their own work.

## Safety rules for code

1. Save ownership intent before every create.
2. Delete only registered resources that carry this run's ownership marker. If unsure, do not delete. The one exception, accepted by the owner, is the [never-stored name](docs/testing/core-s3-plan.md#new-safety-work) in `S3-OBJ-005`.
3. Never report success that was not verified. Unknown is a valid result.
4. Keep documented support, test outcome, AWS parity and cleanup outcome separate.
5. Sanitize everything before writing it. Never persist or print raw exception text.
6. Write run files only through `atomicio.py`, and read them only under the run lock.
7. Safety checks fail closed, and each has a test that fails when the check is removed.

## Claims

- Cite the AIStor release and source for every support claim. AWS documentation says nothing about AIStor.
- Do not mark something unsupported because one request failed.
- Only the owner adds a [known difference](docs/operations/upgrade-regression.md#known-differences).
- Update the affected docs in the same change, and `docs/README.md` when adding a file.

## Skills

Procedures are in `.claude/skills/<name>/SKILL.md`. Tools without skill support can read them as checklists.

- `add-scenario`: add or change a test scenario
- `safety-review`: check a change against the rules above
- `recover-run`: diagnose and reconcile an unclean run
- `phase-gate`: check a phase's exit criteria
