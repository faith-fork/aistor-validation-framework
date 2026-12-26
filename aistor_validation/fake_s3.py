"""S3-shaped fakes used only for deterministic framework tests."""

from __future__ import annotations

import base64
import fcntl
import json
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from .atomicio import atomic_write_json
from .errors import (
    AdapterError,
    BucketNotEmpty,
    PermissionDenied,
    ProductError,
    RequestNotSent,
    RequestTimeout,
    ResourceAlreadyExists,
    ResourceNotFound,
    ResponseLost,
)


class SimulatedInterruption(BaseException):
    """Models abrupt runner termination after an adapter-side operation."""


@dataclass
class FakeFaults:
    """Operation names mapped to misbehaviour."""

    fail_before: set[str] = field(default_factory=set)  # connection refused
    product_error: set[str] = field(default_factory=set)  # service returns an internal error
    crash_with: dict[str, Exception] = field(default_factory=dict)  # unexpected adapter bug
    interrupt_after: set[str] = field(default_factory=set)
    lose_response_after: set[str] = field(default_factory=set)
    latency_seconds: dict[str, float] = field(default_factory=dict)
    ignore: set[str] = field(default_factory=set)  # reports success, does nothing
    corrupt: set[str] = field(default_factory=set)  # "body", "content_length", "metadata"


class FakeS3Adapter:
    execution_target = "FAKE_ADAPTER"
    REQUIRED_PERMISSIONS = frozenset(
        {
            "s3:CreateBucket",
            "s3:PutBucketTagging",
            "s3:ListBucket",
            "s3:PutObject",
            "s3:GetObject",
            "s3:DeleteObject",
            "s3:DeleteBucket",
        }
    )

    def __init__(
        self,
        *,
        cluster_identity: str,
        permissions: set[str] | frozenset[str] | None = None,
        faults: FakeFaults | None = None,
    ):
        self.cluster_identity = cluster_identity
        self.aistor_version = self.server_count = None
        self.permissions = frozenset(permissions if permissions is not None else self.REQUIRED_PERMISSIONS)
        self.faults = faults or FakeFaults()
        self.request_timeout_seconds: float | None = None
        self.buckets: dict[str, str | None] = {}  # name -> ownership marker
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.operations: list[str] = []

    def check_target(self) -> None:
        """The fake is always the right target."""

    def missing_permissions(self) -> set[str]:
        return set(self.REQUIRED_PERMISSIONS - self.permissions)

    def create_bucket(self, name: str) -> None:
        with self._request("CreateBucket", "s3:CreateBucket"):
            if name in self.buckets:
                raise ResourceAlreadyExists("bucket already exists")
            self.buckets[name] = None

    def tag_bucket(self, name: str, ownership_marker: str) -> None:
        with self._request("PutBucketTagging", "s3:PutBucketTagging"):
            self._require_bucket(name)
            if "PutBucketTagging" not in self.faults.ignore:
                self.buckets[name] = ownership_marker

    def put_object(self, bucket: str, key: str, body: bytes, metadata: dict[str, str]) -> None:
        with self._request("PutObject", "s3:PutObject"):
            self._require_bucket(bucket)
            self.objects[(bucket, key)] = (bytes(body), dict(metadata))

    def get_object(self, bucket: str, key: str) -> bytes:
        with self._request("GetObject", "s3:GetObject"):
            body = self._require_object(bucket, key)[0]
        return body[:-1] + b"?" if "body" in self.faults.corrupt else body

    def head_object(self, bucket: str, key: str) -> dict[str, Any]:
        with self._request("HeadObject", "s3:GetObject"):
            body, metadata = self._require_object(bucket, key)
        return {
            "content_length": len(body) + (1 if "content_length" in self.faults.corrupt else 0),
            "metadata": {} if "metadata" in self.faults.corrupt else dict(metadata),
        }

    def delete_object(self, bucket: str, key: str) -> None:
        with self._request("DeleteObject", "s3:DeleteObject"):
            if "DeleteObject" not in self.faults.ignore:
                self.objects.pop((bucket, key), None)

    def delete_bucket(self, name: str) -> None:
        with self._request("DeleteBucket", "s3:DeleteBucket"):
            self._require_bucket(name)
            if any(bucket == name for bucket, _ in self.objects):
                raise BucketNotEmpty("bucket is not empty")
            if "DeleteBucket" not in self.faults.ignore:
                del self.buckets[name]

    def inspect_resource(self, resource_type: str, name: str) -> dict[str, Any]:
        """Read-only existence and ownership check used for verification and cleanup."""
        if resource_type == "bucket":
            with self._request("InspectBucket", "s3:ListBucket"):
                return {"exists": name in self.buckets, "ownership_marker": self.buckets.get(name)}
        if resource_type == "object":
            with self._request("InspectObject", "s3:GetObject"):
                bucket, _, key = name.partition("/")
                stored = self.objects.get((bucket, key))
                marker = stored[1].get("avf-ownership-marker") if stored else None
                return {"exists": stored is not None, "ownership_marker": marker}
        raise ValueError(f"unsupported fake resource type: {resource_type}")

    def delete_resource(self, resource_type: str, name: str) -> None:
        """Cleanup primitive; callers must prove registry ownership first."""
        if resource_type == "bucket":
            self.delete_bucket(name)
        elif resource_type == "object":
            bucket, _, key = name.partition("/")
            self.delete_object(bucket, key)
        else:
            raise ValueError(f"unsupported fake resource type: {resource_type}")

    @contextmanager
    def _request(self, operation: str, permission: str) -> Iterator[None]:
        faults = self.faults
        self.operations.append(operation)
        if permission not in self.permissions:
            raise PermissionDenied("fake identity lacks required permission")
        if operation in faults.crash_with:
            raise faults.crash_with[operation]
        if operation in faults.fail_before:
            raise RequestNotSent("fake connection failure")
        if operation in faults.product_error:
            raise ProductError("fake internal error")
        with self._transaction():
            yield
        if operation in faults.interrupt_after:
            faults.interrupt_after.remove(operation)
            raise SimulatedInterruption(f"simulated interruption after {operation}")
        if operation in faults.lose_response_after:
            raise ResponseLost("fake response lost")
        limit = self.request_timeout_seconds
        if limit is not None and faults.latency_seconds.get(operation, 0) > limit:
            raise RequestTimeout("fake request exceeded its deadline")

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        yield

    def _require_bucket(self, bucket: str) -> None:
        if bucket not in self.buckets:
            raise ResourceNotFound("bucket not found")

    def _require_object(self, bucket: str, key: str) -> tuple[bytes, dict[str, str]]:
        try:
            return self.objects[(bucket, key)]
        except KeyError as exc:
            raise ResourceNotFound("object not found") from exc


class PersistentFakeS3Adapter(FakeS3Adapter):
    """Fake whose contents outlive the process, so restart recovery can be exercised."""

    def __init__(self, path: str | Path, *, cluster_identity: str, must_exist: bool = False, **options: Any):
        super().__init__(cluster_identity=cluster_identity, **options)
        self.path = Path(path)
        if must_exist and not self.path.exists():
            raise AdapterError("fake cluster state does not exist")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._file_lock():
            if self.path.exists():
                self._load()  # the stored identity wins, as a real cluster's would
            else:
                self._save()

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        with self.path.with_name(f".{self.path.name}.lock").open("a+") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        with self._file_lock():
            self._load()
            before = self._document()
            yield
            if self._document() != before:
                self._save()

    def _document(self) -> dict[str, Any]:
        return {
            "kind": "FAKE_CLUSTER_STATE",
            "cluster_identity": self.cluster_identity,
            "buckets": dict(self.buckets),
            "objects": [
                [bucket, key, base64.b64encode(body).decode(), metadata]
                for (bucket, key), (body, metadata) in sorted(self.objects.items())
            ],
        }

    def _save(self) -> None:
        atomic_write_json(self.path, self._document())

    def _load(self) -> None:
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
            if document["kind"] != "FAKE_CLUSTER_STATE":
                raise ValueError("wrong file kind")
            self.cluster_identity = document["cluster_identity"]
            self.buckets = dict(document["buckets"])
            self.objects = {
                (bucket, key): (base64.b64decode(body), dict(metadata))
                for bucket, key, body, metadata in document["objects"]
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AdapterError("fake cluster state is unreadable") from exc
