"""First deterministic execution path, intentionally bound to fake adapters."""

from __future__ import annotations

import fcntl
import hashlib
import json
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import __version__
from .atomicio import atomic_write_json
from .config import validate_profile
from .errors import AdapterError, ResourceAlreadyExists
from .evidence import EvidenceError, EvidenceRecorder, sanitize
from .fake_s3 import FakeS3Adapter
from .registry import OwnershipViolation, ResourceRegistry, new_ownership_marker
from .reporting import write_reports


SCENARIO_ID = "S3-OBJ-CRUD-FAKE-001"
CATALOGUE_REVISION = "2026-12-26.1"
SUPPORT_STATUS = "UNKNOWN"
PAYLOAD = b"fake adapter CRUD validation payload\n"
REQUIRED_ASSERTIONS = (
    "get_object_payload_matches",
    "head_content_length_matches",
    "head_metadata_matches",
    "delete_object_removed_payload",
)
# How long an unanswered create may still take effect on the server.
DEFAULT_SETTLE_SECONDS = 300

OUTCOME_BY_CATEGORY = {
    "product": ("FAIL", "product_error"),
    "conflict": ("INCONCLUSIVE", "resource_name_conflict"),
    "authorization": ("INCONCLUSIVE", "authorization_failure"),
    "connectivity": ("INCONCLUSIVE", "connectivity_failure"),
}
SETTLED_CLEANUP = {"SUCCEEDED", "NOT_REQUIRED", "RETAINED_INTENTIONALLY"}
RUN_FILES = ("run-state.json", "registry.json", "evidence.json", "run.json", "report.html")


class RunConflict(RuntimeError):
    """The run ID is active, already used, or cannot be safely reconciled."""


class InvalidRunId(ValueError):
    """The run ID is not a safe directory name."""


class AssertionMismatch(Exception):
    """An observed value did not match the scenario contract."""


def validate_run_id(run_id: str) -> str:
    """Accept only a safe directory name that does not look like credential material."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id):
        raise InvalidRunId("run ID must be 1-64 letters, digits, underscores or hyphens")
    if sanitize(run_id) != run_id:
        raise InvalidRunId("run ID looks like credential material")
    return run_id


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RunEngine:
    """Construction touches no files. All persisted state is read under the run lock."""

    def __init__(
        self,
        *,
        profile: dict[str, Any],
        profile_sha256: str,
        adapter: FakeS3Adapter,
        output_root: str | Path,
        run_id: str | None = None,
        known_secrets: tuple[str, ...] = (),
    ):
        validate_profile(profile)
        if getattr(adapter, "execution_target", None) != "FAKE_ADAPTER":
            raise ValueError("Phase 1A accepts fake adapters only")
        self.run_id = uuid.uuid4().hex if run_id is None else validate_run_id(run_id)
        self.profile = profile
        self.profile_sha256 = profile_sha256
        self.adapter = adapter
        self.known_secrets = known_secrets
        self.cluster = profile["environment"]["clusters"][0]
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

    # -- running -----------------------------------------------------------------

    def run(self) -> dict[str, Any]:
        with self._exclusive_run_lock(create=True):
            if any((self.output_dir / name).exists() for name in RUN_FILES):
                raise RunConflict("run ID was already used; reconcile it or choose a new ID")
            return self._run_locked()

    def _run_locked(self) -> dict[str, Any]:
        environment = self.profile["environment"]
        expected_identity = self.cluster["expected_identity"]
        identity_matches = self.adapter.cluster_identity == expected_identity
        marker = new_ownership_marker()
        self.state = {
            "run_id": self.run_id,
            "attempt": 1,
            "framework_version": __version__,
            "scenario_id": SCENARIO_ID,
            "catalogue_revision": CATALOGUE_REVISION,
            "execution_target": self.adapter.execution_target,
            "environment_name": environment["name"],
            "environment_profile_revision": environment["profile_revision"],
            "environment_profile_sha256": self.profile_sha256,
            "environment_disposition": environment.get("environment_disposition", "PRESERVATION_REQUIRED"),
            "cluster_alias": self.cluster["alias"],
            "expected_cluster_identity": expected_identity,
            "observed_cluster_identity": self.adapter.cluster_identity,
            "cluster_identity_preflight": "PASSED_FAKE_SIMULATION" if identity_matches else "FAILED",
            "permission_preflight": "NOT_RUN",
            "required_permissions": sorted(self.adapter.REQUIRED_PERMISSIONS),
            "test_identity_alias": self.profile["test_identity_alias"],
            "documented_support_status": SUPPORT_STATUS,
            "observed_test_outcome": "INCONCLUSIVE",
            "cleanup_outcome": "NOT_REQUIRED",
            "cleanup_errors": [],
            "reason": "execution_in_progress",
            "assertions": [],
            "ownership_marker": marker,
            "started_at_utc": utc_now(),
            "stage": "PREPARING",
        }
        self._persist_state()

        if not identity_matches:
            return self._finish(reason="cluster_identity_mismatch")
        missing = self.adapter.missing_permissions()
        if missing:
            return self._finish(
                observed_test_outcome="SKIPPED",
                permission_preflight="FAILED",
                reason="insufficient_test_permissions",
                missing_permissions=sorted(missing),
            )
        if len(PAYLOAD) > self.limits["max_object_size_bytes"]:
            return self._finish(observed_test_outcome="SKIPPED", reason="payload_exceeds_max_object_size")

        # The registry must exist before RUNNING, so its later absence is detectable.
        self.registry.initialize(marker)
        self._persist_state(
            permission_preflight="PASSED_FAKE_SIMULATION", cleanup_outcome="UNKNOWN", stage="RUNNING"
        )

        outcome, reason = self._execute_scenario()
        self._persist_state(observed_test_outcome=outcome, reason=reason, stage="CLEANUP_PENDING")
        cleanup_outcome, errors = self._cleanup(DEFAULT_SETTLE_SECONDS)
        return self._finish(cleanup_outcome=cleanup_outcome, cleanup_errors=errors)

    def _execute_scenario(self) -> tuple[str, str]:
        try:
            self._crud_scenario()
        except AssertionMismatch:
            return "FAIL", "assertion_failed"
        except Exception as exc:  # interruptions are BaseException and deliberately escape
            category = getattr(exc, "category", "framework")
            outcome, reason = OUTCOME_BY_CATEGORY.get(category, ("ERROR", "framework_or_adapter_error"))
            self._evidence("ScenarioError", SCENARIO_ID, "ERROR", error_type=type(exc).__name__, category=category)
            return outcome, reason
        assertions = self.state["assertions"]
        if [a["name"] for a in assertions] != list(REQUIRED_ASSERTIONS) or not all(a["passed"] for a in assertions):
            return "ERROR", "required_assertions_incomplete"
        return "PASS", "scenario_assertions_passed_against_fake_adapter_only"

    def _crud_scenario(self) -> None:
        prefix = self.registry.prefix
        marker = self.registry.marker
        bucket = f"{prefix}crud"
        key = f"{prefix}payload.txt"
        object_name = f"{bucket}/{key}"
        metadata = {"test-run-id": self.run_id, "avf-ownership-marker": marker}

        self._create("bucket", bucket, "CreateBucket", lambda: self.adapter.create_bucket(bucket, marker))
        object_id = self._create(
            "object",
            object_name,
            "PutObject",
            lambda: self.adapter.put_object(bucket, key, PAYLOAD, metadata),
            content_length=len(PAYLOAD),
        )

        body = self._call("GetObject", object_name, lambda: self.adapter.get_object(bucket, key))
        self._assert(
            "get_object_payload_matches",
            object_name,
            hashlib.sha256(PAYLOAD).hexdigest(),
            hashlib.sha256(body).hexdigest(),
        )
        head = self._call("HeadObject", object_name, lambda: self.adapter.head_object(bucket, key))
        self._assert("head_content_length_matches", object_name, len(PAYLOAD), head["content_length"])
        self._assert("head_metadata_matches", object_name, self.run_id, head["metadata"].get("test-run-id"))

        self.registry.set_state(object_id, "DELETE_INTENT")
        self._call("DeleteObject", object_name, lambda: self.adapter.delete_object(bucket, key), mutation=True)
        self._assert(
            "delete_object_removed_payload", object_name, "absent", self._presence("object", object_name)
        )
        self.registry.set_state(object_id, "DELETE_CONFIRMED")

    def _create(
        self, resource_type: str, name: str, operation: str, action: Callable[[], Any], **fields: Any
    ) -> str:
        """Persist ownership intent, mutate, then record what is actually known."""
        resource_id = self.registry.register_intent(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            scenario_id=SCENARIO_ID,
            resource_type=resource_type,
            name=name,
            created_at_utc=utc_now(),
        )["resource_id"]
        try:
            self._call(operation, name, action, mutation=True, **fields)
        except ResourceAlreadyExists:
            self.registry.set_state(resource_id, "NOT_OWNED")
            raise
        except Exception as exc:
            if isinstance(exc, AdapterError) and not exc.may_have_applied:
                self.registry.set_state(resource_id, "NOT_CREATED")
            else:
                self._mark_unknown(resource_id)
            raise
        self.registry.set_state(resource_id, "CREATE_CONFIRMED")
        return resource_id

    # -- cleanup and recovery ----------------------------------------------------

    def _cleanup(self, settle_seconds: float) -> tuple[str, list[str]]:
        """Clean every resource independently; one failure never hides the others."""
        errors: list[str] = []
        for record in reversed(self.registry.ordered_records()):
            try:
                self._cleanup_resource(record, settle_seconds)
            except Exception as exc:
                errors.append(str(getattr(exc, "code", type(exc).__name__)))
        try:
            self._resolve_objects_of_deleted_buckets()
        except Exception as exc:
            errors.append(str(getattr(exc, "code", type(exc).__name__)))

        states = {record["state"] for record in self.registry.ordered_records()}
        if errors:
            return "FAILED", errors
        if states <= {"NOT_CREATED", "NOT_OWNED"}:
            return "NOT_REQUIRED", []
        if states & {"STATE_UNKNOWN", "MISSING"}:
            return "UNKNOWN", []
        if "RETAINED_INTENTIONALLY" in states:
            return "RETAINED_INTENTIONALLY", []
        if states <= {"DELETE_CONFIRMED", "NOT_CREATED", "NOT_OWNED"}:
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
        if owned["state"] in {"DELETE_CONFIRMED", "NOT_CREATED", "NOT_OWNED", "RETAINED_INTENTIONALLY", "MISSING"}:
            return
        if owned["state"] == "CREATE_INTENT":  # interrupted before the result was recorded
            self._mark_unknown(resource_id)
            owned = next(r for r in self.registry.ordered_records() if r["resource_id"] == resource_id)

        observed = self._inspect(resource_type, name)
        uncertain = owned["state"] == "STATE_UNKNOWN"
        if not observed["exists"]:
            if uncertain:
                # An unanswered create could still land; only conclude after the settle period.
                if self._age_seconds(owned["unknown_since_utc"]) >= settle_seconds:
                    self.registry.set_state(resource_id, "NOT_CREATED")
            elif owned["state"] == "CREATE_CONFIRMED":
                self.registry.set_state(resource_id, "MISSING")
            else:
                self.registry.set_state(resource_id, "DELETE_CONFIRMED")
            return
        if observed["ownership_marker"] != self.registry.marker:
            if uncertain and observed["ownership_marker"] is not None:
                self.registry.set_state(resource_id, "NOT_OWNED")
                return
            raise OwnershipViolation("remote resource does not carry this run's ownership marker")

        self.registry.set_state(resource_id, "DELETE_INTENT")
        try:
            self._call(
                "DeleteBucket" if resource_type == "bucket" else "DeleteObject",
                name,
                lambda: self.adapter.delete_resource(resource_type, name),
                mutation=True,
                cleanup=True,
            )
            if self._presence(resource_type, name) != "absent":
                raise AdapterError("resource still exists after delete")
        except Exception:
            self.registry.set_state(resource_id, "CLEANUP_FAILED")
            raise
        self.registry.set_state(resource_id, "DELETE_CONFIRMED")

    def _resolve_objects_of_deleted_buckets(self) -> None:
        """An object cannot exist, or appear later, once its owned bucket is gone."""
        records = self.registry.ordered_records()
        deleted = {r["name"] for r in records if r["resource_type"] == "bucket" and r["state"] == "DELETE_CONFIRMED"}
        for record in records:
            if record["state"] == "STATE_UNKNOWN" and record["name"].partition("/")[0] in deleted:
                self.registry.set_state(record["resource_id"], "NOT_CREATED")

    def reconcile_and_cleanup(self, settle_seconds: float = DEFAULT_SETTLE_SECONDS) -> tuple[str, list[str]]:
        """Resume safe cleanup after an interrupted or incompletely cleaned run."""
        with self._exclusive_run_lock(create=False):
            self._load_state()
            if self.state["stage"] == "COMPLETED" and self.state["cleanup_outcome"] in SETTLED_CLEANUP:
                return self.state["cleanup_outcome"], list(self.state["cleanup_errors"])
            try:
                self.evidence.load()
            except EvidenceError as exc:
                raise RunConflict("run evidence is unreadable; refusing to overwrite it") from exc

            interrupted = self.state["stage"] in {"PREPARING", "RUNNING"}
            if self.state["stage"] == "PREPARING":  # no mutation is possible in this stage
                outcome, errors = "NOT_REQUIRED", []
            else:
                try:
                    self.registry.load(self.state["ownership_marker"])
                except OwnershipViolation:
                    outcome, errors = "UNKNOWN", ["ResourceRegistryUntrusted"]
                else:
                    outcome, errors = self._cleanup(settle_seconds)
            if interrupted:
                self.state["reason"] = "runner_interrupted_before_scenario_completed"
            history = self.state.get("reconciliations", [])
            entry = {"at_utc": utc_now(), "cleanup_outcome": outcome, "cleanup_errors": errors}
            self._finish(cleanup_outcome=outcome, cleanup_errors=errors, reconciliations=[*history, entry])
            return outcome, errors

    def _load_state(self) -> None:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RunConflict("run state is missing or unreadable; refusing cleanup") from exc
        expected = {
            "run_id": self.run_id,
            "execution_target": self.adapter.execution_target,
            "environment_profile_sha256": self.profile_sha256,
            "cluster_alias": self.cluster["alias"],
            "expected_cluster_identity": self.cluster["expected_identity"],
        }
        if (
            not isinstance(state, dict)
            or any(state.get(key) != value for key, value in expected.items())
            or state.get("stage") not in ("PREPARING", "RUNNING", "CLEANUP_PENDING", "COMPLETED")
            or not isinstance(state.get("ownership_marker"), str)
            or not isinstance(state.get("cleanup_errors"), list)
            or "cleanup_outcome" not in state
            or self.adapter.cluster_identity != self.cluster["expected_identity"]
        ):
            raise RunConflict("run state, profile, or target identity does not match; refusing cleanup")
        self.state = state

    # -- helpers -----------------------------------------------------------------

    def _mark_unknown(self, resource_id: str) -> None:
        self.registry.set_state(resource_id, "STATE_UNKNOWN", unknown_since_utc=utc_now())

    @staticmethod
    def _age_seconds(timestamp: str) -> float:
        then = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - then).total_seconds()

    def _inspect(self, resource_type: str, name: str) -> dict[str, Any]:
        operation = "InspectBucket" if resource_type == "bucket" else "InspectObject"
        return self._call(operation, name, lambda: self.adapter.inspect_resource(resource_type, name))

    def _presence(self, resource_type: str, name: str) -> str:
        return "present" if self._inspect(resource_type, name)["exists"] else "absent"

    def _assert(self, name: str, resource: str, expected: Any, observed: Any) -> None:
        passed = expected == observed
        assertion = {"name": name, "passed": passed, "expected": expected, "observed": observed}
        self._evidence("Assertion", resource, "PASSED" if passed else "FAILED", assertion=assertion)
        self._persist_state(assertions=[*self.state["assertions"], assertion])
        if not passed:
            raise AssertionMismatch(name)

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
        fields["simulated_request_id"] = uuid.uuid4().hex
        if mutation:  # leaves a trace even if the process dies during the request
            self._evidence(operation, resource, "STARTED", **fields)
        started = time.perf_counter_ns()

        def elapsed() -> float:
            return round((time.perf_counter_ns() - started) / 1_000_000, 3)

        try:
            response = action()
        except Exception as exc:
            code = str(getattr(exc, "code", type(exc).__name__))
            self._evidence(operation, resource, "ERROR", elapsed_ms=elapsed(), error_code=code, **fields)
            raise
        self._evidence(operation, resource, "SUCCESS", elapsed_ms=elapsed(), **fields)
        return response

    def _finish(self, **changes: Any) -> dict[str, Any]:
        self.state.update(changes)
        self.state.setdefault("ended_at_utc", utc_now())
        result = {key: value for key, value in self.state.items() if key != "stage"}
        write_reports(
            self.output_dir, result, self.evidence.records, self.registry.ordered_records(), self.known_secrets
        )
        self._persist_state(stage="COMPLETED")
        return result

    def _persist_state(self, **changes: Any) -> None:
        self.state.update(changes)
        atomic_write_json(self.state_path, sanitize(self.state, self.known_secrets))

    @contextmanager
    def _exclusive_run_lock(self, *, create: bool) -> Iterator[None]:
        if create:
            self.output_dir.mkdir(parents=True, exist_ok=True)
        elif not self.output_dir.is_dir():
            raise RunConflict("run ID does not exist")
        with (self.output_dir / ".run.lock").open("a+", encoding="utf-8") as lock_file:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RunConflict("another process holds this run ID") from exc
            yield  # closing the file releases the lock
