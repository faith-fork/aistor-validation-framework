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

The owner reports `cl1miniossl` and `cl2miniossl` aliases. On 2026-12-25, both aliases were present in the active Codex `mc` configuration. Outputs that could contain credentials or bucket names were suppressed:

| Command | Exit status | Result |
|---|---:|---|
| `mc alias export cl1miniossl` | 0 | Alias present; output suppressed |
| `mc alias export cl2miniossl` | 0 | Alias present; output suppressed |
| Sandboxed `mc ls cl1miniossl/` | 1 | Runner could not open the TCP connection |
| Sandboxed `mc ls cl2miniossl/` | 1 | Runner could not open the TCP connection |
| Escalated `mc ls cl1miniossl/` | 0 | Authenticated S3 `ListBuckets` succeeded |
| Escalated `mc ls cl2miniossl/` | 0 | Authenticated S3 `ListBuckets` succeeded |
| Owner-run `mc admin info --json cl1miniossl/` | 0 | Read-only server info returned |
| Owner-run `mc admin info --json cl2miniossl/` | 0 | Read-only server info returned |

`mc` version: `RELEASE.2026-09-19T15-24-59Z`. DNS resolution succeeded for both configured endpoints, while sandboxed TCP connections were denied with `PermissionError`. Owner-run admin-info output reports different deployment-ID fingerprints, the same server version field (`2026-09-19T17:05:25Z`) and commit ID (`cea38c7e83d1ebafea7b9b5d1be53878deaa9772`), plus 9 servers/46 drives for cluster 1 and 4 servers/96 drives for cluster 2. Different deployment fingerprints support distinct deployments but do not match expected identities without an expected-ID source. The owner confirms both topology counts are expected; they supersede the initial 4 nodes × 4 drives assumption. The operator attested the credentials are authorized for read-only admin info; the role was not independently verified. Edition and identity-provider/KMS/replication feature configuration remain unknown. A prior bare `mc ls cl1miniossl` / `mc ls cl2miniossl` check without the trailing slash was not a valid remote-alias check; its zero exit status is not evidence of connectivity.

Before administrative discovery, confirm the expected identities/endpoints and that these aliases use designated read-only discovery identities. Any further cluster work remains read-only unless separately approved; do not create, update or delete cluster resources.

### Local read-only probe

To collect a report from the user's shell without elevated Codex network access, run from the repository root:

```sh
python3 tools/readonly_cluster_probe.py --confirm-designated-discovery-credentials --output .local/readonly-cluster-probe.json
```

Use the confirmation flag only if both aliases use designated read-only, non-root discovery credentials. Without it, the script checks only whether aliases are configured and skips S3 requests. The script suppresses bucket listings, never prints credential-file content or raw request errors, and writes a sanitized report under the ignored `.local/` directory. Its endpoint fingerprints compare configured origins only; they do not prove that aliases reach distinct clusters. It performs no administrative or mutating commands. Share `.local/readonly-cluster-probe.json` for review.

To request only server information and topology, run the separate admin-info probe from the same local shell:

```sh
python3 tools/readonly_admin_info_probe.py --confirm-admin-info-read-only --output .local/readonly-admin-info.json
```

Use this flag only if the aliases use designated non-root discovery credentials authorized for `mc admin info`. The command is read-only, but it calls the administrative information endpoint. The script reports sanitized version/build fields, server/drive counts and deployment-ID fingerprints when present; it suppresses raw output and errors. Without the flag, it performs no admin request. Share `.local/readonly-admin-info.json` for review. Do not run this probe if its permission scope is uncertain.

### Deferred Keycloak development service

Keycloak/OIDC is deferred while the first IAM tests use AIStor built-in local users. No Keycloak container has been started or integrated with AIStor.

Do not configure cluster OIDC as part of the built-in IAM phase. When the OIDC phase begins, use the official [Keycloak Docker getting-started guide](https://www.keycloak.org/getting-started/getting-started-docker) and [container guide](https://www.keycloak.org/server/containers), then establish a TLS endpoint reachable from the AIStor deployments.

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
- 2026-12-25: Added current alias access status and a user-run, non-escalated read-only S3 probe.
- 2026-12-25: Added sanitized owner-run admin-info findings, including version/build, deployment-ID fingerprints and topology counts.
