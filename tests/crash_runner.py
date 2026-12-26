"""Subprocess helper: run the scenario and SIGKILL this process around the Nth file write.

Usage: python -m tests.crash_runner OUTPUT_DIR WRITE_NUMBER before|after
Exits 0, printing the number of writes, when the run finishes first (use write number 0).
"""

import json
import os
import signal
import sys
from pathlib import Path

from aistor_validation import atomicio, engine, evidence, fake_s3, package, registry, reporting
from aistor_validation.config import load_profile

PROFILE = Path(__file__).resolve().parents[1] / "examples/fake-environment.json"
RUN_ID = "crash-run"
CLUSTER_FILE = "fake-cluster.json"


def main() -> int:
    output, target, moment = Path(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
    profile, digest = load_profile(PROFILE)
    adapter = fake_s3.PersistentFakeS3Adapter(output / CLUSTER_FILE, cluster_identity="fake-deployment-a")
    count = 0

    def write_text(path, text):
        nonlocal count
        count += 1
        if count == target and moment == "before":
            os.kill(os.getpid(), signal.SIGKILL)
        atomicio.atomic_write_text(path, text)
        if count == target and moment == "after":
            os.kill(os.getpid(), signal.SIGKILL)

    def write_json(path, document):
        write_text(path, json.dumps(document, indent=2, sort_keys=True) + "\n")

    for module in (engine, evidence, fake_s3, package, registry, reporting):
        module.atomic_write_json = write_json
    reporting.atomic_write_text = write_text
    engine.RunEngine(
        profile=profile, profile_sha256=digest, adapter=adapter, output_root=output, run_id=RUN_ID
    ).run()
    print(count)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
