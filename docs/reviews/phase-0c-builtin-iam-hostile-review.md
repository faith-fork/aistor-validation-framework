# Hostile independent review brief: built-in IAM test foundation

Use this brief with Claude Code or another independent reviewer after checking out `phase-0c-builtin-iam-design`. Review the branch against its parent commit and the project end goal.

## Reviewer instructions

Act as a skeptical senior infrastructure and security engineer. Review only; do not edit files, run cluster commands, access credentials, create resources, or push changes. Treat the two aliases and topology as owner-provided evidence. Distinguish operator attestation from independently verified facts.

Read the README, architecture/security boundaries, environment contract, test-case contract, multi-tenancy strategy, scenario catalogue, roadmap, handoff, and all changed scripts. Inspect the complete branch diff.

## Questions to answer

1. Is the end goal still a general two-cluster AIStor validation framework, rather than a fixed two-tenant test?
2. Is `tenant_count` genuinely a runtime input, with configurable users per tenant and identity templates? Are any examples accidentally treated as limits?
3. Are the proposed built-in user/group/policy fixtures isolated per cluster and per run, with explicit setup and cleanup ownership?
4. Do the scenarios cover positive access, cross-tenant denial, no-side-effect verification, group membership changes, key lifecycle, and per-cluster identity differences?
5. Are ordinary S3 requests separated from administrative provisioning and protected from root credentials?
6. Do the local probe scripts suppress credentials, bucket names, and raw error output? Are their endpoint and deployment fingerprints described without overstating cluster identity proof?
7. Are topology, version, edition, provider configuration, Phase 0B review, and credential-role claims stated at the right evidence level?
8. Are Keycloak/OIDC, KMS, and replication correctly deferred as separate test tracks without losing them from the end goal?
9. What security flaws, missing prerequisites, ambiguous requirements, or scope drift could prevent safe progress to real integration tests?

## Required response

Return findings as Critical, High, Medium, or Low with exact path and line, evidence, consequence, and correction. Identify missing tests and validation. State whether the design can reach the stated end goal and finish with APPROVE, APPROVE WITH CONDITIONS, or REQUEST CHANGES. Passing local fake-adapter tests is not evidence of AIStor behavior.
