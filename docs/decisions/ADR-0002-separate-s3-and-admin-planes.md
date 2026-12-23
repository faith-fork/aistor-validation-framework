# ADR-0002: Separate S3 protocol tests from AIStor administration

- **Status:** Accepted
- **Date:** 2026-12-23

## Context
Some test prerequisites require creating users, policies, buckets, or replication rules. Those setup operations may use AIStor administrative interfaces, while customer-facing compatibility must be measured through S3 APIs.

## Decision
Maintain separate S3 and AIStor administration adapters. Administrative setup and inspection must not be counted as S3 API coverage. Ordinary customer-like test actions must use S3 credentials and S3 requests.

## Consequences
- Reports can distinguish protocol coverage from admin automation.
- Root/admin credentials are limited to setup tasks.
- The framework can test the same S3 behavior using tenant-scoped credentials.
