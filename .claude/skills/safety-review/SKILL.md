---
name: safety-review
description: Review a change in this repository against its ownership, outcome, recovery and redaction rules. Use before committing changes to aistor_validation or tools, when adding an adapter, or when asked whether a change is safe.
---

# Safety review

Read-only: report findings and do not fix them unless asked. Do not contact a cluster.

1. Get the diff and read each changed function in full, with its callers.
2. For each question, trace the code and try to build a failing case:

**Ownership**
- Is intent saved before every create?
- Can any path delete without a registry record **and** a matching ownership marker?
- What happens if the name already exists, or the create response is lost?

**Outcomes**
- Can PASS occur with a missing or false assertion?
- Is any delete called confirmed without a separate read?
- Are connection and permission problems kept apart from product failures?

**Recovery**
- If the process dies between any two lines, can `reconcile` finish or honestly say `UNKNOWN`?
- Is any run file read or written outside the lock, or without `atomicio.py`?
- Does an unexpected exception skip other cleanup or the report?

**Secrets**
- Does every new output pass through `sanitize`, with the known secret values when real credentials are in use?
- Can a raw exception, header, URL or profile value reach a file or the terminal?

**Claims**
- Is every fake result tagged `FAKE_ADAPTER` or `LOCAL_STAND_IN`, with the simulation notice?
- Do the docs claim more than the tests prove?

3. Run the full suite. For each new safety check, disable it in a scratch copy and confirm that a test fails.
4. Report findings by severity with file and line, the failing case and the correction. Say what you traced, what you ran, and what is unverified.

If you wrote the change, say so: this check does not replace independent review.
