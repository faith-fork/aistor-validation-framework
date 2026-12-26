"""One runner host per cluster: a host check and a host-wide lock for each cluster."""

from __future__ import annotations

import fcntl
import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator


MACHINE_ID_PATH = Path("/etc/machine-id")
# Deliberately not configurable: another output directory or profile must not bypass the lock.
HOST_LOCK_DIRECTORY = Path("/run/lock/aistor-validation")
# Neither can reach a cluster. LOCAL_STAND_IN is the boto3 adapter against a test server on this machine.
SIMULATED_TARGETS = frozenset({"FAKE_ADAPTER", "LOCAL_STAND_IN"})
REAL_TARGET = "AISTOR"


class RunnerRefused(RuntimeError):
    """This host may not run against the cluster, or another run is using it."""


def runner_id_sha256(machine_id_path: Path | None = None) -> str:
    """Identify this host without revealing its machine ID."""
    try:
        machine_id = (machine_id_path or MACHINE_ID_PATH).read_text(encoding="ascii").rstrip("\n")
    except (OSError, ValueError) as exc:
        raise RunnerRefused("this host has no readable machine ID") from exc
    if len(machine_id) != 32 or not set(machine_id) <= set("0123456789abcdef"):
        raise RunnerRefused("this host has no valid machine ID")
    return hashlib.sha256(f"avf-runner-v1:{machine_id}".encode("ascii")).hexdigest()


def verify_runner(profile: dict[str, Any], execution_target: str) -> None:
    """Real targets must name this host. A simulation may leave the field out, never get it wrong."""
    permitted = profile["environment"].get("runner_id_sha256")
    if permitted is None:
        if execution_target in SIMULATED_TARGETS:
            return
        raise RunnerRefused("the profile does not name a permitted runner host")
    if permitted != runner_id_sha256():
        raise RunnerRefused("the profile names a different runner host")


def lock_directory(execution_target: str, output_root: Path) -> Path:
    """A simulated cluster lives in the output directory, so its lock does too."""
    return output_root / ".cluster-locks" if execution_target in SIMULATED_TARGETS else HOST_LOCK_DIRECTORY


@contextmanager
def cluster_locks(identities: Iterable[str], directory: Path) -> Iterator[None]:
    """Hold every cluster's lock, or refuse without waiting. Process death releases them."""
    _prepare(directory)
    held: list[int] = []
    try:
        for identity in sorted(set(identities)):
            name = f"{hashlib.sha256(identity.encode('utf-8')).hexdigest()}.lock"
            try:
                descriptor = os.open(directory / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            except OSError as exc:
                raise RunnerRefused("the cluster lock cannot be opened") from exc
            held.append(descriptor)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RunnerRefused("another run on this host is using the cluster") from exc
        yield
    finally:
        for descriptor in reversed(held):
            os.close(descriptor)


def _prepare(directory: Path) -> None:
    try:
        directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            pass
        status = directory.lstat()
    except OSError as exc:
        raise RunnerRefused("the cluster lock directory cannot be created") from exc
    if not stat.S_ISDIR(status.st_mode) or status.st_uid != os.geteuid() or status.st_mode & 0o022:
        raise RunnerRefused("the cluster lock directory must belong to, and be writable only by, the runner account")
