"""Run lifecycle, cleanup and recovery, and the gate in front of real clusters."""

from __future__ import annotations

import fcntl
import hashlib
import itertools
import json
import os
import re
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from . import __version__, confirmation
from .atomicio import atomic_write_json, content_sha256, durable_unlink, fsync_directory, remove_stale_temporaries
from .config import profile_content_sha256, validate_profile
from .errors import AdapterError, AssertionMismatch, BucketNotEmpty, BucketVersioned, LoginMissing, NotOffered, ProductError, ResourceAlreadyExists
from .evidence import EvidenceError, EvidenceRecorder, sanitize
from .fake_s3 import FakeS3Adapter
from .package import LOCK_FILE, MANIFEST, PackageError, export_package, file_sha256, verify_package, write_manifest
from .identity import IdentityControl
from .outage import OutageControl
from .registry import CLEANUP_ACTIONS, OwnershipViolation, ResourceRegistry, new_ownership_marker, resource_prefix
from .reporting import build_report, is_clean_pass, write_reports
from .runner import REAL_TARGET, SIMULATED_TARGETS, RunnerRefused, cluster_locks, lock_directory, verify_runner
from .scenarios import PROBE_ID, SCENARIO_ID, SCENARIOS
from . import replication

if TYPE_CHECKING:
    from .credentials import Credentials
    from .s3_adapter import S3Adapter


CATALOGUE_REVISION = "2026-12-29.5"
SUPPORT_STATUS = "UNKNOWN"
RUNNABLE = {name for name, scenario in SCENARIOS.items() if scenario.steps}
OWNERSHIP_RULE = {"tag_set_after_create_is_stored", "repeated_create_conflicts"}
# How long an unanswered create may still take effect on the server.
DEFAULT_SETTLE_SECONDS = 300
LOGIN_MARGIN_SECONDS = 120  # a login asked for now may be made a little later, and clocks differ

OUTCOME_BY_CATEGORY = {
    "product": ("FAIL", "product_error"),
    "conflict": ("INCONCLUSIVE", "resource_name_conflict"),
    "authorization": ("INCONCLUSIVE", "authorization_failure"),
    "connectivity": ("INCONCLUSIVE", "connectivity_failure"),
    "versioned": ("INCONCLUSIVE", "bucket_is_versioned"),
    "capacity": ("INCONCLUSIVE", "storage_full"),
    "setup": ("INCONCLUSIVE", "replication_setup_not_as_approved"),
    "outage": ("INCONCLUSIVE", "outage_not_as_planned"),
    "identity": ("INCONCLUSIVE", "identity_changes_not_as_planned"),
    "control": ("INCONCLUSIVE", "unrelated_user_was_refused_too"),
    "others": ("INCONCLUSIVE", "other_users_changed_or_not_compared"),
    "ignored": ("INCONCLUSIVE", "cluster_ignored_the_other_user"),
    "clocks": ("INCONCLUSIVE", "clocks_differ"),
}
SETTLED_CLEANUP = {"SUCCEEDED", "NOT_REQUIRED", "RETAINED_INTENTIONALLY"}
STATE_VERSION = 1


class RunConflict(RuntimeError):
    """The run ID is active, already used, or cannot be safely reconciled."""


class InvalidRunId(ValueError):
    """The run ID is not a safe directory name."""


class RunCancelled(Exception):
    """The operator asked to stop; raised only between operations."""


def validate_run_id(run_id: str, known_secrets: tuple[str, ...] = ()) -> str:
    """Accept only a safe directory name that does not look like credential material."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id):
        raise InvalidRunId("run ID must be 1-64 letters, digits, underscores or hyphens")
    if sanitize(run_id, known_secrets) != run_id:
        raise InvalidRunId("run ID looks like credential material")
    if resource_prefix(run_id, "0" * 16).startswith("avf-repl-"):
        raise InvalidRunId("a run ID must not start with repl, because its buckets would look like the fixed replication buckets")
    return run_id


def _open_private(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)


def _code_digest() -> str:
    """Of this package's source, so that two runs show whether the same code made them."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        content = path.read_bytes()
        digest.update(f"{path.name} {len(content)}\n".encode() + content)
    return digest.hexdigest()[:12]


FRAMEWORK_VERSION = f"{__version__}+{_code_digest()}"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _utc_in(seconds: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _by(user: str | None) -> dict[str, str]:
    """For the record of a request: who sent it, if not the runner's own user."""
    return {"user": user} if user else {}


class RunEngine:
    """Construction touches no files. All persisted state is read under the run lock."""

    def __init__(
        self,
        *,
        profile: dict[str, Any],
        profile_sha256: str,
        adapter: FakeS3Adapter | S3Adapter,
        output_root: str | Path,
        run_id: str | None = None,
        known_secrets: tuple[str, ...] = (),
        scenario_id: str = SCENARIO_ID,
        real_cluster: str | None = None,
        probe_run: str | None = None,
        tenants: dict[str, S3Adapter] | None = None,
        peer: S3Adapter | None = None,
        real_peer: str | None = None,
        peer_probe_run: str | None = None,
        confirmed: dict[str, Any] | None = None,
        outage: OutageControl | None = None,
        identity: IdentityControl | None = None,
    ):
        """``real_cluster`` is the operator's explicit choice; it must repeat a real cluster's alias.

        ``probe_run`` names an earlier probe run in the same output directory (ADR-0007).
        ``tenants`` are connections as other users. They never clean up or look at ownership.
        ``peer`` is the profile's second cluster, for replication. ``real_peer`` and ``peer_probe_run`` are the same for it as
        the two above. Such a run holds the locks of both clusters.
        ``confirmed`` is the content of the confirmation file that a high-risk test needs on real clusters.
        ``outage`` reaches the tool that interrupts the replication, for the tests that need it, and ``identity`` the one
        that changes users, groups and policies.
        """
        validate_profile(profile)
        target = getattr(adapter, "execution_target", None)
        if target not in SIMULATED_TARGETS | {REAL_TARGET} or scenario_id not in RUNNABLE:
            raise ValueError("unknown target or scenario")
        if target != "FAKE_ADAPTER":
            limits = profile["environment"]["limits"]
            for each in (adapter, *([peer] if peer else ()), *(tenants or {}).values()):
                if any(getattr(each, name) != limits[name] for name in ("request_timeout_seconds", "max_object_size_bytes")):
                    raise ValueError("the adapter must use the profile's limits")
                if not set(each.secret_values()) <= set(known_secrets):
                    raise ValueError("the adapter's credentials must be registered for redaction")
        self.run_id = uuid.uuid4().hex if run_id is None else validate_run_id(run_id, known_secrets)
        self.profile = profile
        self.profile_sha256 = profile_sha256
        self.adapter = adapter
        self.tenants = tenants or {}
        self.known_secrets = known_secrets
        self.scenario_id = scenario_id
        self.scenario = SCENARIOS[scenario_id]
        self.real_cluster = real_cluster
        self.probe_run = None if probe_run is None else validate_run_id(probe_run, known_secrets)
        self.cluster = profile["environment"]["clusters"][0]
        self.peer = peer
        if (peer is not None) != ("replication" in profile["environment"]):
            raise ValueError("a profile with replication needs both adapters, and no other profile may have two")
        if peer is not None and peer.execution_target != target:
            raise ValueError("both clusters must be real, or both simulated")
        self.peer_cluster = profile["environment"]["clusters"][1] if peer else None
        self.real_peer = real_peer
        self.peer_probe_run = None if peer_probe_run is None else validate_run_id(peer_probe_run, known_secrets)
        self.confirmed = confirmed
        self.outage = outage
        self.identity = identity
        self.limits = profile["environment"]["limits"]
        self.adapter.request_timeout_seconds = self.limits["request_timeout_seconds"]
        self.output_dir = Path(output_root) / self.run_id
        self.state_path = self.output_dir / "run-state.json"
        self.registry = ResourceRegistry(
            self.output_dir / "registry.json",
            self.run_id,
            execution_target=adapter.execution_target,
            known_secrets=known_secrets,
        )
        self.evidence = EvidenceRecorder(
            known_secrets,
            self.output_dir / "evidence.json",
            run_id=self.run_id,
            execution_target=adapter.execution_target,
        )
        self.state: dict[str, Any] = {}
        self.cancel_requested = False
        self._scenario_running = False

    # -- running -----------------------------------------------------------------

    def request_cancel(self) -> None:
        """Stop at the next safe boundary, then clean up. Safe to call from a signal handler."""
        self.cancel_requested = True

    @contextmanager
    def on_peer(self) -> Iterator[None]:
        """Send everything inside to the second cluster, and record it as that cluster's."""
        if self.peer is None:
            raise ValueError("this run has only one cluster")
        own = self.adapter, self.cluster
        if own[0] is self.peer:
            raise ValueError("already on the second cluster")
        self.adapter, self.cluster = self.peer, self.peer_cluster
        try:
            yield
        finally:
            self.adapter, self.cluster = own

    def _checkpoint(self) -> None:
        if self._scenario_running and self.cancel_requested:
            raise RunCancelled

    def _require_real_target_gate(self) -> None:
        """A real cluster needs an attested profile and the operator naming it for this command."""
        if self.adapter.execution_target != REAL_TARGET:
            if self.real_cluster is not None or self.real_peer is not None:
                raise RunConflict("this profile does not describe a real cluster")
            return
        if self.profile["environment"].get("environment_disposition") != "DISPOSABLE":
            raise RunConflict("a real cluster needs a DISPOSABLE profile with its attestation")
        if self.real_cluster != self.cluster["alias"]:
            raise RunConflict("name the real cluster with --real-cluster and the profile's alias for it")
        if self.real_peer != (self.peer_cluster["alias"] if self.peer else None):
            raise RunConflict("name the second real cluster with --real-peer and the profile's alias for it, only if there is one")

    def check_target(self) -> dict[str, Any]:
        """Read-only: ask the target who it is. Writes nothing, here or there."""
        self._require_real_target_gate()
        try:
            verify_runner(self.profile, self.adapter.execution_target)
            self.adapter.check_target()
            if self.peer:
                self.peer.check_target()
        except RunnerRefused as exc:
            raise RunConflict(str(exc)) from exc
        except AdapterError as exc:
            raise RunConflict(f"the target could not be confirmed: {exc.code}") from exc
        facts = self._target_facts()
        if self.peer:
            with self.on_peer():
                facts["peer"] = self._target_facts()
        return facts

    def _target_facts(self) -> dict[str, Any]:
        return {
            "identity_matches": self.adapter.cluster_identity == self.cluster["expected_identity"],
            "observed_cluster_identity": self.adapter.cluster_identity,
            "aistor_version": self.adapter.aistor_version,
            "server_count": self.adapter.server_count,
        }

    @contextmanager
    def _exclusive_cluster(self) -> Iterator[None]:
        """Permitted host, and no other run on this cluster."""
        target = self.adapter.execution_target
        self._require_real_target_gate()
        try:
            verify_runner(self.profile, target)
            identities = [cluster["expected_identity"] for cluster in (self.cluster, self.peer_cluster) if cluster]
            with cluster_locks(identities, lock_directory(target, self.output_dir.parent)):
                yield
        except RunnerRefused as exc:
            raise RunConflict(str(exc)) from exc

    def _refuse_if_not_allowed(self) -> None:
        if self.adapter.execution_target == REAL_TARGET and not self.scenario.on_real_cluster:
            raise RunConflict("this scenario may not run against a real cluster yet")
        if self.adapter.execution_target == "FAKE_ADAPTER" and not self.scenario.in_fake:
            raise RunConflict("the simulated cluster does not support this scenario")
        if self.scenario.two_clusters and self.peer is None:
            raise RunConflict("this scenario needs a profile with two clusters and a replication entry")

    def _needs_confirmation(self) -> bool:
        return self.adapter.execution_target == REAL_TARGET and self.scenario.risk is not None

    def _what_is_confirmed(self) -> dict[str, Any]:
        """Everything a confirmation must name, except who and when. The releases are known only after the clusters were asked."""
        both = [(self.cluster, self.adapter), *([(self.peer_cluster, self.peer)] if self.peer else [])]
        return {
            "schema_version": 1, "run_id": self.run_id, "catalogue_revision": CATALOGUE_REVISION,
            "profile_content_sha256": profile_content_sha256(self.profile),
            # Used run IDs are known only within one output directory.
            "output_root_sha256": hashlib.sha256(os.fsencode(self.output_dir.parent.resolve())).hexdigest(),
            "clusters": [{"cluster_identity": c["expected_identity"], "aistor_version": a.aistor_version} for c, a in both],
            "scenarios": [{"scenario_id": self.scenario_id, "risk": self.scenario.risk}],
        }

    def confirm(self, confirmed_by: str) -> dict[str, Any]:
        """The content of a confirmation, made from what the clusters say now. Changes nothing, here or there."""
        self._refuse_if_not_allowed()
        if not self._needs_confirmation():
            raise RunConflict("only a high-risk test on real clusters needs a confirmation")
        if self.output_dir.exists():
            raise RunConflict("run ID was already used; choose a new one")
        if self.scenario.largest_object > self.limits["max_object_size_bytes"]:
            raise RunConflict("the test needs a larger max_object_size_bytes in the profile")
        facts = self.check_target()
        if not all(each["identity_matches"] for each in (facts, facts.get("peer", facts))):
            raise RunConflict("a cluster is not the expected one")
        if facts.get("peer", facts)["aistor_version"] != facts["aistor_version"]:
            raise RunConflict("the clusters run different releases")
        document = {**self._what_is_confirmed(), "confirmed_by": confirmed_by, "confirmed_at_utc": utc_now()}
        if any(cluster["aistor_version"] in (None, "MIXED") for cluster in document["clusters"]):
            raise RunConflict("the release of a cluster is unknown, or its servers run different ones")
        return document

    def run(self) -> dict[str, Any]:
        self._refuse_if_not_allowed()
        if self._needs_confirmation():
            if self.confirmed is None:
                raise RunConflict("this scenario is high-risk: confirm it with the confirm command and name the file with --confirmation")
            try:
                confirmation.check(self.confirmed, self._what_is_confirmed(), versions_known=False)
            except confirmation.ConfirmationError as exc:
                raise RunConflict(str(exc)) from exc
            if sanitize(self.confirmed, self.known_secrets) != self.confirmed:
                raise RunConflict("the confirmation contains credential material")
        elif self.confirmed is not None:
            raise RunConflict("a confirmation is only for a high-risk test on real clusters")
        if self.scenario.outage != (self.outage is not None):
            raise RunConflict("name the directory of tools/replication_outage.py with --outage-control, only for a test with an outage")
        if self.outage and not self.outage.is_ready():
            raise RunConflict("start tools/replication_outage.py first; its directory must be private and unused")
        if self.scenario.identity != (self.identity is not None):
            raise RunConflict("name the directory of tools/identity_changes.py with --identity-control, only for a test that needs it")
        if self.identity and not self.identity.is_ready():
            raise RunConflict("start tools/identity_changes.py first; its directory must be private and unused")
        if self.peer and self._needs_probe() and self.peer_probe_run is None:
            raise RunConflict(f"name a passing {PROBE_ID} run on the second cluster with --peer-probe-run first")
        if self._needs_probe() and self.probe_run is None:
            raise RunConflict(f"name a passing {PROBE_ID} run with --probe-run first")
        with self._exclusive_cluster(), self._exclusive_run_lock(create=True):
            return self._run_locked()

    def _run_locked(self) -> dict[str, Any]:
        environment = self.profile["environment"]
        expected_identity = self.cluster["expected_identity"]
        marker = new_ownership_marker()
        self.state = {
            "schema_version": STATE_VERSION,
            "run_id": self.run_id,
            "run_status": None,  # stays empty until the run ends
            "attempt": 1,
            "framework_version": FRAMEWORK_VERSION,
            "scenario_id": self.scenario_id,
            "catalogue_revision": CATALOGUE_REVISION,
            "execution_target": self.adapter.execution_target,
            "environment_name": environment["name"],
            "environment_profile_revision": environment["profile_revision"],
            "environment_profile_sha256": self.profile_sha256,
            "environment_disposition": environment.get("environment_disposition", "PRESERVATION_REQUIRED"),
            "cluster_alias": self.cluster["alias"],
            "expected_cluster_identity": expected_identity,
            "observed_cluster_identity": None,
            "cluster_identity_preflight": "NOT_RUN",
            "aistor_version": None,
            "server_count": None,
            "permission_preflight": "NOT_RUN",
            "required_permissions": sorted(self.adapter.REQUIRED_PERMISSIONS | self.scenario.permissions),
            "test_identity_alias": self.profile["test_identity_alias"],
            "documented_support_status": SUPPORT_STATUS,
            "observed_test_outcome": "INCONCLUSIVE",
            "cleanup_outcome": "NOT_REQUIRED",
            "cleanup_errors": [],
            "evidence_status": "COMPLETE",
            "reason": "execution_in_progress",
            "assertions": [],
            "ownership_marker": marker,
            "missing_permissions": [],
            "reconciliations": [],
            "previous_manifest_sha256": None,
            "scenario_started_at_utc": None,
            "started_at_utc": utc_now(),
            "stage": "PREPARING",
        }
        self._persist_state()

        try:
            self.adapter.check_target()
            missing = self.adapter.missing_permissions()
            if self.peer:
                self.peer.check_target()
        except AdapterError as exc:
            broad = exc.code == "CredentialNotLimited"
            return self._finish(run_status="ABORTED", reason="credential_not_limited" if broad else "target_check_failed")
        identity_matches = self.adapter.cluster_identity == expected_identity
        simulated = self.adapter.execution_target in SIMULATED_TARGETS
        self.state.update(
            observed_cluster_identity=self.adapter.cluster_identity,
            cluster_identity_preflight=(
                "FAILED" if not identity_matches else "PASSED_FAKE_SIMULATION" if simulated else "PASSED"
            ),
            aistor_version=self.adapter.aistor_version,
            server_count=self.adapter.server_count,
        )
        if not identity_matches:
            return self._finish(run_status="ABORTED", reason="cluster_identity_mismatch")
        if self.peer:
            with self.on_peer():
                self.state["peer"] = {"alias": self.cluster["alias"], "expected_identity": self.cluster["expected_identity"],
                                      **self._target_facts()}
            if not self.state["peer"]["identity_matches"]:
                return self._finish(run_status="ABORTED", reason="cluster_identity_mismatch")
            if self.scenario.two_clusters and (
                self.peer.aistor_version != self.adapter.aistor_version or self.adapter.aistor_version in (None, "MIXED")
            ):  # AIStor supports replication only between equal releases
                return self._finish(run_status="ABORTED", reason="clusters_run_different_releases")
            if self._needs_probe():
                with self.on_peer():
                    digest = self._passing_probe_digest(self.peer_probe_run)
                if digest is None:
                    return self._finish(run_status="ABORTED", reason="ownership_probe_not_passed_here")
                self.state["peer_ownership_probe"] = {"run_id": self.peer_probe_run, "manifest_sha256": digest}
        if self._needs_probe():
            digest = self._passing_probe_digest(self.probe_run)
            if digest is None:
                return self._finish(run_status="ABORTED", reason="ownership_probe_not_passed_here")
            self.state["ownership_probe"] = {"run_id": self.probe_run, "manifest_sha256": digest}
        if missing:
            return self._finish(
                run_status="COMPLETED",
                observed_test_outcome="SKIPPED",
                permission_preflight="FAILED",
                reason="insufficient_test_permissions",
                missing_permissions=sorted(missing),
            )
        if self.scenario.largest_object > self.limits["max_object_size_bytes"]:
            return self._finish(
                run_status="COMPLETED", observed_test_outcome="SKIPPED", reason="payload_exceeds_max_object_size"
            )
        if self.scenario.users:
            if not set(self.scenario.users) <= set(self.tenants):
                return self._finish(run_status="COMPLETED", observed_test_outcome="SKIPPED", reason="tenant_users_not_in_profile")
            try:
                for user in self.scenario.users:
                    self.tenants[user].check_tenant(user)
            except AdapterError as exc:
                wrong = exc.code == "CredentialNotLimited"
                return self._finish(run_status="ABORTED", reason="tenant_credential_not_as_expected" if wrong else "target_check_failed")
        if self.cancel_requested:
            return self._finish(run_status="CANCELLED", observed_test_outcome="SKIPPED", reason="run_cancelled")

        if self._needs_confirmation():  # as late as possible, because it can expire
            try:
                confirmation.check(self.confirmed or {}, self._what_is_confirmed(), versions_known=True)
            except confirmation.ConfirmationError:
                return self._finish(run_status="COMPLETED", observed_test_outcome="SKIPPED", reason="confirmation_not_valid")
            atomic_write_json(self.output_dir / confirmation.FILE_NAME, self.confirmed)
            self.state["high_risk_confirmation"] = {key: self.confirmed[key] for key in ("confirmed_by", "confirmed_at_utc")}

        # Both must exist before RUNNING, so their later absence is detectable.
        self.registry.initialize(marker)
        self.evidence.initialize()
        self._persist_state(
            # None: S3 cannot list its own permissions, so a denial shows up as a scenario result.
            permission_preflight="NOT_RUN" if missing is None else "PASSED_FAKE_SIMULATION",
            cleanup_outcome="UNKNOWN",
            scenario_started_at_utc=utc_now(),
            stage="RUNNING",
        )

        self._scenario_running = True
        try:
            outcome, reason = self._execute_scenario()
        finally:
            self._scenario_running = False  # cleanup is never cancelled by the first request
        run_status = "CANCELLED" if reason == "run_cancelled" else "COMPLETED"
        self._persist_state(observed_test_outcome=outcome, reason=reason, stage="CLEANUP_PENDING")
        cleanup_outcome, errors = self._cleanup(DEFAULT_SETTLE_SECONDS)
        return self._finish(run_status=run_status, cleanup_outcome=cleanup_outcome, cleanup_errors=errors)

    def _needs_probe(self) -> bool:
        return self.adapter.execution_target == REAL_TARGET and self.scenario_id != PROBE_ID

    def _passing_probe_digest(self, probe_run: str | None) -> str | None:
        """The named run's manifest digest, if it proved bucket ownership on this very cluster and release.

        Any doubt is a no. This detects mistakes and damage, not forgery by someone who can write here.
        """
        directory = self.output_dir.parent / str(probe_run)
        try:
            # Not the run's own lock helper: this must neither create a file there nor wait.
            descriptor = os.open(directory / LOCK_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(descriptor, "rb"):
                fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
                digest = file_sha256(directory / MANIFEST)
                verify_package(directory, digest)
                report = json.loads((directory / "run.json").read_text(encoding="utf-8"))
            run, scenario, cluster = report["run"], report["scenarios"][0], report["clusters"][0]
            passed = (
                is_clean_pass({**run, **scenario})
                and run["run_id"] == probe_run
                and scenario["scenario_id"] == PROBE_ID
                and [a["name"] for a in scenario["assertions"]] == [check.name for check in SCENARIOS[PROBE_ID].checks]
                and run["execution_target"] == REAL_TARGET
                and cluster["observed_identity"] == self.adapter.cluster_identity
                and cluster["aistor_version"] == self.adapter.aistor_version
                and self.adapter.aistor_version not in (None, "MIXED")
            )
            return digest if passed else None
        except (PackageError, OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            return None

    def _execute_scenario(self) -> tuple[str, str]:
        try:
            self._record_policy("user", "test user", "ReadUserPolicy", lambda: self.adapter.read_own_policy())
            if self.peer:
                with self.on_peer():
                    self._record_policy("user", f"avf-runner on {self.cluster['alias']}", "ReadUserPolicy", self.adapter.read_own_policy)
            for user in self.scenario.users:
                self._record_policy("user", f"avf-{user}", "ReadUserPolicy", self.tenants[user].read_own_policy, user=user)
            self.scenario.steps(self)
        except AssertionMismatch as exc:
            # The first says "our ownership rule does not work here", not "the product is wrong".
            return "FAIL", "ownership_rule_not_supported" if str(exc) in OWNERSHIP_RULE else "assertion_failed"
        except RunCancelled:
            return "INCONCLUSIVE", "run_cancelled"
        except NotOffered as exc:
            return "SKIPPED", str(exc)
        except Exception as exc:  # interruptions are BaseException and deliberately escape
            category = getattr(exc, "category", "framework")
            wrong = any(not a["passed"] and a["name"] not in OWNERSHIP_RULE for a in self.state["assertions"])
            outcome, reason = OUTCOME_BY_CATEGORY.get(category, ("ERROR", "framework_or_adapter_error"))
            self._evidence("ScenarioError", self.scenario_id, "ERROR", error_type=type(exc).__name__, category=category)
            # A wrong answer seen earlier stays a wrong answer, whatever went wrong afterwards.
            return ("FAIL", "assertion_failed") if wrong else (outcome, reason)
        assertions = self.state["assertions"]
        if [a["name"] for a in assertions] != [check.name for check in self.scenario.checks]:
            return "ERROR", "required_assertions_incomplete"
        if not all(a["passed"] is True for a in assertions):  # some checks do not stop the scenario
            return "FAIL", "assertion_failed"
        simulated = self.adapter.execution_target in SIMULATED_TARGETS
        return "PASS", "scenario_assertions_passed" + ("_in_simulation_only" if simulated else "")

    def _create(
        self, resource_type: str, name: str, operation: str, action: Callable[[], Any], lifetime_seconds: int | None = None, **fields: Any
    ) -> str:
        """Persist ownership intent, mutate, then record what is actually known."""
        self._checkpoint()  # before the intent, so a cancelled create is not mistaken for an uncertain one
        resource_id = self.registry.register_intent(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            scenario_id=self.scenario_id,
            resource_type=resource_type,
            name=name,
            created_at_utc=utc_now(),
        )["resource_id"]
        if lifetime_seconds is not None:  # only explains why it may be gone; that it is gone is always asked
            self.registry.set_state(resource_id, "CREATE_INTENT", expires_at_utc=_utc_in(lifetime_seconds))
        try:
            self._call(operation, name, action, mutation=True, **fields)
        except ResourceAlreadyExists:
            # Usually someone else's, but it may be our own create whose first answer was lost.
            self._mark_unknown(resource_id)  # cleanup decides by the marker
            raise
        except Exception as exc:
            if isinstance(exc, AdapterError) and exc.had_no_effect and (
                not exc.sent or self._refused_and_absent(resource_type, name)
            ):
                self.registry.set_state(resource_id, "NOT_CREATED")
            else:
                self._mark_unknown(resource_id)
                if isinstance(exc, BucketVersioned):  # stored, so never "not created"
                    self._note_seen(resource_id)
            raise
        self.registry.set_state(resource_id, "CREATE_CONFIRMED")
        return resource_id

    def _add_login(self, name: str, base: S3Adapter, credentials: Credentials) -> None:
        """A login that the test has just made. Its secrets are known for redaction before anything else is written."""
        self.known_secrets = (*self.known_secrets, *credentials.secret_values())
        self.registry.known_secrets = self.evidence.known_secrets = self.known_secrets
        self.tenants[name] = base.as_login(credentials)

    def _note_temporary_login(self, name: str, seconds: int) -> None:
        """Before it is asked for: it cannot be deleted, and the answer may be lost."""
        entry = {"user": name, "answer": "unknown", "ends_before_utc": _utc_in(seconds + LOGIN_MARGIN_SECONDS)}
        self._checkpoint()
        self._persist_state(temporary_logins=[*self.state.get("temporary_logins", []), entry])

    def _note_answer(self, answer: str) -> None:
        """To the last request for a temporary login: "given" or "refused"."""
        *others, last = self.state["temporary_logins"]
        self._persist_state(temporary_logins=[*others, {**last, "answer": answer}])

    def _wait_until(self, moment: float) -> None:
        """``moment`` is of time.monotonic. A cancel ends the wait."""
        while (left := moment - time.monotonic()) > 0:
            self._checkpoint()
            time.sleep(min(left, 0.5))

    def _expect_copy(self, name: str, *, on_peer: bool) -> None:
        """Before a write that the clusters will copy: the copy is this run's too, whether or not it ever shows up."""
        with self.on_peer() if on_peer else nullcontext():
            self._checkpoint()
            record = self.registry.register_intent(
                cluster_alias=self.cluster["alias"],
                cluster_identity=self.adapter.cluster_identity,
                scenario_id=self.scenario_id,
                resource_type="replicated",
                name=name,
                created_at_utc=utc_now(),
            )
            self._mark_unknown(record["resource_id"])

    def _ours(self, resource_type: str, observed: dict[str, Any]) -> bool:
        """Delete markers and unfinished uploads cannot carry our marker. In a fixed bucket, a name that the registry
        accepted then decides. In any other bucket, the mark of the bucket itself does."""
        if (resource_type == "replicated" and observed["only_markers"]) or (resource_type == "upload" and observed.get("in_fixed_bucket")):
            return True
        return observed["ownership_marker"] == self.registry.marker

    def _create_bucket(self, name: str, user: str | None = None) -> str:
        """Create, then mark. AIStor ignored a tag sent with the create, so these are two requests.

        If the first is unanswered, or the run stops in between, the bucket stays unmarked. Cleanup
        then lists it and leaves it for the operator. ``user`` only makes the first request.
        """
        creator = self.tenants[user] if user else self.adapter
        resource_id = self._create("bucket", name, "CreateBucket", lambda: creator.create_bucket(name), **_by(user))
        marker = self.registry.marker
        self._call("PutBucketTagging", name, lambda: self.adapter.tag_bucket(name, marker), mutation=True)
        self._record_policy("bucket", name, "GetBucketPolicy", lambda: self.adapter.read_bucket_policy(name))
        return resource_id

    def _owned_in_state(self, resource_type: str, name: str, state: str) -> str:
        record = self.registry.assert_owned(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            resource_type=resource_type,
            name=name,
        )
        if record["state"] != state:
            raise OwnershipViolation("only a confirmed resource of this run may be changed")
        return record["resource_id"]

    def _change(
        self, resource_type: str, name: str, operation: str, action: Callable[[], Any],
        *, state: str = "CREATE_CONFIRMED", **fields: Any
    ) -> Any:
        """Change something this run has created. Its marker must survive, or cleanup will not touch it.

        ``state="DELETE_INTENT"`` is for a request that must fail because this run has ended the resource.
        """
        self._checkpoint()
        resource_id = self._owned_in_state(resource_type, name, state)
        # Without an answer it may still take effect, even after our delete. See _deleted.
        self.registry.set_state(resource_id, state, unanswered_change_utc=utc_now())
        try:
            response = self._call(operation, name, action, mutation=True, **fields)
        except AdapterError as exc:
            if exc.had_no_effect:
                self.registry.set_state(resource_id, state, unanswered_change_utc=None)
            raise
        self.registry.set_state(resource_id, state, unanswered_change_utc=None)
        return response

    def _note_unanswered(self, resource_type: str, name: str) -> None:
        """One of several changes that were sent together got no answer, so it may still take effect."""
        resource_id = self._owned_in_state(resource_type, name, "CREATE_CONFIRMED")
        self.registry.set_state(resource_id, "CREATE_CONFIRMED", unanswered_change_utc=utc_now())

    def _complete_upload(self, name: str, action: Callable[[], Any], into: str = "object", **fields: Any) -> None:
        """Turn an upload into an object, or into a "replicated" file. Only success ends the upload; after a refusal it must still be there."""
        upload_id = self._owned_in_state("upload", name, "CREATE_CONFIRMED")
        self.registry.set_state(upload_id, "DELETE_INTENT", completion_unanswered_utc=utc_now())
        try:
            self._create(into, name, "CompleteMultipartUpload", action, **fields)
        except AdapterError as exc:
            if exc.had_no_effect:
                self.registry.set_state(upload_id, "CREATE_CONFIRMED", completion_unanswered_utc=None)
            raise
        self.registry.set_state(upload_id, "DELETE_INTENT", completion_unanswered_utc=None)

    def _enable_versioning(self, bucket: str) -> None:
        """Noted first: from then on, the bucket may be deleted only after a list of its versions is empty."""
        resource_id = self._owned_in_state("bucket", bucket, "CREATE_CONFIRMED")
        self.registry.set_state(resource_id, "CREATE_CONFIRMED", versioning_requested_utc=utc_now())
        try:
            self._change("bucket", bucket, "PutBucketVersioning", lambda: self.adapter.enable_versioning(bucket))
        except AdapterError as exc:
            if exc.had_no_effect:
                self.registry.set_state(resource_id, "CREATE_CONFIRMED", versioning_requested_utc=None)
            raise

    def _delete_version(self, name: str, version: str | None = None, *, resource_type: str = "versions") -> Any:
        """Permanently delete one version, or without an ID only hide the file. The last version is left to the cleanup."""
        observed = self._inspect(resource_type, name)
        if not observed["exists"] or not self._ours(resource_type, observed):
            raise OwnershipViolation("remote resource does not carry this run's ownership marker")
        bucket, _, key = name.partition("/")
        if version is None:
            return self._change(resource_type, name, "DeleteObject", lambda: self.adapter.hide_object(bucket, key))
        if version not in observed["versions"] or len(observed["versions"]) < 2:
            raise OwnershipViolation("only one of several listed versions may be deleted")
        return self._change(resource_type, name, "DeleteObjectVersion", lambda: self.adapter.delete_versions(name, [version]))

    def _record_policy(self, kind: str, name: str, operation: str, read: Callable[[], Any], **fields: Any) -> None:
        """For the report only: whatever happens here, it does not change the outcome."""
        if self.adapter.execution_target == "FAKE_ADAPTER":
            return
        entry = {"attached_to": kind, "name": name, "status": "NOT_READABLE", "detail": None, "document": None}
        try:
            document = self._call(operation, name, read, **fields)
            document = sanitize(document, self.known_secrets)  # here, so that nothing odd can fail a later save
            entry.update(status="NONE" if document is None else "ATTACHED", document=document)
        except RunCancelled:
            raise
        except Exception as exc:
            entry["detail"] = str(getattr(exc, "code", type(exc).__name__))
        self._persist_state(policies=[*self.state.get("policies", []), entry])

    def _refused_and_absent(self, resource_type: str, name: str) -> bool:
        """A refusal alone proves nothing: the create may have worked before a later step was refused."""
        try:
            return not self._inspect(resource_type, name)["exists"]
        except Exception as exc:
            # Asking may be refused for the same reason, such as a name that the service does not accept. Only for
            # objects: if this is wrong, their bucket cannot be deleted, and that shows. Nothing would show a bucket or upload.
            return resource_type == "object" and isinstance(exc, ProductError) and exc.refused

    # -- cleanup and recovery ----------------------------------------------------

    def _cleanup(self, settle_seconds: float) -> tuple[str, list[str]]:
        """Clean every resource independently; one failure never hides the others."""
        errors: list[str] = []
        records = list(reversed(self.registry.ordered_records()))
        for name in dict.fromkeys(r["name"] for r in records if r["resource_type"] == "replicated"):
            try:
                replication.clean_up(self, name, settle_seconds)
            except Exception as exc:
                errors.append(str(getattr(exc, "code", type(exc).__name__)))
        for record in records:
            if record["resource_type"] == "replicated":
                continue
            try:
                self._cleanup_resource(record, settle_seconds)
            except Exception as exc:
                errors.append(str(getattr(exc, "code", type(exc).__name__)))
                if isinstance(exc, BucketVersioned):
                    self._note_seen(record["resource_id"])
        try:
            self._resolve_objects_of_deleted_buckets()
        except Exception as exc:
            errors.append(str(getattr(exc, "code", type(exc).__name__)))

        states = {record["state"] for record in self.registry.ordered_records()}
        if errors:
            return "FAILED", errors
        if states <= {"NOT_CREATED", "NOT_OWNED"}:
            return "NOT_REQUIRED", []
        if states & {"STATE_UNKNOWN", "MISSING", "DELETE_INTENT"}:
            return "UNKNOWN", []
        if "RETAINED_INTENTIONALLY" in states:
            return "RETAINED_INTENTIONALLY", []
        if states <= {"DELETE_CONFIRMED", "NOT_CREATED", "NOT_OWNED", "EXPIRED"}:
            return "SUCCEEDED", []
        return "FAILED", ["UnresolvedResourceState"]

    def _cleanup_resource(self, record: dict[str, Any], settle_seconds: float) -> None:
        owned = self.registry.assert_owned(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            resource_type=record["resource_type"],
            name=record["name"],
        )
        resource_id, resource_type, name = owned["resource_id"], owned["resource_type"], owned["name"]
        if owned["state"] in {"DELETE_CONFIRMED", "NOT_CREATED", "NOT_OWNED", "RETAINED_INTENTIONALLY", "EXPIRED"}:
            return
        if owned["state"] == "CREATE_INTENT":  # interrupted before the result was recorded
            self._mark_unknown(resource_id)
            owned = next(r for r in self.registry.ordered_records() if r["resource_id"] == resource_id)

        observed = self._inspect(resource_type, name)
        uncertain = owned["state"] == "STATE_UNKNOWN"
        if not observed["exists"]:
            if "expires_at_utc" in owned and owned["state"] != "DELETE_INTENT" and self._age_seconds(owned["expires_at_utc"]) > 0:
                self.registry.set_state(resource_id, "EXPIRED")
            elif "seen_at_utc" in owned:  # it did exist, and this run did not verifiably remove it
                self.registry.set_state(resource_id, "MISSING")
            elif uncertain:
                # An unanswered create could still land; only conclude after the settle period.
                if self._age_seconds(owned["unknown_since_utc"]) >= settle_seconds:
                    self.registry.set_state(resource_id, "NOT_CREATED")
            elif owned["state"] in {"CREATE_CONFIRMED", "MISSING"}:
                self.registry.set_state(resource_id, "MISSING")
            elif "completion_unanswered_utc" in owned:
                self._conclude_completion(owned, settle_seconds)
            else:
                self._deleted(owned, settle_seconds)
            return
        if not self._ours(resource_type, observed):
            if uncertain:
                if observed["ownership_marker"] is not None:
                    self.registry.set_state(resource_id, "NOT_OWNED")
                else:  # stays unknown, for operator review
                    self.registry.set_state(resource_id, "STATE_UNKNOWN", seen_at_utc=utc_now())
                return
            raise OwnershipViolation("remote resource does not carry this run's ownership marker")

        if resource_type == "bucket" and self._has_open_uploads(name):
            return  # a bucket can be deleted with an unfinished upload in it, and then nobody could find that
        if "versioning_requested_utc" in owned and self._versions_left(name):
            raise BucketNotEmpty("the bucket still holds versions or delete markers")
        sender: dict[str, str] = {}
        if resource_type == "upload":  # noted first: if it is gone later, that was us, even if no answer came
            self.registry.set_state(resource_id, owned["state"], abort_sent_utc=utc_now())
            delete = lambda: self.adapter.abort_uploads(name, observed["upload_ids"])  # noqa: E731
        elif resource_type == "tenant-key":
            owner, _, key = name.partition("/")
            delete = lambda: self._key_owner(name).keys.remove(key)  # noqa: E731
            sender = _by(owner)
        elif resource_type == "versions":
            delete = lambda: self.adapter.delete_versions(name, observed["versions"])  # noqa: E731
        else:
            delete = lambda: self.adapter.delete_resource(resource_type, name)  # noqa: E731
        sent = False
        try:
            self._delete_owned(resource_type, name, observed, delete, cleanup=True, **sender)
            sent = True
            if self._presence(resource_type, name) != "absent":
                raise AdapterError("resource still exists after delete")
        except Exception as exc:
            if (resource_type == "upload" and not sent and len(observed["upload_ids"]) == 1
                    and isinstance(exc, AdapterError) and exc.had_no_effect):
                # Refused, or never sent: if the upload goes now, it was not us.
                self.registry.set_state(resource_id, owned["state"], abort_sent_utc=owned.get("abort_sent_utc"))
            else:
                self.registry.set_state(resource_id, "CLEANUP_FAILED")
            raise
        self._deleted(owned, settle_seconds)

    def _has_open_uploads(self, bucket: str) -> bool:
        return any(
            r["resource_type"] == "upload" and r["name"].partition("/")[0] == bucket
            and r["state"] not in {"DELETE_CONFIRMED", "NOT_CREATED", "NOT_OWNED"}
            for r in self.registry.ordered_records()
        )

    def _versions_left(self, bucket: str) -> bool:
        """Do not rely on the service to refuse the delete of a bucket that still holds versions."""
        listed = self._call("ListObjectVersions", bucket, lambda: self.adapter.list_versions(bucket))
        return bool(listed["files"] or listed["markers"])

    def _conclude_completion(self, upload: dict[str, Any], settle_seconds: float) -> None:
        """The upload is not listed and its completion got no clear answer. The object, or our own abort, proves that it is over."""
        files = [r for r in self.registry.ordered_records() if r["resource_type"] in ("object", "replicated") and r["name"] == upload["name"]]
        if any(r["state"] in {"DELETE_INTENT", "DELETE_CONFIRMED"} for r in files):
            self._deleted(upload, settle_seconds)
        elif any(r["resource_type"] == "replicated" and r["state"] not in {"NOT_CREATED", "MISSING"} for r in files):
            return  # its copy may take longer than the settle period, and the file must stay until then
        elif self._age_seconds(upload["completion_unanswered_utc"]) >= settle_seconds:
            self.registry.set_state(upload["resource_id"], "DELETE_CONFIRMED" if "abort_sent_utc" in upload else "MISSING")

    def _deleted(self, record: dict[str, Any], settle_seconds: float) -> None:
        """An unanswered change could still take effect. For an object or its versions that is ruled out once its bucket is
        gone. A bucket waits for its uploads instead, so for an upload the settle period decides. It also
        decides for a bucket: a late change of its tags or policy cannot bring it back.
        """
        since = record.get("unanswered_change_utc")
        final = since is None or (record["resource_type"] not in ("object", "versions") and self._age_seconds(since) >= settle_seconds)
        self.registry.set_state(record["resource_id"], "DELETE_CONFIRMED" if final else "DELETE_INTENT")

    def _delete_owned(
        self, resource_type: str, name: str, observed: dict[str, Any], action: Callable[[], Any], **fields: Any
    ) -> None:
        """Delete one resource. Besides this, only _delete_objects and _delete_version delete."""
        resource_id = self._intend_delete(resource_type, name, observed)
        operation = CLEANUP_ACTIONS[resource_type].partition(":")[2]
        try:
            self._call(operation, name, action, mutation=True, **fields)
        except BucketVersioned:  # only hidden: a later "not found" must not count as deleted
            self._note_seen(resource_id)
            raise

    def _delete_objects(self, bucket: str, keys: list[str], missing: str | None = None, user: str | None = None) -> dict[str, Any]:
        """Delete several objects of this run with one request, which may also name one that never existed."""
        if missing is not None and (not missing.startswith(self.registry.prefix) or self._presence("object", f"{bucket}/{missing}") != "absent"):
            raise OwnershipViolation("the extra name must be this run's and must not exist")
        seen = [(f"{bucket}/{key}", self._inspect("object", f"{bucket}/{key}")) for key in keys]
        self._owned_in_state("bucket", bucket, "CREATE_CONFIRMED")
        ids = [self._intend_delete("object", name, observed) for name, observed in seen]
        try:
            sender = self.tenants[user] if user else self.adapter
            names = keys if missing is None else [*keys, missing]
            return self._call("DeleteObjects", bucket, lambda: sender.delete_objects(bucket, names), mutation=True, **_by(user))
        except BucketVersioned:
            for resource_id in ids:
                self._note_seen(resource_id)
            raise

    def _intend_delete(self, resource_type: str, name: str, observed: dict[str, Any]) -> str:
        """Every delete needs a registry record and this run's marker, seen just before."""
        record = self.registry.assert_owned(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            resource_type=resource_type,
            name=name,
        )
        if not observed["exists"] or not self._ours(resource_type, observed):
            raise OwnershipViolation("remote resource does not carry this run's ownership marker")
        self.registry.set_state(record["resource_id"], "DELETE_INTENT")
        return record["resource_id"]

    def _resolve_objects_of_deleted_buckets(self) -> None:
        """An object cannot exist, or appear later, once its owned bucket is gone."""
        records = self.registry.ordered_records()
        deleted = {r["name"] for r in records if r["resource_type"] == "bucket" and r["state"] == "DELETE_CONFIRMED"}
        for record in records:
            gone = {"STATE_UNKNOWN": "NOT_CREATED", "DELETE_INTENT": "DELETE_CONFIRMED"}.get(record["state"])
            if gone and record["name"].partition("/")[0] in deleted:
                self.registry.set_state(record["resource_id"], "MISSING" if "seen_at_utc" in record else gone)

    def reconcile_and_cleanup(self, settle_seconds: float = DEFAULT_SETTLE_SECONDS) -> tuple[str, list[str]]:
        """Resume safe cleanup after an interrupted or incompletely cleaned run."""
        with self._exclusive_cluster(), self._exclusive_run_lock(create=False):
            self._load_state()
            remove_stale_temporaries(self.output_dir)
            if (
                self.state["stage"] == "COMPLETED"
                and self.state["cleanup_outcome"] in SETTLED_CLEANUP
                and (self.output_dir / MANIFEST).exists()
            ):
                verify_package(self.output_dir, file_sha256(self.output_dir / MANIFEST))
                return self.state["cleanup_outcome"], list(self.state["cleanup_errors"])
            try:
                self.adapter.check_target()
                if self.peer:
                    self.peer.check_target()
            except AdapterError as exc:
                raise RunConflict("the target could not be confirmed; nothing was changed") from exc
            if self.adapter.cluster_identity != self.cluster["expected_identity"] or (
                self.peer and self.peer.cluster_identity != self.peer_cluster["expected_identity"]
            ):
                raise RunConflict("the target is a different cluster; nothing was changed")
            # Damaged evidence never blocks cleanup, but the run can no longer be a clean pass.
            scenario_started = self.state["scenario_started_at_utc"] is not None
            self._retire_manifest()
            try:
                self.evidence.load(required=scenario_started)
            except EvidenceError:
                self._persist_state(evidence_status="INCOMPLETE")
                self._set_evidence_aside()
            if "ended_at_utc" not in self.state:  # retention counts from here, not from this reconcile
                self._persist_state(ended_at_utc=self._last_activity())

            changes: dict[str, Any] = {}
            if self.state["run_status"] is None:
                changes["run_status"] = "INTERRUPTED"
            if self.state["stage"] == "PREPARING":
                changes.update(observed_test_outcome="SKIPPED", reason="run_interrupted")
            elif self.state["stage"] == "RUNNING":
                changes["reason"] = "runner_interrupted_before_scenario_completed"
            if not scenario_started:  # no mutation was possible
                outcome, errors = "NOT_REQUIRED", []
            else:
                try:
                    self.registry.load(self.state["ownership_marker"])
                except OwnershipViolation:
                    outcome, errors = "UNKNOWN", ["ResourceRegistryUntrusted"]
                else:
                    outcome, errors = self._cleanup(settle_seconds)
            entry = {"at_utc": utc_now(), "cleanup_outcome": outcome, "cleanup_errors": errors}
            self._finish(
                **changes,
                cleanup_outcome=outcome,
                cleanup_errors=errors,
                reconciliations=[*self.state["reconciliations"], entry],
            )
            return outcome, errors

    def finished_report(self) -> tuple[dict[str, Any], str]:
        """The verified report of this run, and its manifest digest."""
        with self._exclusive_run_lock(create=False):
            digest = file_sha256(self.output_dir / MANIFEST)
            verify_package(self.output_dir, digest)
            return json.loads((self.output_dir / "run.json").read_text(encoding="utf-8")), digest

    def export(self, destination: Path) -> tuple[Path, str]:
        """Copy the evidence package elsewhere. Touches no cluster."""
        with self._exclusive_run_lock(create=False):
            return export_package(self.output_dir, destination, self.run_id)

    def _load_state(self) -> None:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RunConflict("run state is missing or unreadable; refusing cleanup") from exc
        # The digest also proves that no field is missing: this framework wrote all of them.
        if not isinstance(state, dict) or state.pop("content_sha256", None) != content_sha256(state):
            raise RunConflict("run state was changed or damaged; refusing cleanup")
        expected = {
            "schema_version": STATE_VERSION,
            "run_id": self.run_id,
            "execution_target": self.adapter.execution_target,
            "environment_profile_sha256": self.profile_sha256,
            "cluster_alias": self.cluster["alias"],
            "expected_cluster_identity": self.cluster["expected_identity"],
        }
        if (
            any(state.get(key) != value for key, value in expected.items())
            or state.get("stage") not in ("PREPARING", "RUNNING", "CLEANUP_PENDING", "COMPLETED")
            or (state["run_status"] is None) == (state["stage"] == "COMPLETED")
        ):
            raise RunConflict("run state or profile does not match; refusing cleanup")
        self.state = state

    # -- helpers -----------------------------------------------------------------

    def _mark_unknown(self, resource_id: str) -> None:
        self.registry.set_state(resource_id, "STATE_UNKNOWN", unknown_since_utc=utc_now())

    def _note_seen(self, resource_id: str) -> None:
        """The service showed that this exists and cannot be verifiably removed. Its absence then means MISSING."""
        self.registry.set_state(resource_id, self.registry.records[resource_id]["state"], seen_at_utc=utc_now())

    @staticmethod
    def _age_seconds(timestamp: str) -> float:
        then = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - then).total_seconds()

    def _inspect(self, resource_type: str, name: str) -> dict[str, Any]:
        if resource_type == "tenant-key":  # only its owner may ask
            owner, _, key = name.partition("/")
            return self._call("InspectAccessKey", name, lambda: self._key_owner(name).keys.inspect(key), **_by(owner))
        return self._call(f"Inspect{resource_type.capitalize()}", name, lambda: self.adapter.inspect_resource(resource_type, name))

    def _key_owner(self, name: str) -> S3Adapter:
        """To anyone else, AIStor says the same about a key that is not theirs as about one that does not exist."""
        owner = name.partition("/")[0]
        login = self.tenants.get(owner)
        if login is None or login.login.access_key != f"avf-{owner}":
            raise LoginMissing("the credential of the key's owner is needed")
        return login

    def _presence(self, resource_type: str, name: str) -> str:
        return "present" if self._inspect(resource_type, name)["exists"] else "absent"

    def _assert(self, name: str, resource: str, expected: Any, observed: Any, *, stop: bool = True) -> bool:
        passed = expected == observed
        assertion = {"name": name, "passed": passed, "expected": expected, "observed": observed}
        self._evidence("Assertion", resource, "PASSED" if passed else "FAILED", assertion=assertion)
        self._persist_state(assertions=[*self.state["assertions"], assertion])
        if not passed and stop:
            raise AssertionMismatch(name)
        return passed

    def _evidence(self, operation: str, resource: str, status: str, **fields: Any) -> None:
        self.evidence.add(
            {
                "timestamp_utc": utc_now(),
                "operation": operation,
                "cluster_alias": self.cluster["alias"],
                "resource_reference": resource,
                "status": status,
                **fields,
            }
        )

    def _call(
        self, operation: str, resource: str, action: Callable[[], Any], *, mutation: bool = False, **fields: Any
    ) -> Any:
        if not mutation:
            self._checkpoint()
        if self.adapter.execution_target == "FAKE_ADAPTER":
            fields["simulated_request_id"] = uuid.uuid4().hex
        if mutation:  # leaves a trace even if the process dies during the request
            self._evidence(operation, resource, "STARTED", **fields)
        sender = self.tenants.get(fields.get("user"), self.adapter)
        sender.last_answer = {}  # the S3 adapter fills in request ID and HTTP status
        started = time.perf_counter_ns()

        def elapsed() -> float:
            return round((time.perf_counter_ns() - started) / 1_000_000, 3)

        try:
            response = action()
        except Exception as exc:
            code = str(getattr(exc, "code", type(exc).__name__))
            if isinstance(exc, AdapterError):
                exc.sent_by = fields.get("user")
            self._evidence(operation, resource, "ERROR", elapsed_ms=elapsed(), error_code=code, **sender.last_answer, **fields)
            raise
        self._evidence(operation, resource, "SUCCESS", elapsed_ms=elapsed(), **sender.last_answer, **fields)
        return response

    def _finish(self, **changes: Any) -> dict[str, Any]:
        self.state.update(changes)
        self.state.setdefault("ended_at_utc", utc_now())
        result = {key: value for key, value in self.state.items() if key != "stage"}
        report = build_report(result, self.profile, self.evidence.records, self.registry.ordered_records())
        write_reports(self.output_dir, report, self.known_secrets)
        self._persist_state(stage="COMPLETED")
        self._write_manifest()
        return result

    def _last_activity(self) -> str:
        """When a stopped run last recorded anything; its start if the evidence is gone."""
        if self.evidence.records:
            return self.evidence.records[-1]["timestamp_utc"]
        return self.state["scenario_started_at_utc"] or self.state["started_at_utc"]

    def _retire_manifest(self) -> None:
        """Check the package, then remove its manifest before cleanup changes any file."""
        manifest = self.output_dir / MANIFEST
        if not manifest.exists():
            return
        digest, status = None, self.state["evidence_status"]
        try:
            digest = file_sha256(manifest)
            # If the digest is already saved, an earlier reconcile checked it and died here.
            if self.state["previous_manifest_sha256"] != digest:
                verify_package(self.output_dir, digest)
        except PackageError:
            status = "INCOMPLETE"
        self._persist_state(previous_manifest_sha256=digest, evidence_status=status)
        durable_unlink(manifest)

    def _set_evidence_aside(self) -> None:
        """Keep damaged evidence for inspection and start a new, empty record."""
        damaged = self.output_dir / "evidence.json"
        if damaged.exists():
            number = next(n for n in itertools.count(1) if not self._aside(n).exists())
            os.rename(damaged, self._aside(number))
            fsync_directory(self.output_dir)
        self.evidence.initialize()

    def _aside(self, number: int) -> Path:
        return self.output_dir / f"damaged-evidence-{number}.json"

    def _write_manifest(self) -> None:
        write_manifest(
            self.output_dir,
            created_at_utc=utc_now(),
            **{
                key: self.state[key]
                for key in ("run_id", "run_status", "cleanup_outcome", "framework_version", "catalogue_revision",
                            "previous_manifest_sha256")
            },
        )

    def _persist_state(self, **changes: Any) -> None:
        self.state.update(changes)
        document = sanitize(self.state, self.known_secrets)
        atomic_write_json(self.state_path, {**document, "content_sha256": content_sha256(document)})

    @contextmanager
    def _exclusive_run_lock(self, *, create: bool) -> Iterator[None]:
        if create:
            self.output_dir.parent.mkdir(parents=True, exist_ok=True)
            try:
                self.output_dir.mkdir(mode=0o700)
            except FileExistsError as exc:
                raise RunConflict("run ID was already used; reconcile it or choose a new ID") from exc
            fsync_directory(self.output_dir.parent)  # or a power loss could lose the ownership records
        elif self.output_dir.is_symlink() or not self.output_dir.is_dir():
            raise RunConflict("run ID does not exist")
        with open(self.output_dir / LOCK_FILE, "a", opener=_open_private) as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RunConflict("another process holds this run ID") from exc
            yield  # closing the file releases the lock
