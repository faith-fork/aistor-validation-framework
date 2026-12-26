"""Command-line entry point for the fake-adapter vertical slice.

Exit codes: 0 clean result, 1 completed but not clean, 2 refused input or conflict,
3 framework error, 130 cancelled or interrupted.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, NoReturn, Sequence

from .config import LABEL_PATTERN, ProfileError, load_profile, profile_content_sha256, read_profile
from .engine import DEFAULT_SETTLE_SECONDS, InvalidRunId, RunConflict, RunEngine, validate_run_id
from .errors import AdapterError
from .evidence import sanitize
from .fake_s3 import PersistentFakeS3Adapter
from .package import PackageError, is_sha256, verify_package
from .reporting import is_clean_pass
from .runner import RunnerRefused, runner_id_sha256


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
    commands.add_parser("runner-id", help="print this host's value for environment.runner_id_sha256")
    export = commands.add_parser("export", help="copy a finished run's evidence elsewhere and verify the copy")
    verify = commands.add_parser("verify", help="check an evidence package against its receipt")
    verify.add_argument("--package", type=Path, required=True, help="directory holding the package")
    verify.add_argument("--manifest-sha256", required=True, help="digest from the export receipt")
    export.add_argument("--run-id", required=True, help="run ID to export")
    export.add_argument("--destination", type=Path, required=True, help="directory outside every tested cluster")
    export.add_argument("--exported-by", required=True, help="operator label for the receipt")
    for command in (run, reconcile, digest, export):
        command.add_argument("--profile", type=Path, required=True, help="non-secret JSON environment profile")
    for command in (run, reconcile, export):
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


class _Output:
    """The only writer of command output. Everything printed is sanitized, including resolved secrets."""

    def __init__(self) -> None:
        self.known_secrets: tuple[str, ...] = ()

    def emit(self, document: dict[str, Any]) -> None:
        print(json.dumps(sanitize(document, self.known_secrets), sort_keys=True))

    def note(self, text: str) -> None:
        print(sanitize(text, self.known_secrets), file=sys.stderr)


def _resolve_known_secrets(profile: dict[str, Any]) -> tuple[str, ...]:
    """Every credential value this run can use. Simulated references have none.

    A real adapter must resolve its credentials here, so output is protected before they are used.
    """
    return ()


@contextmanager
def _cancel_on_signal(engine: RunEngine) -> Iterator[None]:
    """First signal: stop safely and clean up. Second: stop now and leave it to reconcile.

    Includes SIGHUP, so a closed terminal does not leave resources behind. Signals that the parent
    asked to ignore, as nohup does, stay ignored.
    """

    def handle(number: int, frame: Any) -> None:
        if engine.cancel_requested:
            raise KeyboardInterrupt
        engine.request_cancel()

    wanted = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
    previous = {n: signal.signal(n, handle) for n in wanted if signal.getsignal(n) is not signal.SIG_IGN}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    output = _Output()
    try:
        return _dispatch(args, output)
    except ProfileError as exc:
        output.emit({"error": "invalid_environment_profile", "reason": str(exc)})
        return 2
    except (InvalidRunId, RunConflict, RunnerRefused) as exc:
        output.emit({"error": "run_refused", "reason": str(exc)})
        return 2
    except PackageError as exc:
        output.emit({"error": "evidence_package_rejected", "reason": str(exc)})
        return 1
    except KeyboardInterrupt:
        output.emit(
            {"error": "interrupted", "run_id": getattr(args, "run_id", None), "reason": "reconcile the run if one started"}
        )
        return 130
    except Exception as exc:  # message withheld: it may carry unsanitized detail
        output.emit({"error": "framework_error", "run_id": getattr(args, "run_id", None), "type": type(exc).__name__})
        return 3


def _dispatch(args: argparse.Namespace, output: _Output) -> int:
    if args.command == "profile-digest":
        output.emit({"profile_content_sha256": profile_content_sha256(read_profile(args.profile)[0])})
        return 0
    if args.command == "runner-id":
        output.emit({"runner_id_sha256": runner_id_sha256()})
        return 0
    if args.command == "verify":
        if not is_sha256(args.manifest_sha256):
            raise RunConflict("manifest digest must be 64 lowercase hexadecimal characters")
        manifest = verify_package(args.package, args.manifest_sha256)
        output.emit({"verified": True, "run_id": manifest["run_id"], "run_status": manifest["run_status"]})
        return 0

    # Check identifiers before anything is created on disk.
    if args.run_id is not None:
        validate_run_id(args.run_id)
    labels = {"simulated identity": getattr(args, "simulated_identity", None), "exporter": getattr(args, "exported_by", None)}
    profile, profile_sha256 = load_profile(args.profile)
    output.known_secrets = _resolve_known_secrets(profile)
    if args.run_id is not None:
        validate_run_id(args.run_id, output.known_secrets)
    for name, label in labels.items():
        if label is not None and (
            not LABEL_PATTERN.fullmatch(label) or sanitize(label, output.known_secrets) != label
        ):
            raise RunConflict(f"{name} must be a plain label, not credential material")
    target = profile["environment"]["clusters"][0]
    if args.run_id is None:
        args.run_id = uuid.uuid4().hex
        output.note(f"run_id: {args.run_id}")
    try:
        adapter = PersistentFakeS3Adapter(
            args.output_dir / f"fake-cluster.{target['alias']}.json",
            cluster_identity=getattr(args, "simulated_identity", None) or target["expected_identity"],
            must_exist=args.command != "run",
        )
    except AdapterError as exc:
        raise RunConflict(str(exc)) from exc
    engine = RunEngine(
        profile=profile,
        profile_sha256=profile_sha256,
        adapter=adapter,
        output_root=args.output_dir,
        run_id=args.run_id,
        known_secrets=output.known_secrets,
    )
    if args.command == "export":
        package, digest = engine.export(args.destination)
        output.emit(
            {
                "run_id": engine.run_id,
                "manifest_sha256": digest,
                "destination": str(package),
                "exported_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
                "exported_by": args.exported_by,
            }
        )
        return 0
    if args.command == "reconcile":
        cleanup_outcome, errors = engine.reconcile_and_cleanup(args.settle_seconds)
        code = 0 if cleanup_outcome in {"SUCCEEDED", "NOT_REQUIRED", "RETAINED_INTENTIONALLY"} else 1
        extra: dict[str, Any] = {"cleanup_errors": errors}
    else:
        with _cancel_on_signal(engine):
            result = engine.run()
        code = 130 if result["run_status"] == "CANCELLED" else 0 if is_clean_pass(result) else 1
        extra = {}
    output.emit(
        {
            "run_id": engine.run_id,
            "run_status": engine.state["run_status"],
            "execution_target": engine.state["execution_target"],
            "observed_test_outcome": engine.state["observed_test_outcome"],
            "cleanup_outcome": engine.state["cleanup_outcome"],
            "reason": engine.state["reason"],
            "report_json": str(engine.output_dir / "run.json"),
            "report_html": str(engine.output_dir / "report.html"),
            **extra,
        }
    )
    return code
