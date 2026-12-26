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
