"""Durable, run-scoped resource ownership registry for framework cleanup."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from .atomicio import atomic_write_json, content_sha256
from .evidence import sanitize


# An "upload" is an unfinished multipart upload. It takes space but no object listing shows it.
# "versions" are all versions and delete markers of one name, in a bucket that keeps versions.
# "replicated" is the same in a fixed bucket, which the run uses but does not own (ADR-0008).
# A "tenant-key" is an access key that belongs to a tenant user. Its name is that user, a slash and the key.
CLEANUP_ACTIONS = {
    "bucket": "s3:DeleteBucket", "object": "s3:DeleteObject", "upload": "s3:AbortMultipartUpload", "versions": "s3:DeleteObjectVersion",
    "replicated": "s3:DeleteObjectVersion", "tenant-key": "admin:RemoveServiceAccount",
}
FIXED_BUCKET = re.compile(r"avf-repl-[a-z0-9]{1,20}")  # set up by hand and never deleted by a run
TENANTS = ("tenant-a", "tenant-b", "tenant-c", "tenant-ab")  # whose buckets a run may create; the last one only looks like the first
KEY_OWNERS = ("tenant-a", "tenant-b", "tenant-c")
CHANGE_IDENT = re.compile(r"[0-9a-f]{10}")
RECORD_FIELDS = {
    "resource_id",
    "run_id",
    "cluster_alias",
    "cluster_identity",
    "scenario_id",
    "resource_type",
    "name",
    "cleanup_action",
    "state",
    "created_at_utc",
}
OPTIONAL_FIELDS = {"unknown_since_utc", "seen_at_utc", "unanswered_change_utc", "completion_unanswered_utc", "versioning_requested_utc", "abort_sent_utc", "expires_at_utc"}
OLD_SEEN_FIELD = "seen_unmarked_at_utc"  # its name before 00323bc


class OwnershipViolation(RuntimeError):
    """Raised when ownership of a resource is not proven, or the registry is untrustworthy."""

    code = "OwnershipViolation"


def new_ownership_marker() -> str:
    return uuid.uuid4().hex


def resource_prefix(run_id: str, marker: str) -> str:
    """S3-legal prefix, unique per execution even if a run ID is reused elsewhere."""
    slug = re.sub(r"[^a-z0-9]+", "-", run_id.lower()).strip("-")[:20].strip("-") or "run"
    return f"avf-{slug}-{marker[:16]}-"


class ResourceRegistry:
    """Construction has no side effects. Call ``initialize`` or ``load`` under the run lock."""

    STATES = {
        "CREATE_INTENT",
        "CREATE_CONFIRMED",
        "STATE_UNKNOWN",  # a create may or may not have taken effect
        "NOT_CREATED",  # proven never created
        "NOT_OWNED",  # name exists but belongs to someone else; never touched
        "DELETE_INTENT",
        "DELETE_CONFIRMED",
        "CLEANUP_FAILED",
        "MISSING",  # vanished without this framework deleting it
        "RETAINED_INTENTIONALLY",
        "EXPIRED",  # its time is over, and the service does not answer for it any more; it may still name it in a list
    }

    def __init__(
        self,
        path: str | Path,
        run_id: str,
        *,
        execution_target: str = "FAKE_ADAPTER",
        known_secrets: tuple[str, ...] = (),
    ):
        self.path = Path(path)
        self.run_id = run_id
        self.execution_target = execution_target
        self.known_secrets = known_secrets
        self.marker = ""
        self.records: dict[str, dict[str, Any]] = {}

    @property
    def prefix(self) -> str:
        if not self.marker:
            raise OwnershipViolation("registry is not initialized")
        return resource_prefix(self.run_id, self.marker)

    def tenant_prefix(self, tenant: str) -> str:
        """Policies need a fixed start of the name, so the tenant comes first and the run second."""
        if tenant not in TENANTS:
            raise OwnershipViolation("unknown tenant")
        return f"avf-{tenant}-{self.prefix.removeprefix('avf-')}"

    def change_prefix(self, ident: str) -> str:
        """For a test with tools/identity_changes.py, whose policies cover only buckets that start with its own random digits."""
        if not CHANGE_IDENT.fullmatch(ident):
            raise OwnershipViolation("unknown user")
        return f"avf-chg-{ident}-{self.prefix.removeprefix('avf-')}"

    def new_key(self, owner: str) -> str:
        """Its length is that of AIStor's own keys, so there is room for only 14 digits of the mark (52 random bits) and a number."""
        number = sum(record["resource_type"] == "tenant-key" for record in self.records.values())
        if owner not in KEY_OWNERS or number > 99 or not self.marker:
            raise OwnershipViolation("no such key")
        return f"{owner}/avf-{self.marker[:14]}{number:02}"

    def initialize(self, marker: str) -> None:
        if self.path.exists():
            raise OwnershipViolation("registry already exists")
        self.marker = marker
        self._persist({})

    def load(self, expected_marker: str) -> None:
        """Load and fully validate; any doubt raises and leaves the file untouched."""
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise OwnershipViolation("resource registry is missing or unreadable") from exc
        if not isinstance(document, dict) or not isinstance(document.get("resources"), list):
            raise OwnershipViolation("resource registry structure is invalid")
        recorded_digest = document.pop("content_sha256", None)
        if recorded_digest != content_sha256(document):
            raise OwnershipViolation("resource registry integrity check failed")
        if (
            document.get("schema_version") != 1
            or document.get("run_id") != self.run_id
            or document.get("execution_target") != self.execution_target
            or not expected_marker
            or document.get("ownership_marker") != expected_marker
        ):
            raise OwnershipViolation("registry does not belong to this execution")
        self.marker = expected_marker
        records: dict[str, dict[str, Any]] = {}
        for record in document["resources"]:
            if isinstance(record, dict) and OLD_SEEN_FIELD in record:
                record.setdefault("seen_at_utc", record.pop(OLD_SEEN_FIELD))
            self._validate_record(record)
            if record["resource_id"] in records:
                raise OwnershipViolation("resource registry contains duplicate records")
            records[record["resource_id"]] = record
        self.records = records

    def register_intent(
        self,
        *,
        cluster_alias: str,
        cluster_identity: str,
        scenario_id: str,
        resource_type: str,
        name: str,
        created_at_utc: str,
    ) -> dict[str, Any]:
        record = {
            "resource_id": f"{cluster_alias}:{resource_type}:{name}",
            "run_id": self.run_id,
            "cluster_alias": cluster_alias,
            "cluster_identity": cluster_identity,
            "scenario_id": scenario_id,
            "resource_type": resource_type,
            "name": name,
            "cleanup_action": CLEANUP_ACTIONS.get(resource_type, ""),
            "state": "CREATE_INTENT",
            "created_at_utc": created_at_utc,
        }
        self._validate_record(record)
        if record["resource_id"] in self.records:
            raise OwnershipViolation("resource is already registered")
        self._persist({**self.records, record["resource_id"]: record})
        return dict(record)

    def set_state(self, resource_id: str, state: str, **fields: str | None) -> None:
        """A field set to None is removed."""
        if state not in self.STATES or not set(fields) <= OPTIONAL_FIELDS:
            raise ValueError("invalid resource state update")
        if resource_id not in self.records:
            raise OwnershipViolation("resource is not registered")
        updated = {**self.records[resource_id], "state": state, **fields}
        updated = {key: value for key, value in updated.items() if value is not None}
        self._persist({**self.records, resource_id: updated})

    def assert_owned(
        self, *, cluster_alias: str, cluster_identity: str, resource_type: str, name: str
    ) -> dict[str, Any]:
        record = self.records.get(f"{cluster_alias}:{resource_type}:{name}")
        if record is None or record["cluster_identity"] != cluster_identity:
            raise OwnershipViolation("resource ownership is absent or ambiguous")
        self._validate_record(record)
        return dict(record)

    def ordered_records(self) -> list[dict[str, Any]]:
        return [dict(record) for record in self.records.values()]

    def _validate_record(self, record: Any) -> None:
        if (
            not isinstance(record, dict)
            or not RECORD_FIELDS <= set(record) <= RECORD_FIELDS | OPTIONAL_FIELDS
            or not all(isinstance(value, str) and value for value in record.values())
            or record["state"] not in self.STATES
            or record["run_id"] != self.run_id
            or record["cleanup_action"] != CLEANUP_ACTIONS.get(record["resource_type"])
            or record["resource_id"] != f"{record['cluster_alias']}:{record['resource_type']}:{record['name']}"
        ):
            raise OwnershipViolation("resource registry record is invalid")
        bucket, separator, key = record["name"].partition("/")
        if record["resource_type"] == "replicated" or (record["resource_type"] == "upload" and FIXED_BUCKET.fullmatch(bucket)):
            if not FIXED_BUCKET.fullmatch(bucket) or not key.startswith(self.prefix):
                raise OwnershipViolation("resource name is outside this run's scope")
            return
        if record["resource_type"] == "tenant-key":
            if bucket not in KEY_OWNERS or not re.fullmatch(rf"avf-{re.escape(self.marker[:14])}[0-9]{{2}}", key):
                raise OwnershipViolation("resource name is outside this run's scope")
            return
        changed = re.match(r"avf-chg-([0-9a-f]{10})-", bucket)
        prefixes = (self.prefix, *map(self.tenant_prefix, TENANTS), *([self.change_prefix(changed[1])] if changed else []))
        in_scope = bucket.startswith(prefixes) and (
            key.startswith(self.prefix) if record["resource_type"] != "bucket" else not separator
        )
        if not in_scope:
            raise OwnershipViolation("resource name is outside this run's scope")

    def _persist(self, records: dict[str, dict[str, Any]]) -> None:
        """Write first, then adopt, so memory never runs ahead of disk."""
        document = {
            "schema_version": 1,
            "run_id": self.run_id,
            "execution_target": self.execution_target,
            "ownership_marker": self.marker,
            "resources": list(records.values()),
        }
        # Redacting a registry would corrupt cleanup, so refuse instead.
        if sanitize(document, self.known_secrets) != document:
            raise OwnershipViolation("registry content contains secret-like material")
        atomic_write_json(self.path, {**document, "content_sha256": content_sha256(document)})
        self.records = records
