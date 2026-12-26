"""Command-line entry point for the fake-adapter vertical slice.

Exit codes: 0 clean result, 1 completed but not clean, 2 refused input or conflict,
3 framework error, 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any, NoReturn, Sequence

from .config import LABEL_PATTERN, ProfileError, load_profile, profile_content_sha256, read_profile
from .engine import DEFAULT_SETTLE_SECONDS, InvalidRunId, RunConflict, RunEngine, validate_run_id
from .errors import AdapterError
from .evidence import sanitize
from .fake_s3 import PersistentFakeS3Adapter
from .reporting import is_clean_pass


class _SafeArgumentParser(argparse.ArgumentParser):
    """argparse echoes rejected values, so sanitize its message. Subparsers inherit this class."""

    def error(self, message: str) -> NoReturn:
        super().error(sanitize(message))


def _non_negative(value: str) -> float:
    number = float(value)
    if not 0 <= number < float("inf"):
        raise argparse.ArgumentTypeError("must be zero or greater")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = _SafeArgumentParser(description="Run the AIStor framework's fake-adapter vertical slice")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run S3-OBJ-CRUD-FAKE-001 against a simulated cluster")
    reconcile = commands.add_parser("reconcile", help="finish cleanup for an interrupted or uncleaned run")
    digest = commands.add_parser("profile-digest", help="print the content digest an attestation must contain")
    for command in (run, reconcile, digest):
        command.add_argument("--profile", type=Path, required=True, help="non-secret JSON environment profile")
    for command in (run, reconcile):
        command.add_argument("--output-dir", type=Path, required=True, help="local directory for run evidence")
    run.add_argument("--run-id", help="optional run ID; generated when omitted")
    run.add_argument(
        "--simulated-identity",
        help="identity a newly created fake cluster reports; defaults to the profile's expected identity",
    )
    reconcile.add_argument("--run-id", required=True, help="run ID to reconcile")
    reconcile.add_argument(
        "--settle-seconds",
        type=_non_negative,
        default=DEFAULT_SETTLE_SECONDS,
        help="age after which an unanswered create that is still absent is treated as never applied",
    )
    return parser


def _emit(document: dict[str, Any]) -> None:
    """The only place that writes command output, so everything printed is sanitized."""
    print(json.dumps(sanitize(document), sort_keys=True))


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _dispatch(args)
    except ProfileError as exc:
        _emit({"error": "invalid_environment_profile", "reason": str(exc)})
        return 2
    except (InvalidRunId, RunConflict) as exc:
        _emit({"error": "run_refused", "reason": str(exc)})
        return 2
    except KeyboardInterrupt:
        _emit({"error": "interrupted", "run_id": getattr(args, "run_id", None), "reason": "reconcile the run if one started"})
        return 130
    except Exception as exc:  # message withheld: it may carry unsanitized detail
        _emit({"error": "framework_error", "run_id": getattr(args, "run_id", None), "type": type(exc).__name__})
        return 3


def _dispatch(args: argparse.Namespace) -> int:
    if args.command == "profile-digest":
        _emit({"profile_content_sha256": profile_content_sha256(read_profile(args.profile)[0])})
        return 0

    # Check identifiers before anything is created on disk.
    if args.run_id is not None:
        validate_run_id(args.run_id)
    simulated_identity = getattr(args, "simulated_identity", None)
    if simulated_identity is not None and (
        not LABEL_PATTERN.fullmatch(simulated_identity) or sanitize(simulated_identity) != simulated_identity
    ):
        raise RunConflict("simulated identity must be a plain label, not credential material")
    profile, profile_sha256 = load_profile(args.profile)
    target = profile["environment"]["clusters"][0]
    if args.run_id is None:
        args.run_id = uuid.uuid4().hex
        print(f"run_id: {args.run_id}", file=sys.stderr)
    try:
        adapter = PersistentFakeS3Adapter(
            args.output_dir / f"fake-cluster.{target['alias']}.json",
            cluster_identity=simulated_identity or target["expected_identity"],
            must_exist=args.command == "reconcile",
        )
    except AdapterError as exc:
        raise RunConflict(str(exc)) from exc
    engine = RunEngine(
        profile=profile,
        profile_sha256=profile_sha256,
        adapter=adapter,
        output_root=args.output_dir,
        run_id=args.run_id,
    )
    if args.command == "reconcile":
        cleanup_outcome, errors = engine.reconcile_and_cleanup(args.settle_seconds)
        clean = cleanup_outcome in {"SUCCEEDED", "NOT_REQUIRED", "RETAINED_INTENTIONALLY"}
        extra: dict[str, Any] = {"cleanup_errors": errors}
    else:
        clean = is_clean_pass(engine.run())
        extra = {}
    _emit(
        {
            "run_id": engine.run_id,
            "execution_target": engine.state["execution_target"],
            "observed_test_outcome": engine.state["observed_test_outcome"],
            "cleanup_outcome": engine.state["cleanup_outcome"],
            "reason": engine.state["reason"],
            "report_json": str(engine.output_dir / "run.json"),
            "report_html": str(engine.output_dir / "report.html"),
            **extra,
        }
    )
    return 0 if clean else 1
