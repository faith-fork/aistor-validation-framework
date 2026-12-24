# Codex execution and cluster-testing playbook

**Purpose:** Define how local Codex should collaborate with the architecture/research workflow and safely validate the framework against the two AIStor clusters.

Codex is the preferred environment for repository-local engineering and direct cluster testing when it has access to the user's local repository, CLI tools, network and approved credentials. The ChatGPT web workspace remains useful for product decisions, documentation research, design review and independent review of Codex output.

## 1. Division of responsibility

| Work | Primary environment | Reason |
|---|---|---|
| Product direction, scope, architecture decisions | ChatGPT conversation | Long-lived decision record and design review |
| Current AWS/AIStor documentation research | ChatGPT web research | Efficient source discovery and citation |
| Repository inspection and implementation | Codex local | Direct local filesystem, Git and developer toolchain |
| Unit tests, static analysis, packaging | Codex local | Runs the actual local toolchain |
| Read-only cluster discovery | Codex local | Direct access to cluster endpoints and installed clients |
| Controlled S3 integration tests | Codex local | Real network path and credential configuration |
| Cross-cluster replication tests | Codex local | Requires access to both clusters |
| Test result interpretation and product decisions | Joint: Codex evidence + ChatGPT review | Separate observation from conclusion |
| Release qualification and sign-off | Human owner | Requires explicit environment and risk approval |

Codex is not automatically trusted with unrestricted cluster administration. Its local access must be constrained to the task and the target environment.

## 2. Repository workflow

- Clone the private repository and checkout `architecture-baseline`.
- Read root README, this playbook, architecture, safety model, test-case contract, operation matrix and scenario catalogue before changing code.
- Do not work directly on `main`.
- Use a dedicated branch or Git worktree for each implementation task.
- Keep changes small, run tests, inspect diffs, and report exact commit/branch identifiers.
- Never commit credentials, tokens, private keys, endpoint secrets, raw environment dumps or unsanitized request traces.
- Do not silently rewrite architecture decisions. Propose an ADR change with rationale and consequences.
- Do not merge or open a pull request without the repository owner's explicit instruction.

## 3. Initial reconnaissance status

The initial repository-only reconnaissance found that the two planned AIStor clusters are not configured or available. No cluster connectivity or operation was attempted. Their identities, versions, topology, credential roles and feature configurations are unverified.

Do not attempt cluster connectivity until the environment profile supplies the expected aliases, identities, endpoints and designated read-only discovery credentials. When targets are configured, the first direct cluster task must be read-only and must not create, update or delete any cluster resource.

### Required outputs

For each configured cluster alias:
- confirm the alias maps to the expected endpoint without printing credentials;
- report endpoint scheme/host with sensitive path/query components removed;
- record TLS verification and CA trust configuration (never private key contents);
- capture AIStor edition/version/build using an approved read-only method;
- capture cluster identity/fingerprint and topology only where the existing admin read-only interface permits it;
- run a minimal authenticated S3 read-only check such as ListBuckets only with an explicitly designated discovery identity;
- report credential role/alias, never access key ID or secret;
- record timestamp, tool versions and command exit status;
- state whether the two aliases resolve to distinct expected clusters.

If a command requires root/admin credentials, do not proceed unless the task explicitly authorizes that read-only admin check. Do not dump environment variables, shell history, credential files, process arguments or configuration values containing secrets. Never print raw `mc alias list`, cloud credential config, or secret-bearing config files.

### Forbidden during reconnaissance

- Create/delete buckets, users, policies, access keys, service accounts or replication rules.
- PUT, COPY, DELETE, tagging, lifecycle, versioning or Object Lock operations.
- Change cluster settings, identity provider, KMS, notifications, quotas, QoS or replication.
- Restart services, reboot nodes, change disks/network, or run load/fault tests.
- Use broad administrative credentials for ordinary S3 operations.
- Assume that a configured alias is the intended qualification cluster without verifying identity.

If the environment cannot be positively identified or a read-only action is ambiguous, stop and report the blocker.

## 4. Test-environment safety contract

Before the first write test, require a separate approved test-environment profile containing:
- exact cluster aliases and verified fingerprints;
- explicit confirmation that the targets are qualification/lab environments;
- unique framework resource namespace and collision policy;
- designated admin setup credential alias;
- designated tenant-scoped S3 credential aliases;
- maximum object size, worker count, request rate and timeouts;
- cleanup behavior and orphan handling;
- allowed test profiles and risk classes;
- explicit enablement for replication, Object Lock, STS, KMS and notification scenarios.

A test run must abort if it cannot prove resource ownership. All resources must be registered before mutation and cleanup must use that registry only.

## 5. Permission and sandbox posture

Use the narrowest Codex permission profile that still supports the task:
- repository review: read-only;
- repository edits and local tests: workspace-write scoped to the project;
- network access: only the destinations needed for source control and the explicitly approved cluster endpoints;
- broad unrestricted filesystem/network access: not the default and not required for ordinary work.

The Codex sandbox controls local command access, but it does not replace application-level safety checks. A process permitted to reach an S3 endpoint can still perform destructive S3 calls if its credentials allow them. The framework itself must enforce the resource registry, profile risk gates and operation allowlist.

## 6. Codex initial prompt

Use the following after the two planned clusters have been configured and the approved discovery credential aliases are available:

> Read the repository documentation, especially README.md, docs/architecture/security-and-safety.md, docs/design/test-case-contract.md, docs/capability-inventory/aws-s3-operation-matrix.md, docs/testing/scenario-catalogue.md and this playbook.
>
> Do not edit files or run write operations against either AIStor cluster.
>
> Perform a read-only review of the repository and the configured AIStor cluster aliases. First verify that aliases and designated read-only discovery identities are present. Do not attempt connectivity if they are absent or ambiguous. Do not print secrets, environment variables, credential file contents, access key IDs, tokens, or private configuration. Do not use root/admin credentials for ordinary S3 calls.
>
> Verify that the two aliases resolve to the expected distinct clusters. Capture AIStor version/build, cluster fingerprint and basic topology only through approved read-only commands. Use only a designated read-only discovery identity for S3 checks. Do not create, update or delete any resource. If cluster identity or permission scope is ambiguous, stop.
>
> Return: (1) repository review findings, (2) cluster A/B identity and version summary with secrets redacted, (3) exact read-only commands and exit statuses, (4) blockers and uncertainties, (5) proposed environment profile fields, and (6) a recommended next implementation task. Do not commit or push anything.

## 7. Subsequent Codex work sequence

1. Read-only reconnaissance and repository gap review.
2. Fetch/snapshot AWS service authorization JSON from an approved source, calculate SHA-256, normalize actions/resources/condition keys, and generate deterministic output.
3. Validate operation/action mapping against official source metadata.
4. Expand the scenario catalogue and fixture definitions; no cluster writes.
5. Implement framework skeleton and schema validation with unit tests.
6. Implement dry-run planner and resource registry; test cleanup logic using fake adapters.
7. Implement S3 adapter and local/mock tests.
8. Run a small approved integration smoke suite against one dedicated test namespace.
9. Add cross-cluster replication scenarios only after separate approval and verified disposable test buckets.
10. Add full regression, reporting and historical comparison.

Each task should have explicit inputs, allowed writes, forbidden actions, acceptance criteria and expected artifacts.

## 8. Evidence and reporting requirements

Codex must distinguish:
- observed response from interpretation;
- product failure from environment, network, identity or framework error;
- documented support from observed support;
- expected unsupported behavior from unexpected failure;
- successful test from cleanup success.

For each run, preserve sanitized request metadata, response status/error code, request IDs, timings, object/version state, assertions and cleanup result. Never persist secret headers, Authorization values, session tokens, SSE-C key material, KMS credentials or presigned URLs containing signatures.

## 9. Handoff back to ChatGPT

For each Codex task, provide:
- branch and commit SHA;
- files changed;
- commands run and test summaries;
- cluster alias and version/build used (no secrets);
- scenario IDs executed;
- result counts by PASS/FAIL/PARTIAL/UNSUPPORTED/SKIPPED/INCONCLUSIVE/ERROR;
- cleanup status and orphan list;
- raw evidence artifact paths (sanitized);
- unresolved issues and decisions requiring product-owner input.

Do not report a cluster test as complete without its run ID and evidence location.

## 10. Sources

- [Codex CLI: inspect, edit and run local repositories](https://learn.chatgpt.com/docs/codex/cli)
- [Codex CLI permissions](https://learn.chatgpt.com/docs/permissions)
- [Codex non-interactive execution](https://learn.chatgpt.com/docs/non-interactive-mode)
- [Inside the Codex sandbox](https://openai.com/index/inside-the-codex-sandbox/)

## Revision history

- 2026-12-24: Initial Codex collaboration and direct-cluster safety playbook.
