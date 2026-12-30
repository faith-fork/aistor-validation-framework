# Documentation index

This directory is the project’s design and handoff authority. Runtime implementation is tracked separately under `aistor_validation/` and remains subject to the phase review gates.

## Guides
- [Operator guide](guides/operator-guide.md)
- [Developer guide](guides/developer-guide.md)
- [Project rules for agents and contributors](../AGENTS.md)

## Product and scope
- [Product requirements](product/requirements.md)
- [Scope and non-goals](product/scope-and-non-goals.md)

## Architecture
- [System overview](architecture/system-overview.md)
- [Components and boundaries](architecture/components-and-boundaries.md)
- [Security and safety model](architecture/security-and-safety.md)

## Architecture decisions
- [ADR-0001 Documentation-first development](decisions/ADR-0001-documentation-first.md)
- [ADR-0002 Separate S3 and admin planes](decisions/ADR-0002-separate-s3-and-admin-planes.md)
- [ADR-0003 Safe resource ownership](decisions/ADR-0003-safe-resource-ownership.md)
- [ADR-0004 Separate support and outcome status](decisions/ADR-0004-capability-status-model.md)
- [ADR-0005 AWS parity as its own result](decisions/ADR-0005-aws-parity-model.md)
- [ADR-0006 Tenancy and identity](decisions/ADR-0006-tenancy-and-identity.md)
- [ADR-0007 Bucket ownership marker](decisions/ADR-0007-bucket-ownership-marker.md)
- [ADR-0008 Fixed replication buckets](decisions/ADR-0008-fixed-replication-buckets.md)
- [ADR-0009 Changing users, groups and policies (proposed)](decisions/ADR-0009-changing-identities.md)

## Design specifications
- [Capability catalogue](design/capability-catalogue.md)
- [Test-case contract](design/test-case-contract.md)
- [Execution lifecycle](design/execution-and-dependencies.md)
- [Results and reporting](design/results-and-reporting.md)
- [Phase roadmap and current gates](roadmap/phase-plan.md)

## Capability inventory
- [S3 API inventory — evidence baseline](capability-inventory/s3-api-inventory.md)
- [AWS S3 API operation coverage matrix](capability-inventory/aws-s3-operation-matrix.md)
- [AIStor feature matrix](capability-inventory/aistor-feature-matrix.md)
- [AWS IAM action, resource, condition-key and operation mapping design](testing/iam-authorization-matrix.md)
- [Preserved AWS S3 Service Reference snapshot and provenance](../data/aws-service-reference/s3.provenance.json)
- [AWS S3 permission-only action evidence and provenance](../data/aws-service-reference/s3-permission-only-evidence.json)
- [Generated AWS S3 IAM inventory and API operation mapping](../generated/iam/s3-api-operation-iam-mapping.csv)

## Test strategies
- [Qualification plan: stages and release gate](testing/qualification-plan.md)
- [Phase 1B entry plan](testing/phase-1b-entry-plan.md)
- [Core S3 plan (draft)](testing/core-s3-plan.md)
- [Tenant isolation plan](testing/tenant-isolation-plan.md)
- [Access keys, temporary credentials and withdrawn permissions (part A passed on one cluster, so did part B, except revoking temporary logins)](testing/tenant-credentials-plan.md)
- [Multi-tenancy and IAM](testing/multi-tenancy.md)
- [IAM action, resource and condition-key qualification](testing/iam-authorization-matrix.md)
- [Initial scenario catalogue](testing/scenario-catalogue.md)
- [Cross-cluster replication](testing/replication.md)
- [Bucket replication plan](testing/bucket-replication-plan.md)
- [Resilience and performance qualification](testing/resilience-and-performance.md)

## Operations and delivery
- [Environment and configuration contract](operations/configuration-and-environments.md)
- [Limited credential for the runner (draft)](operations/runner-credential.md)
- [Set up one-way replication by hand (for review)](operations/replication-setup.md)
- [Switch on the revocation of temporary logins (for review)](operations/token-revocation.md)
- [Codex execution and cluster-testing playbook](operations/codex-execution-playbook.md)
- [Upgrade and regression process](operations/upgrade-regression.md)
- [Roadmap](roadmap/phase-plan.md)
- [Engineering handoff](handoff/engineering-handoff.md)
- [Hostile independent review brief for built-in IAM foundation](reviews/phase-0c-builtin-iam-hostile-review.md)
- [Phase 1A review and fixes](reviews/phase-1a-independent-review.md)
- [Phase 1B safety code: author self-review](reviews/phase-1b-safety-self-review.md)
- [Phase 0B and 0D independent review brief and record](reviews/phase-0b-0d-review-brief.md)

## Schemas
- [Report, version 2](../schemas/run-v2.schema.json)
- [Older report, version 1](../schemas/run-v1.schema.json)
- [Evidence manifest](../schemas/manifest-v1.schema.json)
- [Summary of all tests](../schemas/summary-v1.schema.json)
- [Release comparison](../schemas/comparison-v1.schema.json)
- Working files: [evidence](../schemas/evidence-v1.schema.json), [registry](../schemas/registry-v1.schema.json), [run state](../schemas/run-state-v1.schema.json)

## Tooling
- [Fake-adapter CLI](../aistor_validation/cli.py)
- [Fake-adapter execution engine](../aistor_validation/engine.py)
- [Fake two-cluster environment profile](../examples/fake-environment.json)
- [Fake-adapter execution tests](../tests/test_fake_execution.py)
- [Network block for real runs](../tools/no_internet.py)
- [IAM inventory generator](../tools/generate_iam_inventory.py)
- [IAM inventory generation tests](../tests/test_iam_inventory_generation.py)
- [Read-only probe tests](../tests/test_readonly_probes.py)

## Documentation rules

Every capability statement must be traceable to an AIStor release, an authoritative source, or an observed test result. Do not silently convert an unknown capability into an unsupported one. Update the catalogue and its revision history when evidence changes.
