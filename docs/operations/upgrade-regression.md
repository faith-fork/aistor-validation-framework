# Upgrade and regression qualification process

## 1. Purpose

Validate an AIStor upgrade against a baseline run taken shortly before it. The framework does not perform the upgrade; it tests before and after an operator-managed upgrade.

## 2. Qualification sequence

1. Record pre-upgrade product version/build and environment fingerprint.
2. Record the catalogue revision and selected profile.
3. Run smoke and/or full regression on the current version.
4. Export the baseline run. It expires 7 days after it ends, so finish steps 5–10 within that time or run the baseline again before upgrading.
5. Operator performs the AIStor upgrade using the approved operational process.
6. Confirm cluster health and record new version/build.
7. Run the same profile and equivalent test selection.
8. Compare outcomes, coverage, observed behavior, and performance indicators.
9. Review all regressions, new capabilities, and non-comparable tests.
10. Sign off or open defects, and write the decision record. Both runs' evidence then expires under the [7-day limit](../design/results-and-reporting.md#32-access-retention-and-deletion).

### Compare the two runs

Steps 3 and 7 are one [`run-all`](../guides/operator-guide.md#run-every-test-with-one-summary-page) each. Step 8:

```sh
.venv/bin/python -m aistor_validation compare --before .local/runs/<old name> \
  --after .local/runs/<new name> --output-dir .local/runs
```

It contacts nothing. It first checks each summary against the evidence of its runs, which must lie beside it, and rejects the summary if a result differs, a test is not listed or evidence is missing. Times are taken from the evidence. Nothing is signed: someone who can rewrite the evidence itself can still forge a result. The result is `comparison.html`, with the same data in `comparison.json`:

| Verdict | When | Exit code |
|---|---|---|
| `BLOCKED` | A test passed before and fails now; or a test that failed before fails a check now that it passed then; or stored data came back wrong or not at all, or a tenant could do something that must be refused, whatever happened before | 1 |
| `NOT_COMPARABLE` | Different cluster, profile, tests or framework code; same, unknown or mixed release; wrong order; or the first run is more than 7 days old | 1 |
| `REVIEW` | A test has no clear result now, still fails in a way that is not a [known difference](#known-differences) in both runs, or was not clean; or one of the two runs is incomplete | 1 |
| `NO_REGRESSION` | Every test passes now and was clean, or fails only as a known difference in both runs | 0 |

`NO_REGRESSION` is not an approval: it covers only the tests that ran. The page does not compare speed, or answers that differ while every check still passes. The profile must stay the same file, so do not renew the attestation between the runs. Do not update the framework between them either: its version includes a digest of its code. After any update, take a new first run. The comparison falls under the same 7 days; the decision record may keep its outcome and digests.

### Known differences

Some tests fail on every run because AIStor differs from AWS. `aistor_validation/known_differences.py` lists those that the owner accepted, so that they do not keep every comparison at `REVIEW`:

| Test | Accepted result | Accepted |
|---|---|---|
| `S3-OBJ-007` | The name `folder//file.txt` is refused with `XMinioInvalidObjectName` | 2026-12-27 |
| `S3-MPU-006` | Searching unfinished uploads by the start of a name finds none; a bucket-wide listing is not in name order and ignores the page size | 2026-12-27 |

- An entry covers one check and one exact result. Any other result still needs review or blocks.
- The test still counts as failed: `run-all` still ends with exit code 1, and both pages show the difference with its explanation.
- It counts only if both runs made every check, cleaned up, and failed only in accepted ways. Otherwise the old release may have passed the check, and the result is `REVIEW`. Wrong or lost data and broken tenant isolation can never be listed.
- If the first run made every check and one that passed then fails now, it blocks, also with a listed result.
- MinIO does not document the order in which uploads are listed, so it may change without being a fault. If only the order changes, the result is `REVIEW` when the first run showed the accepted order, and `BLOCKED` when the first run was in name order and the second is not. Look at the two lists before you decide.
- Only the owner adds an entry, after the result was seen on a real cluster and explained. The list is part of the framework version, so take a new first run after changing it.

## 3. Delta classification

- Regression: previously passing supported behavior now fails.
- Newly verified capability: previously unknown/unsupported behavior now passes and has evidence.
- Newly documented support: source changed to document support; test result may still be pending.
- Newly documented unsupported: source changed to document unsupported behavior.
- Behavior change: both runs execute but semantics/response differ.
- Coverage change: catalogue/test suite changed.
- Not comparable: prerequisites, profile, topology, or test semantics differ.

## 4. Baseline integrity

A baseline is immutable while it exists. Never overwrite results from the prior release. Take a new baseline on the current release for every upgrade: evidence is kept for at most 7 days, so an old run cannot be reused. Once the old release is gone from a cluster, an expired baseline cannot be recreated there. Store exact AIStor build, catalogue revision, framework version, SDK version, environment fingerprint, and run configuration.

## 5. Release gates

The owner-agreed blockers are defined in the [qualification plan](../testing/qualification-plan.md#release-gate). Additional suggested gates:
- no unresolved critical security/tenant-isolation regression;
- no unexplained P0 functional regression;
- all failures triaged as product, environment, or framework;
- unsupported/conditional changes reviewed;
- cleanup completed or explicitly remediated;
- decision record written while both runs' evidence still exists.

Thresholds and release policy are configurable and must be agreed before implementation.
