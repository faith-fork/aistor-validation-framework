"""Crash-safe local persistence shared by state, registry, evidence and reports."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any


def atomic_write_text(path: str | Path, text: str) -> None:
    """Replace ``path`` so a reader sees the old or new content, even after host failure."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    except BaseException:  # including an interruption
        temporary.unlink(missing_ok=True)
        raise
    fsync_directory(target.parent)


def fsync_directory(path: str | Path) -> None:
    directory = os.open(path, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def durable_unlink(path: str | Path) -> None:
    target = Path(path)
    target.unlink(missing_ok=True)
    fsync_directory(target.parent)


def durable_copy(source: Path, target: Path) -> None:
    """Copy one regular file to a new, private file. Never follows links or overwrites."""
    reader = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(reader, "rb") as incoming:
        writer = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(writer, "wb") as outgoing:
            for block in iter(lambda: incoming.read(1 << 20), b""):
                outgoing.write(block)
            outgoing.flush()
            os.fsync(outgoing.fileno())


def remove_stale_temporaries(directory: Path) -> None:
    """Drop half-written files left by a killed process. The caller must hold the run lock."""
    for path in directory.iterdir():
        if re.fullmatch(r"\.[A-Za-z0-9._-]+\.[0-9]+\.tmp", path.name):
            path.unlink()


def content_sha256(document: dict[str, Any]) -> str:
    """Digest stored inside a run file. It detects damage and casual edits, not tampering."""
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def atomic_write_json(path: str | Path, document: Any) -> None:
    atomic_write_text(path, json.dumps(document, indent=2, sort_keys=True) + "\n")
