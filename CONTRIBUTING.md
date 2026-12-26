# Contributing

## Current phase

Phase 1A allows framework code that runs only against fakes ([ADR-0001](docs/decisions/ADR-0001-documentation-first.md)). Real S3 or admin adapters remain blocked until their gates in the [roadmap](docs/roadmap/phase-plan.md) are met.

Follow [AGENTS.md](AGENTS.md) for safety rules and the [developer guide](docs/guides/developer-guide.md) for code and tests. Run the full test suite before every commit.

## Documentation contributions

- Keep claims tied to authoritative sources or reproducible observations.
- Include product edition and version applicability.
- Distinguish documented support from observed behavior.
- Never label an API unsupported merely because it is absent from a partial catalogue.
- Update the documentation index when adding or moving documents.
- Record material design decisions and rationale.
- Keep examples free of real endpoints, credentials, customer bucket names, and production data.

## Test catalogue contributions

Every proposed test must identify the capability, preconditions, actions, assertions, cleanup, risk, profile, and evidence requirements. Negative tests must assert both denial and absence of side effects.

## Pull requests

- One coherent workstream per PR.
- Explain scope, sources, assumptions, and unresolved questions.
- Identify whether the change affects test expectations or coverage metrics.
- Do not include secrets or sensitive environment information.
- Require review for changes to safety boundaries, credential handling, or destructive behavior.

## Naming

Use stable IDs for capabilities and test cases. Do not renumber IDs simply because tests are reordered.
