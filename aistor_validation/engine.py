"""First deterministic execution path, intentionally bound to FakeS3Adapter."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

import fcntl

from .evidence import EvidenceRecorder
from .config import validate_profile
from .fake_s3 import FakeS3Adapter, FakeS3Error, SimulatedInterruption
from .registry import OwnershipViolation, ResourceRegistry
from .reporting import write_reports


SCENARIO_ID = "S3-OBJ-CRUD-FAKE-001"
SUPPORT_STATUS = "UNKNOWN"


class RunConflict(RuntimeError):
    """Raised when a run ID is active or already has a terminal result."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RunEngine:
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
        self.profile = profile
        self.profile_sha256 = profile_sha256
        self.adapter = adapter
        self.output_root = Path(output_root)
        self.run_id = run_id or uuid.uuid4().hex
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", self.run_id):
            raise ValueError("run_id must contain only letters, digits, underscore, or hyphen")
        self.cluster = profile["environment"]["clusters"][0]
        self.output_dir = self.output_root / self.run_id
        self.registry = ResourceRegistry(self.output_dir / "registry.json", self.run_id)
        self.state_path = self.output_dir / "run-state.json"
        self.evidence = EvidenceRecorder(known_secrets, self.output_dir / "evidence.json")

    def run(self) -> dict[str, Any]:
        with self._exclusive_run_lock():
            if self.state_path.exists():
                raise RunConflict("run ID already has persisted state; use reconciliation or choose a new ID")
            if self.registry.ordered_records():
                raise RunConflict("resource registry exists without run state; refusing to start or clean automatically")
            return self._run_locked()

    def _run_locked(self) -> dict[str, Any]:
        started_at = utc_now()
        expected_identity = self.cluster["expected_identity"]
        base = {
            "run_id": self.run_id,
            "execution_target": "FAKE_ADAPTER",
            "environment_name": self.profile["environment"]["name"],
            "environment_profile_sha256": self.profile_sha256,
            "cluster_alias": self.cluster["alias"],
            "expected_cluster_identity": expected_identity,
            "observed_cluster_identity": self.adapter.cluster_identity,
            "cluster_identity_preflight": "PASSED_FAKE_SIMULATION"
            if self.adapter.cluster_identity == expected_identity
            else "FAILED",
            "required_permissions": sorted(self.adapter.REQUIRED_PERMISSIONS),
            "permission_preflight": "PENDING",
            "documented_support_status": SUPPORT_STATUS,
            "scenario_id": SCENARIO_ID,
            "started_at_utc": started_at,
            "test_identity_alias": self.profile["test_identity_alias"],
        }

        if self.adapter.cluster_identity != expected_identity:
            result = {
                **base,
                "observed_test_outcome": "INCONCLUSIVE",
                "cleanup_outcome": "NOT_REQUIRED",
                "permission_preflight": "NOT_RUN",
                "reason": "cluster_identity_mismatch",
            }
            self._finish(result)
            return result

        missing = self.adapter.missing_permissions()
        if missing:
            result = {
                **base,
                "observed_test_outcome": "SKIPPED",
                "cleanup_outcome": "NOT_REQUIRED",
                "permission_preflight": "FAILED",
                "reason": "insufficient_test_permissions",
                "missing_permissions": sorted(missing),
            }
            self._finish(result)
            return result

        base["permission_preflight"] = "PASSED_FAKE_SIMULATION"

        bucket = f"avf-{self.run_id}-crud"
        key = f"avf-{self.run_id}-payload.txt"
        object_name = f"{bucket}/{key}"
        expected_body = b"fake adapter CRUD validation payload\n"
        test_outcome = "PASS"
        reason = "scenario_assertions_passed_against_fake_adapter_only"
        assertions: list[dict[str, Any]] = []
        self._persist_state(
            {
                **base,
                "observed_test_outcome": "INCONCLUSIVE",
                "cleanup_outcome": "UNKNOWN",
                "reason": "execution_in_progress",
                "assertions": assertions,
                "stage": "RUNNING",
            }
        )

        try:
            bucket_record = self._register("bucket", bucket, "s3:DeleteBucket")
            self._call("CreateBucket", bucket, lambda: self.adapter.create_bucket(bucket))
            self.registry.set_state(bucket_record["resource_id"], "CREATE_CONFIRMED")

            object_record = self._register("object", object_name, "s3:DeleteObject")
            self._call(
                "PutObject",
                object_name,
                lambda: self.adapter.put_object(bucket, key, expected_body, {"test-run-id": self.run_id}),
                content_length=len(expected_body),
            )
            self.registry.set_state(object_record["resource_id"], "CREATE_CONFIRMED")

            read_body = self._call("GetObject", object_name, lambda: self.adapter.get_object(bucket, key))
            body_matches = read_body == expected_body
            assertions.append({"name": "get_object_payload_matches", "passed": body_matches})
            self._evidence("GetObjectAssertion", object_name, "SUCCESS", payload_sha256=hashlib.sha256(read_body).hexdigest())
            if not body_matches:
                raise AssertionError("object payload mismatch")

            head = self._call("HeadObject", object_name, lambda: self.adapter.head_object(bucket, key))
            length_matches = head["content_length"] == len(expected_body)
            metadata_matches = head["metadata"].get("test-run-id") == self.run_id
            assertions.extend(
                [
                    {"name": "head_content_length_matches", "passed": length_matches},
                    {"name": "head_metadata_matches", "passed": metadata_matches},
                ]
            )
            self._evidence("HeadObjectAssertion", object_name, "SUCCESS", content_length=head["content_length"])
            if not length_matches or not metadata_matches:
                raise AssertionError("head object postcondition mismatch")

            self.registry.set_state(object_record["resource_id"], "DELETE_INTENT")
            self._call("DeleteObject", object_name, lambda: self.adapter.delete_object(bucket, key))
            self.registry.set_state(object_record["resource_id"], "DELETE_CONFIRMED")
            assertions.append({"name": "delete_object_removed_payload", "passed": not self.adapter.resource_exists("object", object_name)})
        except SimulatedInterruption:
            # Deliberately leave durable registry intents unresolved to model a process crash.
            raise
        except (FakeS3Error, AssertionError) as exc:
            test_outcome = "FAIL"
            reason = "scenario_request_or_assertion_failed"
            if not isinstance(exc, FakeS3Error):
                self.evidence.add({"operation": "assertion_failure", "error_code": "AssertionFailed"})
        except Exception:
            test_outcome = "ERROR"
            reason = "unexpected_framework_or_adapter_exception"

        self._persist_state(
            {
                **base,
                "observed_test_outcome": test_outcome,
                "cleanup_outcome": "UNKNOWN",
                "reason": reason,
                "assertions": assertions,
                "stage": "CLEANUP_PENDING",
            }
        )
        cleanup_outcome, cleanup_errors = self.cleanup()
        result = {
            **base,
            "observed_test_outcome": test_outcome,
            "cleanup_outcome": cleanup_outcome,
            "reason": reason,
            "assertions": assertions,
            "cleanup_errors": cleanup_errors,
            "ended_at_utc": utc_now(),
        }
        self._finish(result)
        return result

    def cleanup(self) -> tuple[str, list[str]]:
        errors: list[str] = []
        for record in reversed(self.registry.ordered_records()):
            try:
                self.cleanup_resource(record)
            except SimulatedInterruption:
                raise
            except (FakeS3Error, OwnershipViolation, ValueError) as exc:
                self.registry.set_state(record["resource_id"], "CLEANUP_FAILED")
                errors.append(getattr(exc, "code", "CleanupFailed"))
        if errors:
            return "FAILED", errors
        if any(item["state"] == "RETAINED_INTENTIONALLY" for item in self.registry.ordered_records()):
            return "RETAINED_INTENTIONALLY", []
        return "SUCCEEDED", []

    def cleanup_resource(self, record: dict[str, Any]) -> None:
        owned = self.registry.assert_owned(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            resource_type=record["resource_type"],
            name=record["name"],
        )
        if owned["state"] in {"DELETE_CONFIRMED", "RETAINED_INTENTIONALLY"}:
            return
        exists = self.adapter.resource_exists(owned["resource_type"], owned["name"])
        if not exists:
            self.registry.set_state(owned["resource_id"], "DELETE_CONFIRMED")
            return
        self.registry.set_state(owned["resource_id"], "DELETE_INTENT")
        operation = "DeleteBucket" if owned["resource_type"] == "bucket" else "DeleteObject"
        self._call(
            operation,
            owned["name"],
            lambda: self.adapter.delete_registered_resource(owned["resource_type"], owned["name"]),
            cleanup=True,
        )
        self.registry.set_state(owned["resource_id"], "DELETE_CONFIRMED")

    def reconcile_and_cleanup(self) -> tuple[str, list[str]]:
        """Resume safe cleanup after an interrupted invocation."""
        with self._exclusive_run_lock():
            state: dict[str, Any] | None = None
            if self.state_path.exists():
                try:
                    state = json.loads(self.state_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise RunConflict("run state is unreadable; refusing automatic cleanup") from exc
                if (
                    not isinstance(state, dict)
                    or state.get("run_id") != self.run_id
                    or state.get("environment_profile_sha256") != self.profile_sha256
                    or state.get("cluster_alias") != self.cluster["alias"]
                    or state.get("expected_cluster_identity") != self.cluster["expected_identity"]
                    or state.get("stage") not in {"RUNNING", "CLEANUP_PENDING", "COMPLETED"}
                    or self.adapter.cluster_identity != self.cluster["expected_identity"]
                ):
                    raise RunConflict("run state, profile, or target identity does not match; refusing cleanup")
            elif self.registry.ordered_records():
                raise RunConflict("resource registry exists without run state; refusing automatic cleanup")
            outcome, errors = self.cleanup()
            if state is not None:
                if state.get("stage") == "RUNNING":
                    state["reason"] = "runner_interrupted_before_scenario_completed"
                state["cleanup_outcome"] = outcome
                state["cleanup_errors"] = errors
                state["ended_at_utc"] = utc_now()
                self._finish(state)
            return outcome, errors

    def _register(self, resource_type: str, name: str, cleanup_action: str) -> dict[str, Any]:
        return self.registry.register_intent(
            cluster_alias=self.cluster["alias"],
            cluster_identity=self.adapter.cluster_identity,
            scenario_id=SCENARIO_ID,
            resource_type=resource_type,
            name=name,
            cleanup_action=cleanup_action,
        )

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

    def _call(self, operation: str, resource: str, action: Callable[[], Any], **fields: Any) -> Any:
        started = time.perf_counter_ns()
        request_id = uuid.uuid4().hex
        try:
            response = action()
        except SimulatedInterruption:
            raise
        except Exception as exc:
            self._evidence(
                operation,
                resource,
                "ERROR",
                request_id=request_id,
                elapsed_ms=round((time.perf_counter_ns() - started) / 1_000_000, 3),
                error_code=getattr(exc, "code", "AdapterError"),
                **fields,
            )
            raise
        self._evidence(
            operation,
            resource,
            "SUCCESS",
            request_id=request_id,
            elapsed_ms=round((time.perf_counter_ns() - started) / 1_000_000, 3),
            simulated_response_status=200,
            **fields,
        )
        return response

    def _finish(self, result: dict[str, Any]) -> None:
        final_result = {key: value for key, value in result.items() if key != "stage"}
        write_reports(
            self.output_dir,
            final_result,
            self.evidence.records,
            self.registry.ordered_records(),
        )
        self._persist_state({**final_result, "stage": "COMPLETED"})

    def _persist_state(self, state: dict[str, Any]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_name(f".{self.state_path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, self.state_path)

    @contextmanager
    def _exclusive_run_lock(self) -> Iterator[None]:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        lock_path = self.output_dir / ".run.lock"
        lock_file = lock_path.open("a+", encoding="utf-8")
        try:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RunConflict("another process holds this run ID") from exc
            yield
        finally:
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            finally:
                lock_file.close()
