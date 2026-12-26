# ADR-0007: Mark a bucket after its create is confirmed

- **Status:** Proposed. The owner chose this approach on 2026-12-26; a separate Claude agent reviewed it at `d9e6453`, its requested changes are made, and the owner's decision is pending
- **Date:** 2026-12-26

## Context

The framework deletes only what it can prove it created ([ADR-0003](ADR-0003-safe-resource-ownership.md)). The first plan was to send an ownership tag with `CreateBucket`, so that a bucket would be marked from the start. On `cl1miniossl` (AIStor `2026-09-19T17:05:25Z`) that tag was accepted but not stored ([result](../testing/phase-1b-entry-plan.md#result-of-the-first-run)).

## Decision

1. Create the bucket under a random, run-specific name.
2. Only after a success answer, set the ownership tag in a second request.
3. Delete only a bucket that is registered and carries this run's tag, read just before.
4. If the create was not confirmed, or the tag was not set, list the bucket and leave it for the operator.

This relies on a repeated create being refused, so that a success answer means "this run created it". `S3-BKT-PROBE-002` checks that and the stored tag. Run it on each cluster and each new AIStor release before any other scenario there. If it does not pass, stop. The engine enforces this: other real scenarios need `--probe-run`, naming a passing, undamaged probe run on the same cluster and release. The report records that run's ID and manifest digest.

## Consequences

- The check of the earlier probe run detects mistakes and damage, not forgery. Anyone who can write to the output directory can fake a passing probe, so [protect that directory](../design/results-and-reporting.md#31-evidence-package). It has no age limit.
- A lost create reply, or a stop before the tag is set, can leave one empty bucket. It is listed, except in two unlikely cases: a create that takes effect after the five-minute settle period, which is an assumption, and the probe's own repeated create taking effect after cleanup.
- Setting the tag replaces all tags, and the probe sets it before it has shown that a repeated create is refused. Until then, safety rests on the bucket name, which contains 64 random bits.
- The rule does not hold where a repeated create succeeds, as AWS documents for `us-east-1`.

## Evidence

One passing run of `S3-BKT-PROBE-002` on `cl1miniossl` on 2026-12-26 ([result](../testing/phase-1b-entry-plan.md#result-of-the-second-run)). `cl2miniossl` has not been tested.
