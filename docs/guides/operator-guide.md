# Operator guide

This version runs **one scenario against a simulated cluster**. It cannot contact AIStor. Requires Linux and Python 3.9 or later; there are no other dependencies.

## Run

```sh
python3 -m aistor_validation run \
  --profile examples/fake-environment.json \
  --output-dir .local/runs
```

The run ID is printed to stderr when generated. Use `--run-id` to choose one; IDs cannot be reused. Never put a secret in a run ID, `--output-dir` or any other argument. Report paths are printed as given; only recognized credential shapes are refused or redacted. If a path contains `[REDACTED]`, the real directory still has its original name. `--simulated-identity NAME` makes a **newly created** fake cluster report another identity, to see the identity check refuse. Use a fresh `--output-dir` for that: an existing fake cluster keeps its identity.

## Exit codes

| Code | Meaning |
|---:|---|
| 0 | Clean: `run` passed and cleaned up, or `reconcile` finished |
| 1 | Completed, but not clean: read the report |
| 2 | Refused: invalid input, reused run ID, or a mismatch |
| 3 | Framework error |
| 130 | Interrupted: reconcile the run |

## Files

`<output-dir>/fake-cluster.<alias>.json` is the simulated cluster. Each run directory contains:

| File | Content |
|---|---|
| `run.json`, `report.html` | The result; both come from the same data |
| `evidence.json` | Each request and assertion, sanitized |
| `registry.json` | Every resource the run may own, and its state |
| `run-state.json` | Progress, used for recovery |

Do not edit these files. A changed registry fails its integrity check, and cleanup is refused.

## Read a result

Check **both** outcomes. Only `PASS` with `SUCCEEDED` or `NOT_REQUIRED` is a clean pass.

| Test outcome | Meaning |
|---|---|
| `PASS` | Every required assertion was true |
| `FAIL` | The service answered incorrectly |
| `INCONCLUSIVE` | Identity, permission, connectivity or name conflict; says nothing about the product |
| `SKIPPED` | A prerequisite was missing |
| `ERROR` | The framework or adapter misbehaved |

| Cleanup outcome | Meaning | Action |
|---|---|---|
| `SUCCEEDED` | Every created resource was verified absent | None |
| `NOT_REQUIRED` | The run created nothing | None |
| `FAILED` | A resource could not be removed | Fix the cause, then reconcile |
| `UNKNOWN` | The framework cannot prove the final state | See below |
| `RETAINED_INTENTIONALLY` | Kept by policy | Follow the retention plan |

## Recover an interrupted run

```sh
python3 -m aistor_validation reconcile \
  --profile examples/fake-environment.json \
  --output-dir .local/runs \
  --run-id <run-id>
```

Use the **same, unmodified** profile. Reconciling never repeats the scenario; it only finishes cleanup. A settled run is left untouched.

If the outcome is `UNKNOWN`:

- **A resource is `STATE_UNKNOWN`:** a create got no answer and the resource is absent. Reconcile again after five minutes. `--settle-seconds` changes that wait; lower it only when a late create is impossible.
- **A resource is `MISSING`:** something else removed it. Find out what.
- **`ResourceRegistryUntrusted`:** the registry is missing or altered. Nothing was deleted. Identify leftovers manually by the `avf-` prefix **and** the run's `ownership_marker` in `run-state.json`.

## Attest a disposable environment

1. Finish the profile, including `profile_revision` and `"environment_disposition": "DISPOSABLE"`.
2. Run `python3 -m aistor_validation profile-digest --profile <file>`.
3. Add a `disposable_attestation` to **each** cluster, naming that cluster's identity, with the digest as `profile_content_sha256`. Fields are listed in the [configuration contract](../operations/configuration-and-environments.md).

Any later profile change invalidates both attestations. An attestation never enables high-risk tests by itself.
