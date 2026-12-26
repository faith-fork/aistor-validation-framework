"""Redaction and evidence persistence. Sanitize before handing data to any writer."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, quote_plus, urlencode, urlsplit, urlunsplit
from xml.sax.saxutils import escape

from .atomicio import atomic_write_json, content_sha256


REDACTED = "[REDACTED]"
SENSITIVE_KEY_PARTS = (
    "authorization",
    "credential",
    "apikey",
    "password",
    "passwd",
    "passphrase",
    "secret",
    "accesskey",
    "customerkey",
    "cookie",
    "signature",
    "token",
    "privatekey",
)
SENSITIVE_QUERY_PARTS = SENSITIVE_KEY_PARTS + ("keyid",)
HEADER_CONTAINERS = {"headers", "requestheaders", "responseheaders"}
# Header values are kept only when listed here; anything unrecognized is redacted.
SAFE_HEADERS = {
    "accept-ranges",
    "content-length",
    "content-range",
    "content-type",
    "date",
    "etag",
    "last-modified",
    "x-amz-delete-marker",
    "x-amz-id-2",
    "x-amz-replication-status",
    "x-amz-request-id",
    "x-amz-server-side-encryption",
    "x-amz-version-id",
    "x-request-id",
}

ACCESS_KEY_PATTERN = re.compile(r"(?:AKIA|ASIA)[A-Z0-9]{16}")
_SENSITIVE = (
    r"(?:signature|credential|token|secret|password|passwd|passphrase"
    r"|access_?-?key|customer-key|api_?-?key|private_?-?key)"
)
_WORD = r"[a-z0-9_.-]"
# A whole word that contains a sensitive part. It is matched only from the start of a word and never
# split again, so hostile text cannot make matching slow. Keep every pattern below linear.
_LABEL = rf"(?<!{_WORD})(?={_WORD}*?{_SENSITIVE}){_WORD}++"
_SEPARATOR = r"\\*+['\"]?\s*+(?:[:=]|%3[ad])\s*+"
# Each pattern keeps groups 1 and 2 and replaces the rest.
_TEXT_PATTERNS = (
    re.compile(r"()()-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL),
    re.compile(r"(?i)((?:proxy-)?authorization|(?:set-)?cookie)(['\"]?\s*[:=]\s*)[^\r\n]+"),
    re.compile(r"(?i)\b(AWS4-HMAC-SHA256)(\s+)[^\r\n]+"),
    re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/=%-]{6,}"),
    # <SecretAccessKey>value</SecretAccessKey>, also with CDATA, and the same with &lt; and &gt;
    re.compile(
        rf"(?i)(<(?:{_WORD}++:)?{_LABEL}(?:\s[^<>]*)?>)()"
        r"(?:<!\[CDATA\[(?:(?!\]\]>)[\s\S])*+(?:\]\]>)?|[^<])+"
    ),
    re.compile(rf"(?i)(&lt;(?:{_WORD}++:)?{_LABEL}(?:\s(?:(?!&[lg]t;)[^<>])*+)?&gt;)()(?:(?!&lt;)[^<>])+"),
    # name="value", 'name': 'value' and \"name\": \"value\"; the whole quoted value goes
    re.compile(rf"(?is)({_LABEL})({_SEPARATOR}(?P<quote>\\*+['\"]))(?:(?!(?P=quote))(?:\\.|.))+"),
    # "name": ["value"] and "name": {{"x": "value"}}
    re.compile(rf"(?i)({_LABEL})({_SEPARATOR})[\[{{][^\]}}]*+[\]}}]?"),
    # name=value; stops only at a delimiter or before the next name=
    re.compile(
        rf"(?i)({_LABEL})({_SEPARATOR})(?!\\*['\"])"
        rf"(?:(?![\s,;]{{1,8}}{_WORD}{{1,64}}\s{{0,8}}(?:[:=]|%3[ad]))[^\r\n&<>\"'])+"
    ),
    # --secret-key value
    re.compile(rf"(?i)((?=--?[a-z]){_LABEL})(\s+)(?![:=\s])\S+"),
)
_URL = re.compile(r"(?i)(?<![a-z0-9+.-])[a-z0-9+.-]++://[^\s\"'<>]*")
_MAX_TEXT = 8192
_MAX_NESTED_URLS = 3
# Lists of plain names. Elsewhere a two-item list may be a (header, value) pair.
_NAME_LISTS = {"requiredpermissions", "missingpermissions", "cleanuperrors"}


def _normalized(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def is_sensitive_name(name: Any) -> bool:
    normalized = _normalized(name)
    return any(part in normalized for part in SENSITIVE_KEY_PARTS)


def _secret_forms(known_secrets: tuple[str, ...]) -> list[str]:
    """The secret as it would appear in URLs, JSON, XML, HTML, logs and common encodings."""
    forms: set[str] = set()
    for secret in filter(None, known_secrets):
        raw = secret.encode("utf-8")
        percent = quote(secret, safe="")
        plain, url_safe = base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()
        forms.update((
            secret, quote(secret), quote_plus(secret), percent,
            re.sub(r"%[0-9A-F]{2}", lambda match: match.group().lower(), percent), percent.lower(),
            json.dumps(secret)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1],
            escape(secret), html.escape(secret), html.escape(secret).replace("&#x27;", "&apos;"),
            plain, plain.rstrip("="), url_safe, url_safe.rstrip("="),
            repr(raw)[2:-1], raw.hex(), raw.hex().upper(),
        ))
    return sorted(forms, key=len, reverse=True)


def _sanitize_url(text: str, known_secrets: tuple[str, ...], depth: int) -> str:
    try:
        parsed = urlsplit(text)
        if not parsed.scheme or not parsed.hostname:
            return "[REDACTED_URL]"
        host = parsed.hostname if parsed.port is None else f"{parsed.hostname}:{parsed.port}"
        query = [
            (key, REDACTED if any(part in _normalized(key) for part in SENSITIVE_QUERY_PARTS) else _sanitize_text(child, known_secrets, depth + 1))
            for key, child in parse_qsl(parsed.query, keep_blank_values=True)
        ]
        return urlunsplit((parsed.scheme, host, parsed.path, urlencode(query), ""))
    except ValueError:
        return "[REDACTED_URL]"


def _sanitize_text(text: str, known_secrets: tuple[str, ...], depth: int = 0) -> str:
    if len(text) > _MAX_TEXT:  # nothing the framework records needs more
        return f"[OMITTED: {len(text)} characters]"
    if depth > _MAX_NESTED_URLS:
        return REDACTED
    for form in _secret_forms(known_secrets):
        text = text.replace(form, REDACTED)
    # Before the URL step, which would encode "=" and hide a match, and again on what it decoded.
    text = _apply_patterns(text)
    if "://" in text:
        text = _apply_patterns(_URL.sub(lambda match: _sanitize_url(match.group(), known_secrets, depth), text))
    text = ACCESS_KEY_PATTERN.sub(REDACTED, text)
    return text if len(text) <= _MAX_TEXT else f"[OMITTED: {len(text)} characters]"


def _apply_patterns(text: str) -> str:
    for pattern in _TEXT_PATTERNS:
        text = pattern.sub(lambda match: match.group(1) + match.group(2) + REDACTED, text)
    return text


def _sanitize_headers(value: Any, known_secrets: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        pairs = list(value.items())
    elif isinstance(value, (list, tuple)) and all(isinstance(i, (list, tuple)) and len(i) == 2 for i in value):
        pairs = list(value)
    else:
        return REDACTED
    return {
        _sanitize_text(str(name), known_secrets): sanitize(child, known_secrets)
        if str(name).lower() in SAFE_HEADERS
        else REDACTED
        for name, child in pairs
    }


def sanitize(value: Any, known_secrets: tuple[str, ...] = ()) -> Any:
    if isinstance(value, dict):
        # {"name": "Authorization", "value": "..."} style records
        label = value.get("name", value.get("key", value.get("Name", value.get("Key"))))
        labelled_secret = isinstance(label, str) and is_sensitive_name(label)
        result: dict[str, Any] = {}
        for key, child in value.items():
            clean_key = base = _sanitize_text(str(key), known_secrets)
            while clean_key in result:  # two names that redact to the same text
                clean_key = f"{base}#{len(result)}"
            if is_sensitive_name(key) or (labelled_secret and _normalized(key) == "value"):
                result[clean_key] = REDACTED
            elif _normalized(key) in HEADER_CONTAINERS:
                result[clean_key] = _sanitize_headers(child, known_secrets)
            elif _normalized(key) in _NAME_LISTS and isinstance(child, (list, tuple)):
                result[clean_key] = [sanitize(item, known_secrets) for item in child]
            else:
                result[clean_key] = sanitize(child, known_secrets)
        return result
    if isinstance(value, (list, tuple)):
        if len(value) == 2 and isinstance(value[0], str) and is_sensitive_name(value[0]):
            return [_sanitize_text(value[0], known_secrets), REDACTED]
        return [sanitize(child, known_secrets) for child in value]
    if isinstance(value, (bytes, bytearray)):
        return {"byte_count": len(value), "sha256": hashlib.sha256(value).hexdigest()}
    if isinstance(value, str):
        return _sanitize_text(value, known_secrets)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return f"[UNSUPPORTED_TYPE:{type(value).__name__}]"


class EvidenceError(ValueError):
    """Persisted evidence cannot be trusted."""


class EvidenceRecorder:
    """Append-only evidence. Construction has no side effects; ``load`` is explicit."""

    def __init__(
        self,
        known_secrets: tuple[str, ...] = (),
        path: str | Path | None = None,
        *,
        run_id: str | None = None,
        execution_target: str | None = None,
    ):
        self.known_secrets = known_secrets
        self.path = Path(path) if path is not None else None
        self.header = {"schema_version": 1, "run_id": run_id, "execution_target": execution_target}
        self.records: list[dict[str, Any]] = []

    def initialize(self) -> None:
        """Create the file, so that its later absence is detectable."""
        self._persist(self.records)

    def load(self, *, required: bool = False) -> None:
        if self.path is None or not (required or self.path.exists()):
            return
        try:
            document = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise EvidenceError("persisted evidence is unreadable") from exc
        digest = document.pop("content_sha256", None) if isinstance(document, dict) else None
        records = document.get("records") if isinstance(document, dict) else None
        if (
            not isinstance(records, list)
            or not all(isinstance(record, dict) for record in records)
            or any(document.get(key) != value for key, value in self.header.items())
            or digest != content_sha256(document)
        ):
            raise EvidenceError("persisted evidence structure or run identity is invalid")
        self.records = records

    def add(self, record: dict[str, Any]) -> None:
        safe_record = sanitize(record, self.known_secrets)
        if not isinstance(safe_record, dict):
            raise TypeError("evidence record must be an object")
        self._persist([*self.records, safe_record])

    def _persist(self, records: list[dict[str, Any]]) -> None:
        if self.path is not None:
            document = {**self.header, "records": records}
            atomic_write_json(self.path, {**document, "content_sha256": content_sha256(document)})
        self.records = records
