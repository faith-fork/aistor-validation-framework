# Resilience and performance qualification

## 1. Separation from functional regression

Functional regression verifies correctness. Performance qualification measures latency, throughput, concurrency, and replication lag. A performance deviation must not automatically be classified as an S3 API compatibility failure.

Smoke and full-regression profiles may capture basic timings. Extended qualification owns sustained/high-concurrency workloads and controlled fault scenarios.

## 2. Workload dimensions

- object size: zero-byte, small, medium, large, and multipart-scale;
- operation mix: PUT, GET, HEAD, LIST, COPY, DELETE, multipart;
- concurrency and request rate;
- bucket count and object count;
- key naming patterns and prefix distribution;
- versioning and Object Lock enabled/disabled;
- encryption modes where configured;
- tenant mix and noisy-neighbor patterns;
- replication enabled/disabled and one-way/two-way.

Workload values must be configurable and bounded by environment policy.

## 3. Measurements

- request latency: p50, p95, p99, max;
- throughput: operations/s and bytes/s;
- error and retry rate;
- time to list and paginate;
- replication convergence/lag;
- resource utilization only when reliable metrics are available;
- test payload digest and data-integrity result.

## 4. Controlled fault scenarios

Potential scenarios:
- one AIStor process restart;
- one node unavailable;
- one drive unavailable;
- temporary inter-cluster network loss;
- notification target unavailable;
- KMS unavailable;
- client interruption during multipart upload.

These are **not** routine smoke/full tests. They require a disposable or explicitly approved environment, a preflight checklist, a recovery plan, and operator confirmation. No automatic disk removal or production node shutdown is permitted by the initial framework.

## 5. Recovery assertions

After the fault is removed:
- service endpoints recover;
- existing objects remain readable;
- writes resume;
- no unexpected object corruption or version loss occurs;
- replication backlog converges within the configured bound;
- incomplete multipart uploads are accounted for;
- cleanup completes safely.

## 6. Baseline comparison

Compare only equivalent hardware, topology, client version, workload, concurrency, and feature configuration. Clearly mark environmental differences and avoid treating noisy performance measurements as definitive regressions without repeated runs and thresholds.
