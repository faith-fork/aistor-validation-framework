"""Durable, run-scoped resource ownership registry for framework cleanup."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


class OwnershipViolation(RuntimeError):
    """Raised when cleanup targets a resource not proven to belong to this run."""


class ResourceRegistry:
    STATES = {
        "CREATE_INTENT",
        "CREATE_CONFIRMED",
        "DELETE_INTENT",
        "DELETE_CONFIRMED",
        "RETAINED_INTENTIONALLY",
        "CLEANUP_FAILED",
        "STATE_UNKNOWN",
    }

    def __init__(self, path: str | Path, run_id: str):
        self.path = Path(path)
        self.run_id = run_id
        self.records: dict[str, dict[str, Any]] = {}
        if self.path.exists():
            try:
                document = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise OwnershipViolation("resource registry cannot be read; refusing cleanup") from exc
            if not isinstance(document, dict) or not isinstance(document.get("resources"), list):
                raise OwnershipViolation("resource registry structure is invalid; refusing cleanup")
            if document.get("schema_version") != 1 or document.get("run_id") != run_id:
                raise OwnershipViolation("registry schema or run ID does not match this execution")
            for record in document.get("resources", []):
                required_fields = {
                    "resource_id",
                    "run_id",
                    "cluster_alias",
                    "cluster_identity",
                    "scenario_id",
                    "resource_type",
                    "name",
                    "cleanup_action",
                    "state",
                }
                if (
                    not isinstance(record, dict)
                    or not required_fields.issubset(record)
                    or record.get("state") not in self.STATES
                    or record.get("run_id") != run_id
                ):
                    raise OwnershipViolation("resource registry record is invalid; refusing cleanup")
                expected_cleanup = {
                    "bucket": "s3:DeleteBucket",
                    "object": "s3:DeleteObject",
                }.get(record["resource_type"])
                expected_resource_id = f"{record['cluster_alias']}:{record['resource_type']}:{record['name']}"
                if (
                    expected_cleanup is None
                    or record["cleanup_action"] != expected_cleanup
                    or not record["name"].startswith(f"avf-{run_id}-")
                    or record["resource_id"] != expected_resource_id
                ):
                    raise OwnershipViolation("resource registry ownership scope is invalid; refusing cleanup")
                self.records[record["resource_id"]] = record

    def register_intent(
        self,
        *,
        cluster_alias: str,
        cluster_identity: str,
        scenario_id: str,
        resource_type: str,
        name: str,
        cleanup_action: str,
    ) -> dict[str, Any]:
        if not name.startswith(f"avf-{self.run_id}-"):
            raise OwnershipViolation("resource name is not scoped to this run")
        expected_cleanup = {"bucket": "s3:DeleteBucket", "object": "s3:DeleteObject"}.get(resource_type)
        if expected_cleanup is None or cleanup_action != expected_cleanup:
            raise OwnershipViolation("resource type or cleanup action is not allowed")
        resource_id = f"{cluster_alias}:{resource_type}:{name}"
        existing = self.records.get(resource_id)
        if existing:
            if existing["cluster_identity"] != cluster_identity or existing["scenario_id"] != scenario_id:
                raise OwnershipViolation("resource registry identity conflict")
            return existing
        record = {
            "resource_id": resource_id,
            "run_id": self.run_id,
            "cluster_alias": cluster_alias,
            "cluster_identity": cluster_identity,
            "scenario_id": scenario_id,
            "resource_type": resource_type,
            "name": name,
            "cleanup_action": cleanup_action,
            "state": "CREATE_INTENT",
        }
        self.records[resource_id] = record
        self._persist()
        return record

    def set_state(self, resource_id: str, state: str) -> None:
        if state not in self.STATES:
            raise ValueError(f"invalid resource state: {state}")
        record = self.records.get(resource_id)
        if record is None:
            raise OwnershipViolation("resource is not registered")
        record["state"] = state
        self._persist()

    def assert_owned(
        self,
        *,
        cluster_alias: str,
        cluster_identity: str,
        resource_type: str,
        name: str,
    ) -> dict[str, Any]:
        resource_id = f"{cluster_alias}:{resource_type}:{name}"
        record = self.records.get(resource_id)
        if (
            record is None
            or record["run_id"] != self.run_id
            or record["cluster_identity"] != cluster_identity
            or record["resource_type"] != resource_type
            or record["name"] != name
            or not name.startswith(f"avf-{self.run_id}-")
        ):
            raise OwnershipViolation("resource ownership is absent or ambiguous")
        return record

    def ordered_records(self) -> list[dict[str, Any]]:
        return list(self.records.values())

    def _persist(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        document = {"schema_version": 1, "run_id": self.run_id, "resources": self.ordered_records()}
        temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(temporary, self.path)
