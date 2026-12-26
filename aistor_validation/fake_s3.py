"""In-memory S3-shaped adapter used only for deterministic framework tests."""

from __future__ import annotations

from dataclasses import dataclass, field


class FakeS3Error(RuntimeError):
    code = "FakeS3Error"


class PermissionDenied(FakeS3Error):
    code = "AccessDenied"


class InjectedRequestFailure(FakeS3Error):
    code = "InjectedRequestFailure"


class SimulatedInterruption(BaseException):
    """Models abrupt runner termination after an adapter-side operation."""


@dataclass
class FakeFaults:
    fail_before: set[str] = field(default_factory=set)
    interrupt_after: set[str] = field(default_factory=set)


class FakeS3Adapter:
    REQUIRED_PERMISSIONS = frozenset(
        {
            "s3:CreateBucket",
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
        self.permissions = frozenset(permissions if permissions is not None else self.REQUIRED_PERMISSIONS)
        self.faults = faults or FakeFaults()
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.operations: list[str] = []

    def missing_permissions(self) -> set[str]:
        return set(self.REQUIRED_PERMISSIONS - self.permissions)

    def create_bucket(self, name: str) -> None:
        self._before("CreateBucket", "s3:CreateBucket")
        if name in self.buckets:
            raise FakeS3Error("bucket already exists")
        self.buckets.add(name)
        self._after("CreateBucket")

    def put_object(self, bucket: str, key: str, body: bytes, metadata: dict[str, str]) -> None:
        self._before("PutObject", "s3:PutObject")
        self._require_bucket(bucket)
        self.objects[(bucket, key)] = (bytes(body), dict(metadata))
        self._after("PutObject")

    def get_object(self, bucket: str, key: str) -> bytes:
        self._before("GetObject", "s3:GetObject")
        try:
            body = self.objects[(bucket, key)][0]
        except KeyError as exc:
            raise FakeS3Error("object not found") from exc
        self._after("GetObject")
        return body

    def head_object(self, bucket: str, key: str) -> dict[str, object]:
        self._before("HeadObject", "s3:GetObject")
        try:
            body, metadata = self.objects[(bucket, key)]
        except KeyError as exc:
            raise FakeS3Error("object not found") from exc
        result = {"content_length": len(body), "metadata": dict(metadata)}
        self._after("HeadObject")
        return result

    def delete_object(self, bucket: str, key: str) -> None:
        self._before("DeleteObject", "s3:DeleteObject")
        self.objects.pop((bucket, key), None)
        self._after("DeleteObject")

    def delete_bucket(self, name: str) -> None:
        self._before("DeleteBucket", "s3:DeleteBucket")
        self._require_bucket(name)
        if any(bucket == name for bucket, _ in self.objects):
            raise FakeS3Error("bucket is not empty")
        self.buckets.remove(name)
        self._after("DeleteBucket")

    def resource_exists(self, resource_type: str, name: str) -> bool:
        if resource_type == "bucket":
            return name in self.buckets
        if resource_type == "object":
            bucket, separator, key = name.partition("/")
            return bool(separator) and (bucket, key) in self.objects
        raise ValueError(f"unsupported fake resource type: {resource_type}")

    def delete_registered_resource(self, resource_type: str, name: str) -> None:
        """Adapter cleanup primitive; callers must prove registry ownership first."""
        if resource_type == "bucket":
            self.delete_bucket(name)
        elif resource_type == "object":
            bucket, separator, key = name.partition("/")
            if not separator:
                raise ValueError("object resource name must be bucket/key")
            self.delete_object(bucket, key)
        else:
            raise ValueError(f"unsupported fake resource type: {resource_type}")

    def _before(self, operation: str, permission: str) -> None:
        self.operations.append(operation)
        if permission not in self.permissions:
            raise PermissionDenied("fake identity lacks required permission")
        if operation in self.faults.fail_before:
            raise InjectedRequestFailure("fake request failure")

    def _after(self, operation: str) -> None:
        if operation in self.faults.interrupt_after:
            self.faults.interrupt_after.remove(operation)
            raise SimulatedInterruption(f"simulated interruption after {operation}")

    def _require_bucket(self, bucket: str) -> None:
        if bucket not in self.buckets:
            raise FakeS3Error("bucket not found")
