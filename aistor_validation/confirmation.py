"""The confirmation of one high-risk run: one private file, one run, 60 minutes.

Rules: docs/design/execution-and-dependencies.md#high-risk-confirmation. This finds mistakes, not forgery by someone who
can write as the runner.
"""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import LABEL_PATTERN


VALID_SECONDS = 3600  # owner's decision, 2026-12-26
CLOCK_DIFFERENCE_SECONDS = 300
FILE_NAME = "high-risk-confirmation.json"  # the copy in the run directory
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z", re.ASCII)


class ConfirmationError(ValueError):
    """The file cannot be used, or it confirms something else."""


def read(path: Path) -> dict[str, Any]:
    """Read once. Never follows a link, waits for a pipe or accepts a file that others can read or change."""
    try:
        file = open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK))
    except OSError:  # also a directory
        raise ConfirmationError("the confirmation file cannot be opened") from None
    with file:
        status = os.fstat(file.fileno())
        if not stat.S_ISREG(status.st_mode) or status.st_uid != os.geteuid() or status.st_mode & 0o077:
            raise ConfirmationError("the confirmation file must be private to the runner account")
        raw = file.read(65537)
    try:
        document = json.loads(raw) if len(raw) <= 65536 else None
    except (ValueError, RecursionError):
        document = None
    if not isinstance(document, dict):
        raise ConfirmationError("the confirmation file is not a JSON object of a sensible size")
    return document


def write(path: Path, document: dict[str, Any]) -> None:
    """A new private file. Never replaces one."""
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise ConfirmationError("the confirmation file exists already or cannot be created") from None
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump(document, file, indent=2, sort_keys=True)
        file.write("\n")


def check(document: dict[str, Any], wanted: dict[str, Any], *, versions_known: bool) -> None:
    """``wanted`` is what this run is, without who and when. Before the clusters were asked, their releases are left out."""
    given = {key: value for key, value in document.items() if key not in ("confirmed_by", "confirmed_at_utc")}
    if not versions_known:
        given, wanted = _without_versions(given), _without_versions(wanted)
    different = sorted(key for key in set(given) | set(wanted) if key not in given or key not in wanted or _text(given[key]) != _text(wanted[key]))
    if different:
        # Names of unknown fields are not repeated: they could be anything.
        raise ConfirmationError(f"the confirmation is for something else: {', '.join(k if k in wanted else 'unknown field' for k in different)}")
    who = document.get("confirmed_by")
    if not isinstance(who, str) or not LABEL_PATTERN.fullmatch(who):
        raise ConfirmationError("confirmed_by must be a plain label")
    age = _age(document.get("confirmed_at_utc"))
    if age is None or not -CLOCK_DIFFERENCE_SECONDS <= age <= VALID_SECONDS:
        raise ConfirmationError("the confirmation is older than 60 minutes, or its time is wrong")


def _text(value: Any) -> str:
    return json.dumps(value, sort_keys=True)  # unlike ==, it keeps 1, 1.0 and true apart


def _without_versions(document: dict[str, Any]) -> dict[str, Any]:
    clusters = document.get("clusters")
    if not isinstance(clusters, list):
        return document
    return {**document, "clusters": [
        {k: v for k, v in cluster.items() if k != "aistor_version"} if isinstance(cluster, dict) else cluster for cluster in clusters]}


def _age(value: Any) -> float | None:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        return None
    try:
        then = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - then).total_seconds()
