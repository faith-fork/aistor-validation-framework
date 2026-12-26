"""Command-line entry point for the fake-adapter vertical slice."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .config import ProfileError, load_profile
from .engine import RunConflict, RunEngine
from .fake_s3 import FakeS3Adapter


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run the AIStor framework's fake-adapter vertical slice")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run", help="run S3-OBJ-CRUD-FAKE-001 against the in-memory fake adapter")
    run.add_argument("--profile", type=Path, required=True, help="non-secret JSON environment profile")
    run.add_argument("--output-dir", type=Path, required=True, help="local directory for JSON and HTML evidence")
    run.add_argument("--run-id", help="optional deterministic run ID for isolated local tests")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        profile, profile_sha256 = load_profile(args.profile)
    except ProfileError as exc:
        print(json.dumps({"error": "invalid_environment_profile", "reason": str(exc)}))
        return 2

    target = profile["environment"]["clusters"][0]
    adapter = FakeS3Adapter(cluster_identity=target["expected_identity"])
    engine = RunEngine(
        profile=profile,
        profile_sha256=profile_sha256,
        adapter=adapter,
        output_root=args.output_dir,
        run_id=args.run_id,
    )
    try:
        result = engine.run()
    except RunConflict:
        print(json.dumps({"error": "run_conflict", "reason": "run ID is active or already exists"}))
        return 2
    print(
        json.dumps(
            {
                "run_id": result["run_id"],
                "execution_target": result["execution_target"],
                "observed_test_outcome": result["observed_test_outcome"],
                "cleanup_outcome": result["cleanup_outcome"],
                "report_json": str(engine.output_dir / "run.json"),
                "report_html": str(engine.output_dir / "report.html"),
            },
            sort_keys=True,
        )
    )
    return 0 if result["observed_test_outcome"] == "PASS" and result["cleanup_outcome"] == "SUCCEEDED" else 1
