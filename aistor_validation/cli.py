"""Command-line entry point. A profile without an endpoint runs against a simulated cluster.

Exit codes: 0 clean result, 1 completed but not clean, 2 refused input or conflict,
3 framework error, 130 cancelled or interrupted.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, NoReturn, Sequence

from . import confirmation
from .compare import CHANGES, write_comparison
from .config import LABEL_PATTERN, ProfileError, load_profile, profile_content_sha256, read_profile
from .credentials import CredentialError, Credentials, load_credentials
from .engine import DEFAULT_SETTLE_SECONDS, RUNNABLE, SCENARIO_ID, InvalidRunId, RunConflict, RunEngine, validate_run_id
from .errors import AdapterError
from .evidence import sanitize
from .fake_s3 import PersistentFakeS3Adapter
from .identity import IdentityControl
from .outage import OutageControl
from .package import PackageError, is_sha256, verify_package
from .reporting import checks_by_hand, is_clean_pass
from .runner import RunnerRefused, runner_id_sha256
from .scenarios import SCENARIOS
from .suite import run_all, validate_summary_id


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
    parser = _SafeArgumentParser(description="Run the AIStor validation framework")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one scenario against the profile's first cluster")
    every = commands.add_parser("run-all", help="run every allowed scenario, each as its own run, and write one summary page")
    check = commands.add_parser("check-target", help="read-only: confirm the cluster's identity and the credential's limits")
    confirm = commands.add_parser("confirm", help="read-only on the clusters: confirm one high-risk run for 60 minutes, as a new private file")
    reconcile = commands.add_parser("reconcile", help="finish cleanup for an interrupted or uncleaned run")
    digest = commands.add_parser("profile-digest", help="print the content digest an attestation must contain")
    commands.add_parser("runner-id", help="print this host's value for environment.runner_id_sha256")
    export = commands.add_parser("export", help="copy a finished run's evidence elsewhere and verify the copy")
    verify = commands.add_parser("verify", help="check an evidence package against its receipt")
    verify.add_argument("--package", type=Path, required=True, help="directory holding the package")
    verify.add_argument("--manifest-sha256", required=True, help="digest from the export receipt")
    against = commands.add_parser("compare", help="compare two run-all summaries, before and after an upgrade; contacts nothing")
    against.add_argument("--before", type=Path, required=True, help="summary directory of the old release")
    against.add_argument("--after", type=Path, required=True, help="summary directory of the new release")
    against.add_argument("--output-dir", type=Path, required=True, help="where to write the comparison")
    export.add_argument("--run-id", required=True, help="run ID to export")
    export.add_argument("--destination", type=Path, required=True, help="directory outside every tested cluster")
    export.add_argument("--exported-by", required=True, help="operator label for the receipt")
    for command in (run, every, reconcile, digest, export, check, confirm):
        command.add_argument("--profile", type=Path, required=True, help="non-secret JSON environment profile")
    for command in (run, every, reconcile, export):
        command.add_argument("--output-dir", type=Path, required=True, help="local directory for run evidence")
    for command in (run, every, reconcile, check, confirm):
        command.add_argument("--real-cluster", metavar="ALIAS", help="required for a real cluster: repeat its alias")
    for command in (run, reconcile, check, confirm):
        command.add_argument("--real-peer", metavar="ALIAS", help="required with a real replication profile: repeat the second cluster's alias")
    run.add_argument("--peer-probe-run", metavar="RUN_ID", help="passing ownership probe on the second cluster of a replication profile")
    every.add_argument("--summary-id", help="optional name of the summary and start of each run ID; generated when omitted")
    run.add_argument("--scenario", choices=sorted(RUNNABLE), default=SCENARIO_ID)
    run.add_argument("--probe-run", metavar="RUN_ID", help="passing ownership probe on this cluster; needed for other real scenarios")
    run.add_argument("--confirmation", type=Path, metavar="FILE", help="file from the confirm command; needed for a high-risk test on real clusters")
    confirm.add_argument("--output-dir", type=Path, required=True, help="the directory that the run will use")
    confirm.add_argument("--scenario", choices=sorted(name for name in RUNNABLE if SCENARIOS[name].risk), required=True)
    confirm.add_argument("--run-id", required=True, help="new ID, which the run must then use")
    confirm.add_argument("--confirmed-by", required=True, help="label of the person who accepts the risk")
    confirm.add_argument("--confirmation", type=Path, metavar="FILE", required=True, help="file to create")
    run.add_argument("--outage-control", type=Path, metavar="DIR", help="directory of tools/replication_outage.py; needed for a test with an outage")
    run.add_argument("--identity-control", type=Path, metavar="DIR", help="directory of tools/identity_changes.py; needed for a test that changes users")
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


def _resolve_credentials(profile: dict[str, Any]) -> Credentials | None:
    """The credential of the first cluster, or None for a simulated one, which has none."""
    cluster = profile["environment"]["clusters"][0]
    return load_credentials(cluster["credentials"]["tenant"]) if "endpoint" in cluster else None


def _resolve_peer(profile: dict[str, Any], runner: Credentials | None) -> Credentials | None:
    """The credential of the second cluster of a replication profile."""
    if "replication" not in profile["environment"]:
        return None
    peer = load_credentials(profile["environment"]["clusters"][1]["credentials"]["tenant"])
    if runner is None or peer.secret_key == runner.secret_key:
        raise CredentialError("each cluster needs its own secret")
    return peer


def _resolve_tenants(profile: dict[str, Any], runner: Credentials | None, needed: bool) -> dict[str, Credentials]:
    """``needed`` is False for reconcile and export: only the cleanup of access keys needs them, and the rest must not wait for these files."""
    users = profile["environment"]["clusters"][0].get("tenant_users", {})
    if not needed:
        found = {}
        for name, reference in users.items():
            with suppress(CredentialError):  # what can be read still helps to redact
                found[name] = load_credentials(reference)
        return found
    tenants = {name: load_credentials(reference) for name, reference in users.items()}
    everyone = [runner, *tenants.values()] if tenants else []
    if len({c.access_key for c in everyone}) != len(everyone) or len({c.secret_key for c in everyone}) != len(everyone):
        raise CredentialError("each tenant user needs its own access key and secret")
    return tenants


def _resolve_known_secrets(credentials: Credentials | None, tenants: dict[str, Credentials], peer: Credentials | None = None) -> tuple[str, ...]:
    """Every value that output must hide."""
    return tuple(value for owner in (credentials, peer, *tenants.values()) if owner for value in owner.secret_values())


def _connect_tenants(
    args: argparse.Namespace, profile: dict[str, Any], tenants: dict[str, Credentials]
) -> dict[str, Any]:
    return {name: _connect(args, profile, credentials) for name, credentials in tenants.items()}


def _connect(args: argparse.Namespace, profile: dict[str, Any], credentials: Credentials | None, cluster_index: int = 0) -> Any:
    """Build the adapter. Sends nothing."""
    cluster, limits = profile["environment"]["clusters"][cluster_index], profile["environment"]["limits"]
    simulated_identity = getattr(args, "simulated_identity", None)
    if credentials is None:
        if args.command in ("check-target", "confirm"):
            raise RunConflict("this profile describes a simulated cluster; there is nothing to check or confirm")
        try:
            return PersistentFakeS3Adapter(
                args.output_dir / f"fake-cluster.{cluster['alias']}.json",
                cluster_identity=simulated_identity or cluster["expected_identity"],
                must_exist=args.command not in ("run", "run-all"),
            )
        except AdapterError as exc:
            raise RunConflict(str(exc)) from exc
    if simulated_identity is not None:
        raise RunConflict("--simulated-identity is only for a simulated cluster")
    from .s3_adapter import S3Adapter  # so that a simulation does not need boto3

    try:
        return S3Adapter(
            endpoint=cluster["endpoint"],
            credentials=credentials,
            ca_bundle=cluster.get("ca_bundle"),
            request_timeout_seconds=limits["request_timeout_seconds"],
            max_object_size_bytes=limits["max_object_size_bytes"],
        )
    except OSError as exc:
        raise RunConflict("the certificate bundle cannot be read") from exc
    except ValueError as exc:
        raise RunConflict(str(exc)) from exc


class _Sequence:
    """Remembers a cancel for all of run-all, whichever test is running or finishing."""

    def __init__(self) -> None:
        self.cancel_requested = False
        self.engine: RunEngine | None = None

    def request_cancel(self) -> None:
        self.cancel_requested = True
        if self.engine:
            self.engine.request_cancel()

    def execute(self, engine: RunEngine) -> dict[str, Any]:
        self.engine = engine
        if self.cancel_requested:  # it came just before the line above
            engine.request_cancel()
        return engine.run()


@contextmanager
def _cancel_on_signal(target: RunEngine | _Sequence) -> Iterator[None]:
    """First signal: stop safely and clean up. Second: stop now and leave it to reconcile.

    Includes SIGHUP, so a closed terminal does not leave resources behind. Signals that the parent
    asked to ignore, as nohup does, stay ignored.
    """

    def handle(number: int, frame: Any) -> None:
        if target.cancel_requested:
            raise KeyboardInterrupt
        target.request_cancel()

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
    except (CredentialError, InvalidRunId, RunConflict, RunnerRefused, confirmation.ConfirmationError) as exc:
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

    if args.command == "compare":
        document, directory = write_comparison(args.before, args.after, args.output_dir)
        output.emit(
            {
                "verdict": document["verdict"],
                "execution_target": document["after"]["execution_target"],
                "notice": document["notice"],
                "not_comparable_because": document["not_comparable_because"],
                "blocking_tests": [t["scenario_id"] for t in document["tests"] if CHANGES[t["change"]][1] == "BLOCKED"],
                "comparison_html": str(directory / "comparison.html"),
            }
        )
        return 0 if document["verdict"] == "NO_REGRESSION" else 1

    # Check identifiers before anything is created on disk.
    if getattr(args, "run_id", None) is not None:
        validate_run_id(args.run_id)
    labels = {"simulated identity": getattr(args, "simulated_identity", None), "exporter": getattr(args, "exported_by", None),
              "confirmer": getattr(args, "confirmed_by", None),
              "real cluster": getattr(args, "real_cluster", None), "second real cluster": getattr(args, "real_peer", None)}
    profile, profile_sha256 = load_profile(args.profile)
    credentials = _resolve_credentials(profile)
    tenants = _resolve_tenants(profile, credentials, needed=args.command in ("run", "run-all", "check-target"))
    peer = _resolve_peer(profile, credentials)
    output.known_secrets = _resolve_known_secrets(credentials, tenants, peer)  # before anything else is printed
    if getattr(args, "run_id", None) is not None:
        validate_run_id(args.run_id, output.known_secrets)
    for name, label in labels.items():
        if label is not None and (
            not LABEL_PATTERN.fullmatch(label) or sanitize(label, output.known_secrets) != label
        ):
            raise RunConflict(f"{name} must be a plain label, not credential material")
    if args.command == "run-all" and peer:
        raise RunConflict("run-all needs a profile with one cluster")
    if args.command == "run-all":
        return _run_all(args, output, profile, profile_sha256, credentials, tenants)
    confirmed = confirmation.read(args.confirmation) if args.command == "run" and args.confirmation else None
    adapter = _connect(args, profile, credentials)
    if args.command == "run" and args.run_id is None:
        args.run_id = uuid.uuid4().hex
        output.note(f"run_id: {args.run_id}")
    engine = RunEngine(
        profile=profile,
        profile_sha256=profile_sha256,
        adapter=adapter,
        tenants=_connect_tenants(args, profile, tenants),
        output_root=getattr(args, "output_dir", None) or ".",
        run_id=getattr(args, "run_id", None),
        known_secrets=output.known_secrets,
        scenario_id=getattr(args, "scenario", SCENARIO_ID),
        real_cluster=getattr(args, "real_cluster", None),
        probe_run=getattr(args, "probe_run", None),
        peer=_connect(args, profile, peer, 1) if peer else None,
        real_peer=getattr(args, "real_peer", None),
        peer_probe_run=getattr(args, "peer_probe_run", None),
        confirmed=confirmed,
        outage=OutageControl(args.outage_control) if getattr(args, "outage_control", None) else None,
        identity=IdentityControl(args.identity_control) if getattr(args, "identity_control", None) else None,
    )
    if args.command == "confirm":
        document = engine.confirm(args.confirmed_by)
        confirmation.write(args.confirmation, document)
        output.emit({**document, "valid_minutes": confirmation.VALID_SECONDS // 60, "confirmation": str(args.confirmation)})
        return 0
    if args.command == "check-target":
        facts = engine.check_target()
        output.emit(facts)
        return 0 if facts["identity_matches"] and facts.get("peer", facts)["identity_matches"] else 1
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
        try:
            with _cancel_on_signal(engine):
                result = engine.run()
        finally:
            output.known_secrets = engine.known_secrets  # a test can make new logins
        code = 130 if result["run_status"] == "CANCELLED" else 0 if is_clean_pass(result) else 1
        extra = {key: result[key] for key in ("replication_recovery",) if key in result}
        if by_hand := checks_by_hand(result):
            extra["check_now"] = by_hand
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


def _run_all(
    args: argparse.Namespace, output: _Output, profile: dict[str, Any], profile_sha256: str, credentials: Credentials | None,
    tenants: dict[str, Credentials],
) -> int:
    summary_id = validate_summary_id(args.summary_id or uuid.uuid4().hex, output.known_secrets)
    output.note(f"summary_id: {summary_id}")

    def make_engine(scenario_id: str, run_id: str, probe_run: str) -> RunEngine:
        args.run_id = run_id  # named in the message if this run is interrupted
        return RunEngine(
            profile=profile,
            profile_sha256=profile_sha256,
            adapter=_connect(args, profile, credentials),
            tenants=_connect_tenants(args, profile, tenants),
            output_root=args.output_dir,
            run_id=run_id,
            known_secrets=output.known_secrets,
            scenario_id=scenario_id,
            real_cluster=args.real_cluster,
            probe_run=probe_run,
        )

    sequence = _Sequence()
    with _cancel_on_signal(sequence):
        summary = run_all(
            summary_id=summary_id, output_root=args.output_dir, simulated=credentials is None, make_engine=make_engine,
            execute=sequence.execute, cancelled=lambda: sequence.cancel_requested, note=output.note,
            known_secrets=output.known_secrets,
        )
    output.emit(
        {
            "summary_id": summary_id,
            "all_passed": summary["all_passed"],
            "passed": sum(run["clean_pass"] for run in summary["runs"]),
            "ran": len(summary["runs"]),
            "not_run": len(summary["not_run"]),
            "stopped_because": summary["stopped_because"],
            "summary_html": str(args.output_dir / summary_id / "summary.html"),
        }
    )
    if sequence.cancel_requested:
        return 130
    return 0 if summary["all_passed"] else 1
