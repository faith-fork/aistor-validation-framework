"""A tenant's own access keys, through ``mc``: MinIO encrypts these requests in a form that only its own programs know.

``mc`` runs with the tenant's credential only. It gets it in its environment, never on the command line, and an empty
private configuration, so that it cannot find anyone else's. What it prints is never shown: it can hold secrets.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .credentials import Credentials
from .errors import (
    AUTHORIZATION_CODES, BUSY_CODES, AdapterError, PermissionDenied, ProductError, RequestNotSent, RequestTimeout, ResponseLost,
    ServiceBusy, StorageFull,
)


ALIAS = "avf"
ANSWER_SECONDS = 40  # mc repeats a request that got no answer by itself
KEY_NAME = re.compile(r"avf-[0-9a-f]{14}[0-9]{2}")  # 20 characters, as many as AIStor's own keys have
SAFE = re.compile(r"[A-Za-z0-9._~+/=-]+")  # mc takes these as they are; seen with the installed version
REFUSED_LOGIN = AUTHORIZATION_CODES - {"RequestTimeTooSkewed"}
NO_SUCH_KEY = {"AccessDenied", "XMinioInvalidIAMCredentials", "XMinioAdminServiceAccountNotFound"}  # seen, seen, documented in MinIO's code
UNCLEAR = re.compile(r"Internal|Timeout|Busy|SlowDown|Unavailable|NotInitialized|Unknown")
MAX_ANSWER = 1024 * 1024


def program() -> list[str]:
    found = shutil.which("mc")
    if not found:
        raise RequestNotSent("mc is not installed")
    return [found]


class TenantKeys:
    """Requests of one login. ``user`` names another user; without it, a request is about the login's own user."""

    def __init__(self, endpoint: str, credentials: Credentials, ca_bundle: str | None):
        self._endpoint, self._credentials, self._ca_bundle = endpoint, credentials, ca_bundle

    def create(self, name: str, marker: str, seconds: int, policy: dict[str, Any] | None = None, user: str | None = None) -> Credentials:
        """AIStor makes the secret. The description carries this run's mark."""
        _ours(name)
        arguments = [*([user] if user else []), "--access-key", name, "--description", marker, "--expiry-duration", f"{seconds}s"]
        try:
            answer = self._ask("accesskey", "create", f"{ALIAS}/", *arguments, policy=policy)
        except ProductError as exc:
            if exc.code != "XMinioIAMServiceAccountNotAllowed":
                raise
            # The name is taken. mc repeats a request that got no answer, so an earlier try may have made the key.
            raise ResponseLost("the key exists, and it is not clear who made it") from None
        made = answer[0] if len(answer) == 1 else {}
        if made.get("accessKey") != name or not isinstance(made.get("secretKey"), str) or len(made["secretKey"]) < 8:
            raise AdapterError("the new key was not confirmed")
        return Credentials(name, made["secretKey"])

    def names(self, user: str | None = None) -> set[str]:
        """Access keys and temporary logins of the user."""
        return set(self._ends(user))

    def _ends(self, user: str | None = None) -> dict[str, str]:
        """Each of them with the time at which it ends."""
        answer = self._ask("accesskey", "ls", f"{ALIAS}/", *([user] if user else ["--self"]))
        try:
            return {entry["accessKey"]: str(entry.get("expiration", "")) for each in answer for kind in ("svcaccs", "stsKeys") for entry in each[kind] or []}
        except (KeyError, TypeError):
            raise AdapterError("the list of keys could not be understood") from None

    def inspect(self, name: str) -> dict[str, Any]:
        """Only for a login of the key's owner. A key is absent if the list does not name it and a question for it alone is
        clearly turned down as well. AIStor goes on listing a key that has ended, so such a key may be named.
        """
        end = self._ends().get(name)
        try:
            answer = self._ask("accesskey", "info", f"{ALIAS}/", name)
        except AdapterError as exc:
            if exc.code not in NO_SUCH_KEY or not (end is None or _is_past(end)):
                raise
            return {"exists": False, "ownership_marker": None}
        if len(answer) != 1 or answer[0].get("accessKey") != name:
            raise AdapterError("the key could not be understood")
        return {"exists": True, "ownership_marker": answer[0].get("description") or None}

    def remove(self, name: str) -> None:
        _ours(name)
        self._ask("accesskey", "rm", f"{ALIAS}/", name)

    def attach_policy(self, policy: str, user: str) -> None:
        """Only for a test in which it must be refused. ``policy`` is one that the user already has."""
        self._ask("policy", "attach", ALIAS, policy, "--user", user)

    def _ask(self, *arguments: str, policy: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        login = [self._credentials.access_key, *self._credentials.secret_values()]
        if not all(map(SAFE.fullmatch, login)):
            raise RequestNotSent("mc cannot take this credential")
        scheme, _, host = self._endpoint.partition("://")
        with tempfile.TemporaryDirectory(prefix="avf-mc-") as directory:  # private to this account
            environment = {"HOME": directory, "MC_CONFIG_DIR": directory, f"MC_HOST_{ALIAS}": f"{scheme}://{':'.join(login)}@{host}"}
            if self._ca_bundle:
                environment.update(SSL_CERT_FILE=os.path.abspath(self._ca_bundle), SSL_CERT_DIR=f"{directory}/none")  # no other authority
            if policy is not None:
                (Path(directory) / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
                arguments = (*arguments, "--policy", f"{directory}/policy.json")
            code, output = _run([*program(), "--json", "admin", *arguments], environment)
        return _read(code, output)


def _run(command: list[str], environment: dict[str, str]) -> tuple[int, bytes]:
    try:
        process = subprocess.Popen(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)  # Ctrl-C must not reach mc
    except OSError:
        raise RequestNotSent("mc cannot be started") from None
    try:
        output, _ = process.communicate(timeout=ANSWER_SECONDS)
    except subprocess.TimeoutExpired:
        raise RequestTimeout("mc gave no answer within the limit") from None
    finally:
        if process.poll() is None:  # also after an interruption
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
    return process.returncode, output


def _read(code: int, output: bytes) -> list[dict[str, Any]]:
    try:
        if len(output) > MAX_ANSWER:
            raise ValueError
        answer = [json.loads(line) for line in output.splitlines() if line.strip()]
        if not all(isinstance(each, dict) and each.get("status") in ("success", "error") for each in answer):
            raise ValueError
    except (ValueError, RecursionError):
        raise AdapterError("the answer of mc could not be understood") from None
    errors = [each for each in answer if each["status"] == "error"]
    if code == 0 and not errors:
        return answer
    try:
        reason = errors[0]["error"]["cause"]["error"]["Code"]  # only there if the cluster itself answered
        known = re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,63}", reason)
    except (IndexError, KeyError, TypeError):
        known = None
    if not known:
        raise ResponseLost("mc got no clear answer from the cluster")
    if reason in AUTHORIZATION_CODES:
        error: AdapterError = PermissionDenied("the service refused the credential or permission")
    elif reason == "XMinioStorageFull":
        error = StorageFull("the cluster reports that its storage is full")
    elif reason in BUSY_CODES:
        error = ServiceBusy("the service is busy")
    else:
        error = ProductError("the service returned an error")
        error.refused = not UNCLEAR.search(reason)
    error.code = reason
    raise error


def _is_past(moment: str) -> bool:
    try:
        return datetime.fromisoformat(moment) < datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def _ours(name: str) -> None:
    """Last line of defence: never make or remove a key that does not have the framework's form of name."""
    if not KEY_NAME.fullmatch(name):
        raise RequestNotSent("not a name of this framework")
