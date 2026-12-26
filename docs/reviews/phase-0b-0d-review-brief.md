# Phase 0B and 0D independent review brief

- **Content to review:** commit `27411166e70757897ee20215c84ba348b030e280`
- **Prepared by:** Claude Code, 2026-12-26. Claude Code also amended the Phase 0D contracts during Phase 1A, so it cannot approve them.
- **Status:** not reviewed. Phase 0B and Phase 0D are **not approved**.

## Rules for the reviewer

Review only. Do not edit files, commit, push, contact either cluster, run `mc` or the `tools/readonly_*` probes, or read `.local/`, credentials or secret-bearing environment variables. You may run:

```sh
python3 -m unittest discover -s tests
python3 tools/generate_iam_inventory.py --output-dir <new temporary directory>
```

If you can open public AWS or MinIO documentation, do so for the sourcing questions. Otherwise mark those points unverified. Treat the "known gaps" below as starting points, not as a complete list.

Give **two separate decisions**. One phase may pass while the other fails.

## Part 1: Phase 0B, AWS IAM metadata

**Scope:** `data/aws-service-reference/`, `generated/iam/`, `tools/generate_iam_inventory.py`, `tests/test_iam_inventory_generation.py`, `docs/testing/iam-authorization-matrix.md` and `docs/capability-inventory/`. None of these changed between `b56d916` and the commit above.

**Exit criterion** (`docs/roadmap/phase-plan.md`): snapshot provenance and integrity, normalization, mappings, classifications, and an independent decision recorded. AIStor support is a separate evidence track.

Try to disprove these claims:

1. The generated files are exactly what the generator produces from the committed snapshot.
2. No action, resource, condition key, operation or authorizer in the snapshot is lost or altered.
3. The counts are right: 183 actions, 13 resource types, 64 condition keys, 198 operations. Actions split 150 mapped, 2 permission-only, 31 unmapped. Of the 119 operations in the matrix, 103 have an S3 authorizer and 16 do not.
4. A missing mapping is never presented as "no permission needed", "permission-only" or "unsupported".
5. Listed authorizers are never presented as the minimum permissions.
6. Nothing presents AWS metadata as AIStor behavior.
7. The provenance claims no more than the checksum proves.

Known gaps to rule on:

- **Three definitions of done.** The roadmap criterion is metadata only. Section 8 of the authorization matrix and section 10 of `s3-api-inventory.md` also require AIStor evidence, scenarios and negative tests, which do not exist. Which one governs, and must the others change before approval?
- **Permission-only evidence is a manual page reading.** It names 2 actions and has no saved copy. Are others wrongly left as `NO_OPERATION_MAPPING`, such as `ReplicateObject`, `ReplicateDelete` or `ObjectOwnerOverrideToBucketOwner`?
- **Unmapped actions that share a name with an operation**, such as `GetObjectAttributes`. Is the published data represented faithfully, and is the limitation clear to someone writing a policy test?
- **Matrix parsing.** The generator finds operations with a regular expression over a Markdown table. Can a formatting mistake silently drop an operation?

## Part 2: Phase 0D, execution, result and evidence contracts

**Scope:** `docs/design/execution-and-dependencies.md`, `docs/design/results-and-reporting.md`, `docs/design/test-case-contract.md`, `docs/architecture/security-and-safety.md`, `docs/operations/configuration-and-environments.md`, ADR-0003, ADR-0004 and ADR-0005. The contracts date from `b94afcc`. Review `b94afcc..27411166e70757897ee20215c84ba348b030e280` for the later amendments.

**Exit criterion** (`docs/roadmap/phase-plan.md`): run lifecycle, resource ownership, independent outcomes, evidence schema, cleanup and recovery, and report contract reviewed. "Before Phase 0D exits" in that file lists what the contracts must define.

Try to disprove these claims:

1. Every item on that list is defined precisely enough to implement and test.
2. The documents agree with each other and with the approved Phase 1A code.
3. No contract permits deleting or restoring something whose ownership is unproven.
4. Support, test outcome, AWS parity and cleanup outcome cannot overwrite one another.
5. The lifecycle has an honest end state for a crash, a cancellation and an unknown remote state.
6. `DISPOSABLE` alone never authorizes a high-risk scenario.
7. Requirements not yet implemented are not described as working.

Known gaps to rule on:

- **Evidence retention.** The list requires it, but the design documents do not appear to define how long evidence is kept or who may remove it.
- **Evidence integrity.** Digests of artifacts are mentioned, but not their format, coverage or verification. The Phase 1A registry digest detects damage, not tampering.
- **Deterministic names.** The execution design calls for a "deterministic run-scoped name". Phase 1A adds a random ownership marker to names.
- **Changes to existing configuration.** Ownership covers created resources. Is saving, restoring and recovering a changed policy, notification or replication rule defined well enough for later phases?
- **Concurrent runs.** Exclusive locks are required, but no mechanism is defined for runners on different machines.
- **High-risk confirmation.** "Stale" is not given a time limit.

For each gap, say whether it blocks Phase 0D, blocks only a named later phase, or is acceptable as written.

## Required response

For each part:

1. Findings ranked Critical, High, Medium or Low, each with file and line, evidence, consequence and correction.
2. A verdict on every numbered claim: held, disproved or unverified.
3. A ruling on every known gap.
4. What you ran, what you only read, and what you could not verify.
5. **APPROVE** or **REQUEST CHANGES** for that phase, at the exact commit above.

## Decisions

| Phase | Reviewer | Commit | Decision | Date |
|---|---|---|---|---|
| 0B | *pending* | | | |
| 0D | *pending* | | | |
