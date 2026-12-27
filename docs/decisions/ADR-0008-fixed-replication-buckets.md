# ADR-0008: Use fixed buckets for replication without owning them

- **Status:** Accepted by the owner on 2026-12-27, as of `8820c9c`, after a separate Claude agent reviewed it and the requested changes were made ([twelfth review](../reviews/phase-1b-safety-self-review.md)). Point 8 was added later and accepted by the owner on 2026-12-27, as of `7d42b0e`, before an independent review
- **Date:** 2026-12-27

## Context

A replication rule stores the address and password of the other cluster, so the owner sets up the buckets and the rule by hand, once ([plan](../testing/bucket-replication-plan.md#why-the-rules-are-set-up-by-hand)). A run then writes into buckets that it did not create and that carry no marker of the run. [ADR-0007](ADR-0007-bucket-ownership-marker.md) does not cover that. Deletes also travel to the other cluster.

## Decision

1. A fixed bucket is named `avf-repl-` plus up to 20 lowercase letters or digits, and carries the tag `avf-fixed-bucket=replication` on both clusters. A run never creates, deletes, tags or reconfigures it. The policy of `avf-runner` denies that too, and a run ID may not lead to such a name.
2. Before the first write, both buckets must be tagged, keep versions and be empty, and the rule must be the one in the profile. Otherwise nothing is written.
3. Each file has one record per cluster, saved before the first write: one for the file and one for the expected copy.
4. A stored version is ours if it is registered and every stored version of that name carries this run's marker. One foreign version stops the delete of all of them, on both clusters.
5. A delete marker cannot carry our marker. If only delete markers are left under a name, the registered name decides. It contains 64 random bits of this run.
6. Nothing is deleted before the destination lists every version and delete marker of the source, and the source reports each version as `COMPLETED`. Otherwise everything stays: a test ends there, and the cleanup result is `UNKNOWN`.
7. Deletes start on the source. What the destination still has after five minutes is deleted there, after the same ownership check, and only if the source has nothing left. Then both are listed again.
8. An unfinished upload in a fixed bucket is ours if its exact name is registered. The service shows nothing else of it, and the name contains 64 random bits of this run. The bucket must carry its tag. Cleanup ends the upload before it looks at the file, and deletes nothing while the second cluster still receives a copy of it in parts.

## Consequences

- One run with unresolved files stops all later ones, because the buckets must be empty. That is intended.
- If a copy is really lost, cleanup never finishes by itself. The run's files name the bucket and key, not the version IDs. The operator lists the versions of exactly those names on both clusters and deletes them, first on the source.
- After an unanswered write only the settle period of five minutes helps, because the bucket never disappears.
- Someone who writes under our random name, or changes a bucket between a check and the delete, is not detected. Only these tests may use the buckets.
- Unfinished uploads of others in a fixed bucket are not noticed, because AIStor does not list them reliably without their full names ([known difference](../operations/upgrade-regression.md#known-differences)). They are left alone.
- It relies on both clusters using the same version ID for a file and its copy. AWS documents that; the AIStor pages read do not say it. If it is not so, the test fails and cleanup stays `UNKNOWN`.

## Evidence

None from a real cluster. Tested only with two local stand-ins.
