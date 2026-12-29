"""Validation for the small, non-secret JSON environment profile contract."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .evidence import ACCESS_KEY_PATTERN, is_sensitive_name
from .registry import FIXED_BUCKET


REFERENCE_PATTERN = re.compile(
    r"(?:fake|secretref)://[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)*"
)
LABEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
CLOCK_SKEW = timedelta(minutes=5)

PROFILE_FIELDS = {"schema_version", "test_identity_alias", "environment"}
ENVIRONMENT_FIELDS = {
    "name",
    "profile_revision",
    "classification",
    "environment_disposition",
    "high_risk_scenarios_enabled",
    "runner_id_sha256",
    "clusters",
    "limits",
    "replication",
}
REPLICATION_FIELDS = {"source", "destination", "bucket", "rule_destination"}
ATTESTATION_FIELDS = {
    "cluster_identity",
    "attested_by",
    "attested_at_utc",
    "profile_revision",
    "profile_content_sha256",
    "no_customer_data_or_preservation_workloads",
}
CLUSTER_FIELDS = {"alias", "expected_identity", "credentials", "disposable_attestation", "endpoint", "ca_bundle", "tenant_users"}
CREDENTIAL_FIELDS = {"tenant", "admin"}
TENANT_USERS = ("tenant-a", "tenant-b", "tenant-a-reader", "tenant-a-keeper")  # see docs/testing/tenant-isolation-plan.md
KEY_USER = "tenant-c"  # optional, so that older profiles stay valid; see docs/testing/tenant-credentials-plan.md
LIMIT_FIELDS = {"max_workers", "request_timeout_seconds", "max_object_size_bytes"}


class ProfileError(ValueError):
    """Raised when an environment profile is missing or violates a safety rule."""


def load_profile(path: str | Path) -> tuple[dict[str, Any], str]:
    profile, digest = read_profile(path)
    validate_profile(profile)
    return profile, digest


def read_profile(path: str | Path) -> tuple[Any, str]:
    """Parse without validating; only for computing an attestation digest."""
    try:
        raw = Path(path).read_bytes()
        profile = json.loads(raw, object_pairs_hook=_unique_object)
    except ProfileError:
        raise
    except (OSError, ValueError) as exc:
        raise ProfileError("profile cannot be read as JSON") from exc
    return profile, hashlib.sha256(raw).hexdigest()


def profile_content_sha256(profile: Any) -> str:
    """Digest of everything the attestations cover, excluding the attestations themselves."""
    environment = profile.get("environment") if isinstance(profile, dict) else None
    clusters = environment.get("clusters") if isinstance(environment, dict) else None
    if not isinstance(clusters, list) or not all(isinstance(cluster, dict) for cluster in clusters):
        raise ProfileError("environment.clusters is required")
    covered = [{k: v for k, v in cluster.items() if k != "disposable_attestation"} for cluster in clusters]
    environment = {**environment, "clusters": covered}
    canonical = json.dumps({**profile, "environment": environment}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_profile(profile: Any, *, now: datetime | None = None) -> None:
    _fields(profile, PROFILE_FIELDS, "profile")
    if type(profile.get("schema_version")) is not int or profile["schema_version"] != 1:
        raise ProfileError("schema_version must be 1")

    environment = profile.get("environment")
    _fields(environment, ENVIRONMENT_FIELDS, "environment")
    _label(environment.get("name"), "environment.name")
    _label(environment.get("profile_revision"), "environment.profile_revision")
    if "classification" in environment:
        _label(environment["classification"], "environment.classification")

    runner = environment.get("runner_id_sha256")
    if "runner_id_sha256" in environment and not (isinstance(runner, str) and re.fullmatch(r"[0-9a-f]{64}", runner)):
        raise ProfileError("environment.runner_id_sha256 must be the output of the runner-id command")

    disposition = environment.get("environment_disposition", "PRESERVATION_REQUIRED")
    if disposition not in ("PRESERVATION_REQUIRED", "DISPOSABLE"):
        raise ProfileError("environment_disposition must be PRESERVATION_REQUIRED or DISPOSABLE")
    if environment.get("high_risk_scenarios_enabled", False) is not False:
        raise ProfileError("Phase 1A does not support enabling high-risk scenarios")

    clusters = environment.get("clusters")
    if not isinstance(clusters, list) or not clusters or not all(isinstance(cluster, dict) for cluster in clusters):
        raise ProfileError("environment.clusters is required")
    if "replication" in environment:
        _validate_replication(environment["replication"], clusters)
    elif any("endpoint" in cluster for cluster in clusters):
        if len(clusters) != 1:
            raise ProfileError("a profile with an endpoint must define exactly one cluster")
    elif len(clusters) != 2:
        raise ProfileError("exactly two cluster definitions are required")
    aliases: set[str] = set()
    identities: set[str] = set()
    for index, cluster in enumerate(clusters):
        location = f"clusters[{index}]"
        _fields(cluster, CLUSTER_FIELDS, location)
        alias = _label(cluster.get("alias"), f"{location}.alias").casefold()
        if is_sensitive_name(alias):  # it would be redacted from the registry, which cleanup needs
            raise ProfileError(f"{location}.alias must not contain a word such as token or secret")
        identity = _label(cluster.get("expected_identity"), f"{location}.expected_identity").casefold()
        credentials = cluster.get("credentials")
        _fields(credentials, CREDENTIAL_FIELDS, f"{location}.credentials")
        if "tenant" not in credentials:
            raise ProfileError(f"{location}.credentials.tenant reference is required")
        for role, reference in credentials.items():
            _reference(reference, f"{location}.credentials.{role}")
        _validate_connection(cluster, location)
        if alias in aliases or identity in identities:
            raise ProfileError("cluster aliases and expected identities must be distinct")
        aliases.add(alias)
        identities.add(identity)
        # Disposition is never inherited: each cluster needs its own attestation.
        if disposition == "DISPOSABLE" or "disposable_attestation" in cluster:
            _validate_attestation(profile, cluster, location, now or datetime.now(timezone.utc))

    limits = environment.get("limits")
    _fields(limits, LIMIT_FIELDS, "environment.limits")
    for name in sorted(LIMIT_FIELDS):
        if type(limits.get(name)) is not int or limits[name] <= 0:
            raise ProfileError(f"environment.limits.{name} must be a positive integer")
    if limits["max_workers"] != 1:
        raise ProfileError("Phase 1A fake-adapter execution requires max_workers to equal 1")

    _reference(profile.get("test_identity_alias"), "test_identity_alias")
    if "endpoint" in clusters[0] and profile["test_identity_alias"].startswith("fake://"):
        raise ProfileError("test_identity_alias must be a secretref:// reference when a cluster has an endpoint")


def _validate_replication(value: Any, clusters: list[dict[str, Any]]) -> None:
    """Two real clusters, in the direction in which files are copied."""
    location = "environment.replication"
    _fields(value, REPLICATION_FIELDS, location)
    if [cluster.get("alias") for cluster in clusters] != [value.get("source"), value.get("destination")]:
        raise ProfileError(f"{location} must name the two clusters, the source first")
    if len({str(cluster.get("endpoint")).rstrip("/").casefold() for cluster in clusters}) != 2 or not all("endpoint" in c for c in clusters):
        raise ProfileError(f"{location} needs two clusters, each with its own endpoint")
    if len({str(cluster.get("credentials")) for cluster in clusters}) != 2 or any("tenant_users" in c for c in clusters):
        raise ProfileError(f"{location} needs a separate credential for each cluster, and no tenant users")
    if not isinstance(value.get("bucket"), str) or not FIXED_BUCKET.fullmatch(value["bucket"]):
        raise ProfileError(f"{location}.bucket must be avf-repl- and up to 20 lowercase letters or digits")
    destination = value.get("rule_destination")
    if not isinstance(destination, str) or not re.fullmatch(r"arn:[A-Za-z0-9:_./-]{1,200}", destination):
        raise ProfileError(f"{location}.rule_destination must be the ARN in the approved rule")


def _validate_connection(cluster: dict[str, Any], location: str) -> None:
    if "endpoint" not in cluster:
        if "ca_bundle" in cluster:
            raise ProfileError(f"{location}.ca_bundle needs an endpoint")
        if "tenant_users" in cluster:
            raise ProfileError(f"{location}.tenant_users needs an endpoint")
        return
    try:
        is_local_http(cluster["endpoint"])
    except (TypeError, ValueError) as exc:
        raise ProfileError(f"{location}.endpoint must be https:// and only a host and optional port") from exc
    if "ca_bundle" in cluster and not (
        isinstance(cluster["ca_bundle"], str) and re.fullmatch(r"(?:/[A-Za-z0-9._-]+)+", cluster["ca_bundle"])
    ):
        raise ProfileError(f"{location}.ca_bundle must be a plain absolute path")
    if set(cluster["credentials"]) != {"tenant"} or not cluster["credentials"]["tenant"].startswith("secretref://"):
        raise ProfileError(f"{location}.credentials must be only a tenant secretref:// reference")
    if "tenant_users" in cluster:
        users = cluster["tenant_users"]
        _fields(users, {*TENANT_USERS, KEY_USER}, f"{location}.tenant_users")
        for name in (*TENANT_USERS, *([KEY_USER] if KEY_USER in users else ())):
            _reference(users.get(name), f"{location}.tenant_users.{name}")
        references = [cluster["credentials"]["tenant"], *users.values()]
        if len(set(references)) != len(references) or not all(r.startswith("secretref://") for r in references):
            raise ProfileError(f"{location}.tenant_users must be secretref:// references, each to its own credential")


def is_local_http(endpoint: str) -> bool:
    """Refuse unsafe endpoints; say whether this one can only be a test server on this machine."""
    if not isinstance(endpoint, str) or not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+/?", endpoint):
        raise ValueError("the endpoint must be only a scheme, host and optional port")
    parts = urlsplit(endpoint)
    if not parts.hostname or parts.port == 0:  # reading port also raises ValueError if it is not a valid number
        raise ValueError("the endpoint must be only a scheme, host and optional port")
    try:
        loopback = ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        loopback = False
    if parts.scheme != "https" and not loopback:
        raise ValueError("the endpoint must use https")
    return parts.scheme == "http"


def _validate_attestation(profile: dict[str, Any], cluster: dict[str, Any], location: str, now: datetime) -> None:
    attestation = cluster.get("disposable_attestation")
    location = f"{location}.disposable_attestation"
    if not isinstance(attestation, dict):
        raise ProfileError(f"DISPOSABLE requires {location}")
    _fields(attestation, ATTESTATION_FIELDS, location)
    _label(attestation.get("attested_by"), f"{location}.attested_by")
    attested_at = attestation.get("attested_at_utc")
    if not isinstance(attested_at, str):
        raise ProfileError(f"{location}.attested_at_utc is required")
    try:
        timestamp = datetime.fromisoformat(attested_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProfileError(f"{location}.attested_at_utc must be ISO 8601") from exc
    if timestamp.utcoffset() != timedelta(0):
        raise ProfileError(f"{location}.attested_at_utc must be in UTC")
    if timestamp > now + CLOCK_SKEW:
        raise ProfileError(f"{location}.attested_at_utc is in the future")
    if attestation.get("no_customer_data_or_preservation_workloads") is not True:
        raise ProfileError(f"{location} must confirm no customer data/workloads need preservation")
    if attestation.get("cluster_identity") != cluster["expected_identity"]:
        raise ProfileError(f"{location} must name this cluster's expected identity")
    if attestation.get("profile_revision") != profile["environment"]["profile_revision"]:
        raise ProfileError(f"{location} must match the current environment profile_revision")
    if attestation.get("profile_content_sha256") != profile_content_sha256(profile):
        raise ProfileError(f"{location} does not match the current profile content")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ProfileError("profile contains a duplicate field")
    return result


def _fields(value: Any, allowed: set[str], location: str) -> None:
    if not isinstance(value, dict):
        raise ProfileError(f"{location} must be an object")
    for key in value:
        if key not in allowed:
            # Echo only names that cannot plausibly be pasted secret material.
            shown = key if re.fullmatch(r"[a-z_]{1,40}", str(key)) else "(name withheld)"
            raise ProfileError(f"{location} contains an unknown or forbidden field: {shown}")


def _label(value: Any, location: str) -> str:
    if not isinstance(value, str) or not LABEL_PATTERN.fullmatch(value) or ACCESS_KEY_PATTERN.search(value):
        raise ProfileError(f"{location} must be a plain label (letters, digits, dot, underscore, hyphen)")
    return value


def _reference(value: Any, location: str) -> None:
    if (
        not isinstance(value, str)
        or len(value) > 256
        or not REFERENCE_PATTERN.fullmatch(value)
        or ACCESS_KEY_PATTERN.search(value)
    ):
        raise ProfileError(f"{location} must be a plain fake:// or secretref:// reference, not credential material")
