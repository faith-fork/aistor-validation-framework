---
name: phase-gate
description: Check whether a roadmap phase meets its exit criteria and prepare a review record. Use when asked if a phase is done, ready, or can move on, or to prepare a phase for approval.
---

# Phase gate

1. Read the phase's exit criteria in `docs/roadmap/phase-plan.md` and its status in `docs/handoff/engineering-handoff.md`.
2. For each criterion, find evidence in the repository: file and line, test name, or recorded decision. Mark it **met**, **not met** or **no evidence**. A document saying something is done is not evidence.
3. Run the full test suite and record the commit, count and result.
4. Compare the docs with the code, and list claims broader than the evidence.
5. Check earlier phases: list approvals that are still missing.
6. Prepare or update a record in `docs/reviews/` with the commit, criteria table, open findings, limits, and an **empty** decision row.

Never fill in the decision. Only the owner or a reviewer who did not write the work may approve. Finish by stating who needs to decide what.
