---
name: add-scenario
description: Add or change a validation scenario in this repository, including its assertions, cleanup, negative tests, AWS comparison and catalogue entry. Use when asked to test an S3 operation, policy, IAM action or AIStor feature, or to extend scenario coverage.
---

# Add a scenario

1. **Find the ID.** Look in `docs/testing/scenario-catalogue.md`. Reuse a planned ID only if its meaning matches; never reuse an ID for something else.
2. **Collect the expectation before writing code.**
   - AWS behavior: cite the AWS page and access date.
   - AIStor support: cite the release's documentation. See `docs/capability-inventory/aws-s3-operation-matrix.md`.
   - IAM actions: `generated/iam/s3-api-operation-iam-mapping.csv`. This is AWS metadata, not proof of AIStor behavior.
   - If a source is silent, write `UNKNOWN`. Do not guess.
3. **Fill in the contract** from `docs/design/test-case-contract.md`: prerequisites, roles, resources, steps, assertions, cleanup, risk, timeout.
4. **Check the risk.** High and critical scenarios (Object Lock compliance, replication, IAM provisioning, faults) need gates that do not exist yet. Stop and tell the user.
5. **Extend the fake** for the operations used, including the ways they can fail.
6. **Implement.**
   - Create resources through `RunEngine._create`, so intent is saved first.
   - Use `_assert` for every check, and list each one as required for PASS.
   - Verify state with a separate read, not only the response.
   - For a new resource type, add its cleanup action and ownership check to the registry.
   - `engine.py` holds a single scenario today. For the second one, first extract a scenario interface as its own change.
7. **Test** the pass, each assertion failing, permission denied, a lost response, an interruption after each mutation, and cleanup failure. For a denied request, prove that nothing changed.
8. **Update** the catalogue row, its revision history and `CATALOGUE_REVISION` in `engine.py`.
9. Run the full suite, then the `safety-review` skill.

Passing against the fake means the framework works. Never describe it as AIStor coverage.
