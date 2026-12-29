---
name: recover-run
description: Diagnose and safely reconcile an interrupted, failed or uncleaned validation run. Use when a run was killed, exits with code 1, 3 or 130, reports cleanup FAILED or UNKNOWN, or leaves avf- resources behind.
---

# Recover a run

Run directories may be under `.local/`. Read only the one the user names.

1. **Get** the output directory, run ID and the exact profile used. Do not edit the profile: a changed one is refused.
2. **Read without changing anything:** `run-state.json` (`stage`, both outcomes, `reason`), `registry.json` (states) and the end of `evidence.json`.
3. **Explain** what happened and what may remain, before acting.
4. **Reconcile:**

   ```sh
   .venv/bin/python -m aistor_validation reconcile --profile <profile> --output-dir <dir> --run-id <id>
   ```

   If `run-state.json` has `identity_cleanup: NOT_CONFIRMED`, `reconcile` does not remove the test's user. Tell the user to follow "Afterwards" in `docs/testing/tenant-credentials-plan.md`: it needs `tools/identity_changes.py --finish` and their administrator login.

5. **Interpret the result** with the tables in `docs/guides/operator-guide.md`:
   - `STATE_UNKNOWN`: wait five minutes and reconcile again. Lower `--settle-seconds` only if the user confirms a late create is impossible.
   - `FAILED`: fix the reported cause, then reconcile again.
   - `MISSING` or `ResourceRegistryUntrusted`: stop. The user must investigate.

Never edit or delete run files to get past a refusal, and never delete a resource by its `avf-` prefix alone. Report both outcomes, and list anything unresolved.
