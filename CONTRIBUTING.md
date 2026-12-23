# Contributing

## Current phase

This repository is in a documentation-first architecture and capability-baseline phase. Do not add implementation code until the Phase 0 design gate is approved.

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

- One coherent documentation/design workstream per PR.
- Explain scope, sources, assumptions, and unresolved questions.
- Identify whether the change affects test expectations or coverage metrics.
- Do not include secrets or sensitive environment information.
- Require review for changes to safety boundaries, credential handling, or destructive behavior.

## Naming

Use stable IDs for capabilities and test cases. Do not renumber IDs simply because tests are reordered.
