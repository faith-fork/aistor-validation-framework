"""The test credential: its form in memory, and the only place that reads it from disk."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path


SECRET_DIRECTORY = Path("/root/.config/aistor-validation")  # not configurable by a profile
SECRET_SCHEME = "secretref://"


class CredentialError(RuntimeError):
    """The credential file is missing, malformed or readable by others. Never contains its content."""


@dataclass(frozen=True)
class Credentials:
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    session_token: str | None = field(default=None, repr=False)

    def secret_values(self) -> tuple[str, ...]:
        """Everything that must be redacted from files and terminal output.

        The access key is a user name chosen by the operator. Treating it as a secret would redact
        ordinary text that contains it, such as resource names. Signed headers are redacted anyway.
        """
        return tuple(filter(None, (self.secret_key, self.session_token)))


def _open_without_following(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)  # a named pipe must not block


def load_credentials(reference: str) -> Credentials:
    """``secretref://NAME`` is the private file NAME.json in the fixed directory."""
    name = reference.removeprefix(SECRET_SCHEME)
    if not reference.startswith(SECRET_SCHEME) or "/" in name or name.startswith("."):
        raise CredentialError("the credential reference must be secretref:// and one name")
    try:
        directory = SECRET_DIRECTORY.lstat()
        file = open(SECRET_DIRECTORY / f"{name}.json", "rb", opener=_open_without_following)
    except OSError:
        raise CredentialError("the credential file cannot be opened") from None
    with file:
        status = os.fstat(file.fileno())
        if (
            not stat.S_ISREG(status.st_mode)
            or {directory.st_uid, status.st_uid} != {os.geteuid()}
            or (directory.st_mode | status.st_mode) & 0o077  # also refuses a linked directory: links are 0777
        ):
            raise CredentialError("the credential file and its directory must be private to the runner account")
        raw = file.read(4097)
    try:
        document = json.loads(raw)
        access_key, secret_key = document["access_key"], document["secret_key"]
        valid = set(document) == {"access_key", "secret_key"} and all(
            value.isascii() and value.isprintable() and " " not in value for value in (access_key, secret_key)
        ) and len(access_key) >= 3 and len(secret_key) >= 8 and len(raw) <= 4096
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        valid = False
    if not valid:
        raise CredentialError("the credential file must hold only access_key and secret_key")
    return Credentials(access_key, secret_key)
