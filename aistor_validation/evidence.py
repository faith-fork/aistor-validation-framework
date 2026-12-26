"""Evidence redaction helpers; sanitize before handing data to a writer."""

from __future__ import annotations

import re
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


SENSITIVE_KEY_PARTS = (
    "authorization",
    "proxyauthorization",
    "credential",
    "apikey",
    "password",
    "secretkey",
    "accesskey",
    "sessiontoken",
    "securitytoken",
    "cookie",
    "signature",
    "token",
    "privatekey",
)
SENSITIVE_QUERY_PARTS = ("signature", "token", "credential", "secret", "accesskey", "password", "keyid")


def sanitize(value: Any, known_secrets: tuple[str, ...] = ()) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, child in value.items():
            normalized_key = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if any(part in normalized_key for part in SENSITIVE_KEY_PARTS):
                result[str(key)] = "[REDACTED]"
            else:
                result[str(key)] = sanitize(child, known_secrets)
        return result
    if isinstance(value, (list, tuple)):
        return [sanitize(child, known_secrets) for child in value]
    if isinstance(value, str):
        clean = value
        for secret in known_secrets:
            if secret:
                clean = clean.replace(secret, "[REDACTED]")
        if "://" not in clean:
            return clean
        try:
            parsed = urlsplit(clean)
            if not parsed.scheme or not parsed.hostname:
                return "[REDACTED_URL]"
            host = parsed.hostname
            if parsed.port:
                host = f"{host}:{parsed.port}"
            query = []
            for key, child in parse_qsl(parsed.query, keep_blank_values=True):
                normalized_key = re.sub(r"[^a-z0-9]", "", key.lower())
                if any(part in normalized_key for part in SENSITIVE_QUERY_PARTS):
                    child = "[REDACTED]"
                query.append((key, child))
            return urlunsplit((parsed.scheme, host, parsed.path, urlencode(query), ""))
        except ValueError:
            return "[REDACTED_URL]"
    return value


class EvidenceRecorder:
    def __init__(self, known_secrets: tuple[str, ...] = (), path: str | Path | None = None):
        self.known_secrets = known_secrets
        self.path = Path(path) if path is not None else None
        self.records: list[dict[str, Any]] = []
        if self.path is not None and self.path.exists():
            try:
                records = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError("persisted evidence is invalid; refusing to continue") from exc
            if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
                raise ValueError("persisted evidence structure is invalid; refusing to continue")
            self.records = [sanitize(record, self.known_secrets) for record in records]
            self._persist()

    def add(self, record: dict[str, Any]) -> None:
        safe_record = sanitize(record, self.known_secrets)
        if not isinstance(safe_record, dict):
            raise TypeError("evidence record must be an object")
        self.records.append(safe_record)
        self._persist()

    def _persist(self) -> None:
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
            temporary.write_text(json.dumps(self.records, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(temporary, self.path)
