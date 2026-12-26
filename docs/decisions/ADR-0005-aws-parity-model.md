# ADR-0005: Record AWS parity as its own result

- **Status:** Accepted by the owner on 2026-12-26
- **Date:** 2026-12-26

## Context

The product goal is to report what works on AIStor, what does not, and where AIStor behaves differently from AWS S3. ADR-0004 separates documented support from test outcome, but neither field says "works, but not like AWS". The owner decided that AWS behavior is taken from AWS documentation; tests will not run against a real AWS account.

## Decision

Each scenario records a third independent field, `aws_parity`:

| Value | Meaning |
|---|---|
| `SAME` | Observed AIStor behavior matches the cited AWS documentation |
| `DIFFERENT` | It works, but differs from the cited AWS documentation |
| `UNSUPPORTED` | AIStor documents the AWS behavior as unavailable |
| `AISTOR_ONLY` | AWS S3 has no equivalent |
| `UNKNOWN` | AWS documentation is silent or ambiguous, or AIStor was not observed |

- Every value except `UNKNOWN` cites the AWS page and access date, plus the AIStor evidence.
- Expected AWS behavior is written down before the test runs, never derived from the AIStor result.
- A reviewed difference goes in a known-differences register with its scenario ID and first-seen release. A later run raises only new or changed differences.
- `DIFFERENT` is not automatically `FAIL`. A scenario fails when AIStor breaks its own documented contract or a project requirement.

## Consequences

- Parity is always "compared with AWS documentation", and reports must say so. AWS documentation omits details such as some error bodies and header casing; those stay `UNKNOWN`.
- Comparison, the register and the report view are **not implemented**. The field is in [report version 2](../../schemas/run-v2.schema.json), where it is always `UNKNOWN` until a scenario has a documented comparison. The register and report view follow Phase 1B, once real results exist.
- Adding a real AWS account later would add an evidence source without changing these values.
