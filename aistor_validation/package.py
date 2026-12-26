"""Evidence package: integrity manifest, verified export and verification.

These are integrity checks, not authentication. See docs/design/results-and-reporting.md, section 3.1.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any

from .atomicio import atomic_write_json, durable_copy, fsync_directory


MANIFEST = "manifest.json"
LOCK_FILE = ".run.lock"
MANIFEST_VERSION = 1
REPORT_VERSION = 2
MANIFEST_FIELDS = {
    "schema_version", "run_id", "run_status", "cleanup_outcome", "framework_version", "catalogue_revision",
    "created_at_utc", "previous_manifest_sha256", "files",
}
_NAME = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._-]*")
_SHA256 = re.compile(r"[0-9a-f]{64}")


class PackageError(ValueError):
    """The evidence package is incomplete, altered or unreadable."""


def file_sha256(path: Path) -> str:
    return _describe(path)["sha256"]


def _describe(path: Path) -> dict[str, Any]:
    """Hash one regular file, never following a link."""
    digest, size = hashlib.sha256(), 0
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(descriptor, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise PackageError("the package contains something other than a regular file")
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
                size += len(block)
    except OSError as exc:
        raise PackageError("a package file cannot be read") from exc
    return {"path": path.name, "size_bytes": size, "sha256": digest.hexdigest()}


def _contents(directory: Path) -> list[dict[str, Any]]:
    """Describe every file except the manifest and an empty run lock."""
    try:
        paths = sorted(directory.iterdir())
    except OSError as exc:
        raise PackageError("the package directory cannot be read") from exc
    files = []
    for path in paths:
        if path.name == MANIFEST:
            continue
        entry = _describe(path)
        if path.name == LOCK_FILE and entry["size_bytes"] == 0:
            continue
        if not _NAME.fullmatch(path.name):
            raise PackageError("the package contains an unexpected file")
        files.append(entry)
    return files


def write_manifest(directory: Path, **facts: Any) -> None:
    """Record the final files. Call last, under the run lock."""
    atomic_write_json(
        directory / MANIFEST, {"schema_version": MANIFEST_VERSION, **facts, "files": _contents(directory)}
    )


def verify_package(directory: Path, expected_manifest_sha256: str) -> dict[str, Any]:
    """Return the manifest if the package is exactly what the receipt describes."""
    path = directory / MANIFEST
    if directory.is_symlink() or file_sha256(path) != expected_manifest_sha256:
        raise PackageError("the manifest does not match the expected digest")
    manifest = _load(path, "manifest")
    if (
        type(manifest.get("schema_version")) is not int
        or manifest["schema_version"] != MANIFEST_VERSION
        or set(manifest) != MANIFEST_FIELDS
        or not isinstance(manifest["files"], list)
    ):
        raise PackageError("the manifest version or structure is not supported")
    if manifest["files"] != _contents(directory):
        raise PackageError("the package files do not match the manifest")
    report = _load(directory / "run.json", "report")
    if type(report.get("schema_version")) is not int or report["schema_version"] != REPORT_VERSION:
        raise PackageError("the report version is not supported")
    run = report.get("run")
    if not isinstance(run, dict) or any(
        run.get(key) != manifest[key] for key in ("run_id", "run_status", "cleanup_outcome", "catalogue_revision")
    ):
        raise PackageError("the report and manifest describe different runs")
    return manifest


def _load(path: Path, what: str) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise PackageError(f"the {what} cannot be read") from exc
    if not isinstance(document, dict):
        raise PackageError(f"the {what} cannot be read")
    return document


def export_package(source: Path, destination_root: Path, run_id: str) -> tuple[Path, str]:
    """Copy a verified package, verify the copy, then publish it under its final name.

    The caller must hold the run lock.
    """
    if not (source / MANIFEST).exists():
        raise PackageError("the run has no manifest; reconcile it first")
    digest = file_sha256(source / MANIFEST)
    manifest = verify_package(source, digest)
    inside, output_root = destination_root.resolve(), source.resolve().parent
    for directory in (inside, *inside.parents):
        if directory == output_root or any((directory / name).exists() for name in (MANIFEST, "run-state.json", LOCK_FILE)):
            raise PackageError("the destination must be outside the output directory and every run or package")
    target = destination_root / run_id
    partial = destination_root / f".{run_id}.{os.getpid()}.partial"
    if target.exists() or target.is_symlink():
        raise PackageError("the destination already holds a package for this run")
    try:
        destination_root.mkdir(parents=True, exist_ok=True)
        partial.mkdir(mode=0o700)
    except OSError as exc:
        raise PackageError("the destination cannot be created") from exc
    try:
        for name in [entry["path"] for entry in manifest["files"]] + [MANIFEST]:
            durable_copy(source / name, partial / name)
        fsync_directory(partial)
        verify_package(partial, digest)
        os.rename(partial, target)  # refuses a non-empty directory created meanwhile
        fsync_directory(destination_root)
    except OSError as exc:
        raise PackageError("the package could not be copied") from exc
    finally:
        shutil.rmtree(partial, ignore_errors=True)
    return target, digest


def is_sha256(value: str) -> bool:
    return bool(_SHA256.fullmatch(value))
