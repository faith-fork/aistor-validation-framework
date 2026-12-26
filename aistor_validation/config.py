"""Validation for the small, non-secret JSON environment profile contract."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
from typing import Any


class ProfileError(ValueError):
    """Raised when an environment profile is missing or violates a safety rule."""


def load_profile(path: str | Path) -> tuple[dict[str, Any], str]:
    profile_path = Path(path)
    try:
        raw = profile_path.read_bytes()
        profile = json.loads(raw)
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProfileError("profile cannot be read as JSON") from exc
    validate_profile(profile)
    return profile, hashlib.sha256(raw).hexdigest()


def validate_profile(profile: Any) -> None:
    if not isinstance(profile, dict) or profile.get("schema_version") != 1:
        raise ProfileError("schema_version must be 1")
    _reject_inline_secrets(profile)

    environment = profile.get("environment")
    if not isinstance(environment, dict) or not environment.get("name"):
        raise ProfileError("environment.name is required")
    if not isinstance(environment.get("profile_revision"), str) or not environment["profile_revision"].strip():
        raise ProfileError("environment.profile_revision is required")

    disposition = environment.get("environment_disposition", "PRESERVATION_REQUIRED")
    if disposition not in {"PRESERVATION_REQUIRED", "DISPOSABLE"}:
        raise ProfileError("environment_disposition must be PRESERVATION_REQUIRED or DISPOSABLE")
    if environment.get("high_risk_scenarios_enabled", False) is not False:
        raise ProfileError("Phase 1A does not support enabling high-risk scenarios")
    if disposition == "DISPOSABLE":
        attestation = environment.get("disposable_attestation")
        if not isinstance(attestation, dict):
            raise ProfileError("DISPOSABLE requires disposable_attestation")
        if not attestation.get("attested_by") or not attestation.get("attested_at_utc"):
            raise ProfileError("disposable_attestation requires attested_by and attested_at_utc")
        timestamp = str(attestation["attested_at_utc"]).replace("Z", "+00:00")
        try:
            parsed_timestamp = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise ProfileError("disposable_attestation.attested_at_utc must be ISO 8601") from exc
        if parsed_timestamp.tzinfo is None:
            raise ProfileError("disposable_attestation.attested_at_utc must include a timezone")
        if attestation.get("no_customer_data_or_preservation_workloads") is not True:
            raise ProfileError("disposable_attestation must confirm no customer data/workloads need preservation")
        if attestation.get("profile_revision") != environment["profile_revision"]:
            raise ProfileError("disposable_attestation must match the current environment profile_revision")

    clusters = environment.get("clusters")
    if not isinstance(clusters, list) or len(clusters) != 2:
        raise ProfileError("exactly two cluster definitions are required")
    aliases: set[str] = set()
    identities: set[str] = set()
    for index, cluster in enumerate(clusters):
        if not isinstance(cluster, dict):
            raise ProfileError(f"clusters[{index}] must be an object")
        alias = cluster.get("alias")
        identity = cluster.get("expected_identity")
        credentials = cluster.get("credentials")
        if not isinstance(alias, str) or not alias.strip():
            raise ProfileError(f"clusters[{index}].alias is required")
        if not isinstance(identity, str) or not identity.strip():
            raise ProfileError(f"clusters[{index}].expected_identity is required")
        if not isinstance(credentials, dict) or not isinstance(credentials.get("tenant"), str):
            raise ProfileError(f"clusters[{index}].credentials.tenant reference is required")
        if not credentials["tenant"].startswith(("fake://", "secretref://")):
            raise ProfileError(f"clusters[{index}].credentials.tenant must be a reference, not credential material")
        if alias in aliases or identity in identities:
            raise ProfileError("cluster aliases and expected identities must be distinct")
        aliases.add(alias)
        identities.add(identity)

    limits = environment.get("limits")
    if not isinstance(limits, dict):
        raise ProfileError("environment.limits is required")
    for name in ("request_timeout_seconds", "max_object_size_bytes"):
        value = limits.get(name)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ProfileError(f"environment.limits.{name} must be a positive integer")
    workers = limits.get("max_workers")
    if not isinstance(workers, int) or isinstance(workers, bool) or workers != 1:
        raise ProfileError("Phase 1A fake-adapter execution requires max_workers to equal 1")

    identity_alias = profile.get("test_identity_alias")
    if not isinstance(identity_alias, str) or not identity_alias.startswith(("fake://", "secretref://")):
        raise ProfileError("test_identity_alias must be a fake or secret reference")


def _reject_inline_secrets(value: Any, location: str = "profile") -> None:
    forbidden_names = {
        "accesskey",
        "accesskeyid",
        "apikey",
        "authorization",
        "credentialvalue",
        "password",
        "privatekey",
        "secret",
        "secretkey",
        "sessiontoken",
        "token",
    }
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = "".join(character for character in str(key).lower() if character.isalnum())
            if normalized in forbidden_names:
                raise ProfileError(f"{location} contains forbidden inline credential field {key}")
            _reject_inline_secrets(child, f"{location}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_inline_secrets(child, f"{location}[{index}]")
