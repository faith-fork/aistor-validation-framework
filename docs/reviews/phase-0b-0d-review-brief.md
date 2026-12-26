# Phase 0B and 0D independent review brief

- **Content to review:** commit `27411166e70757897ee20215c84ba348b030e280`
- **Prepared by:** Claude Code, 2026-12-26. Claude Code also amended the Phase 0D contracts during Phase 1A, so it cannot approve them.
- **Status:** **Phase 0B approved by Codex on 2026-12-26 at `bd03e61bd4be46daf8af73f219fbc88fdad0eaf1`**, for AWS metadata only; it is not evidence about AIStor. **Phase 0D is not approved**: its second-review findings are corrected and await re-review.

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
| 0B | Codex | `27411166e70757897ee20215c84ba348b030e280` | REQUEST CHANGES | 2026-12-26 |
| 0D | Codex | `27411166e70757897ee20215c84ba348b030e280` | REQUEST CHANGES | 2026-12-26 |
| 0B | Codex | `bd03e61bd4be46daf8af73f219fbc88fdad0eaf1` | APPROVE | 2026-12-26 |
| 0D | Codex | `bd03e61bd4be46daf8af73f219fbc88fdad0eaf1` | REQUEST CHANGES | 2026-12-26 |
| 0D | Separate Claude agent (recommendation only) | `6ec759e06e0a536ccdfc6c9c62ef0889c5dc027a` | REQUEST CHANGES | 2026-12-26 |
| 0D | Separate Claude agent (recommendation only) | `d078ed0` | REQUEST CHANGES | 2026-12-26 |
| 0D | Separate Claude agent (recommendation only) | `1546210` | APPROVE | 2026-12-26 |
| 0D | Project owner | `2aadf25` | APPROVE | 2026-12-26 |
| 0D | Project owner | Change after approval | Cluster-side address rule and its record [removed](../design/execution-and-dependencies.md#one-runner-host-per-cluster) | 2026-12-26 |

## Findings and resolution

All seven Phase 0B claims held. For Phase 0D, claims 3, 6 and 7 held, claims 1, 2 and 5 were disproved, and claim 4 was unverified.

| Phase | Severity | Finding | Resolution |
|---|---|---|---|
| 0B | Medium | Conflicting definitions of done | The roadmap governs; the other two documents assign AIStor work to later phases |
| 0B | Low | Permission-only source page not preserved | Dated excerpt added, with a test that it matches. It cannot prove what the page said on 2026-12-24 |
| 0B | Suggestion | Matrix parsing could drop rows silently | The generator now refuses malformed, repeated, unknown or missing rows, with a test for each |
| 0D | Medium | Evidence lifecycle not specified | [Evidence package, access, retention and deletion](../design/results-and-reporting.md#31-evidence-package), with typed, versioned [schemas](../../schemas/) |
| 0D | Medium | No cross-machine locking contract | [One runner host per cluster](../design/execution-and-dependencies.md#one-runner-host-per-cluster) |
| 0D | Medium | Cancellation has no distinct result | [`run_status` and scenario outcomes](../design/execution-and-dependencies.md#cancellation) |
| 0D | Medium | Stale confirmation undefined | [High-risk confirmation](../design/execution-and-dependencies.md#high-risk-confirmation) |
| 0D | Medium | Configuration restoration has no protocol | [Deferred and refused](../design/execution-and-dependencies.md#changing-existing-configuration) until a reviewed protocol exists |
| 0D | Low | AWS parity missing from some contracts | Added to the test-case contract, roadmap and handoff |
| 0D | Clarification | "Deterministic" names | Defined as stable through recovery, not derivable from the run ID |

### Second review of Phase 0D

| Severity | Finding | Resolution |
|---|---|---|
| Medium | Retention attributed to an unconfirmed owner decision | The owner did set the one-week maximum on 2026-12-26. The exceptions were the author's; the owner confirmed them later the same day. The "standing approval" wording is removed |
| Medium | No schemas for the separate evidence, registry and run-state files | Schemas added. Tests check each file every time it is written |
| Medium | Competing hosts are not prevented | Added a [cluster-side restriction](../design/execution-and-dependencies.md#one-runner-host-per-cluster) that must be proven before the first write. The owner later removed it |

Points the re-reviewer should challenge:

- Configuration set on a resource that the same run created is allowed, because it is removed with the resource. The review suggested blocking configuration changes more broadly.
- Evidence retention is at most 7 days, by owner decision. Check that the exceptions, the upgrade baseline rule and the decision record are workable.
- The owner confirmed the one-runner rule, the 60-minute limit and the retention exceptions on 2026-12-26.
- Report version 2, the manifest, `run_status`, the runner lock and terminal redaction are now implemented against the fake, on `phase-1b-safety-foundations`. That code needs its own review.
- `tests/schema_check.py` is a small checker written for this project, because the framework used only the standard library at the time. It covers only the keywords these schemas use, and refuses others.
- High-risk confirmations are a requirement, not working code.

**What to re-review:** `bd03e61bd4be46daf8af73f219fbc88fdad0eaf1` to the head of `phase-1b-safety-foundations`. Record the exact commit in the decision.
