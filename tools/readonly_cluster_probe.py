#!/usr/bin/env python3
"""Collect a sanitized, read-only S3 connectivity report for the two AIStor aliases."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


ALIASES = ("cl1miniossl", "cl2miniossl")


def run_mc(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("mc", *args),
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )


def origin_fingerprint(exported: str) -> str | None:
    """Hash scheme/host/port only; never include userinfo, path, or query."""
    try:
        endpoint = json.loads(exported)["url"]
        parsed = urlsplit(endpoint)
        if not parsed.scheme or not parsed.hostname:
            return None
        default_port = 443 if parsed.scheme.lower() == "https" else 80
        origin = f"{parsed.scheme.lower()}://{parsed.hostname.lower()}:{parsed.port or default_port}"
        return hashlib.sha256(origin.encode("utf-8")).hexdigest()[:16]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def error_category(output: str) -> str:
    message = output.lower()
    categories = {
        "authorization": ("accessdenied", "access denied", "unauthorized", "forbidden"),
        "credentials": (
            "invalidaccesskeyid",
            "signaturedoesnotmatch",
            "invalidtoken",
            "signature mismatch",
        ),
        "tls": ("x509", "certificate", "tls handshake"),
        "network": (
            "no such host",
            "connection refused",
            "connection reset",
            "network is unreachable",
            "deadline exceeded",
            "timed out",
            "permission denied",
        ),
        "endpoint_or_protocol": (
            "api requests must be made",
            "http response to https client",
            "invalid endpoint",
        ),
    }
    for category, markers in categories.items():
        if any(marker in message for marker in markers):
            return category
    return "unknown"


def probe(alias: str, credential_scope_confirmed: bool) -> tuple[dict[str, object], str | None]:
    try:
        exported = run_mc("alias", "export", alias)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return (
            {
                "alias": alias,
                "configured": False,
                "configuration_check": type(exc).__name__,
                "list_buckets": {"attempted": False},
            },
            None,
        )

    if exported.returncode != 0:
        return (
            {
                "alias": alias,
                "configured": False,
                "configuration_check": "not_available",
                "list_buckets": {"attempted": False},
            },
            None,
        )

    fingerprint = origin_fingerprint(exported.stdout)
    # The export contains credentials. Drop it before making the S3 request and
    # never print, persist, or include its contents in the report.
    del exported
    if not credential_scope_confirmed:
        return (
            {
                "alias": alias,
                "configured": True,
                "endpoint_origin_fingerprint": fingerprint,
                "list_buckets": {
                    "attempted": False,
                    "skipped_reason": "designated_non_root_discovery_credential_not_confirmed",
                },
            },
            fingerprint,
        )
    try:
        listing = run_mc("ls", f"{alias}/")
        succeeded = listing.returncode == 0
        result = {
            "alias": alias,
            "configured": True,
            "endpoint_origin_fingerprint": fingerprint,
            "list_buckets": {
                "attempted": True,
                "exit_status": listing.returncode,
                "success": succeeded,
                "error_category": None if succeeded else error_category(listing.stdout + listing.stderr),
            },
        }
    except subprocess.TimeoutExpired:
        result = {
            "alias": alias,
            "configured": True,
            "endpoint_origin_fingerprint": fingerprint,
            "list_buckets": {
                "attempted": True,
                "success": False,
                "error_category": "timeout",
            },
        }
    except OSError as exc:
        result = {
            "alias": alias,
            "configured": True,
            "endpoint_origin_fingerprint": fingerprint,
            "list_buckets": {
                "attempted": False,
                "success": False,
                "error_category": type(exc).__name__,
            },
        }
    return result, fingerprint


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(".local/readonly-cluster-probe.json"),
        help="sanitized JSON report path (default: .local/readonly-cluster-probe.json)",
    )
    parser.add_argument(
        "--confirm-designated-discovery-credentials",
        action="store_true",
        help="confirm both aliases use designated read-only, non-root discovery credentials before S3 requests",
    )
    args = parser.parse_args()

    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        print(f"Refusing to overwrite existing report: {args.output}", file=sys.stderr)
        return 2

    try:
        version = run_mc("--version")
        mc_version = version.stdout.strip().splitlines()[0] if version.returncode == 0 else "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        mc_version = "unavailable"

    results = []
    fingerprints = []
    for alias in ALIASES:
        item, fingerprint = probe(alias, args.confirm_designated_discovery_credentials)
        results.append(item)
        fingerprints.append(fingerprint)

    endpoints_distinct = (
        fingerprints[0] != fingerprints[1]
        if fingerprints[0] is not None and fingerprints[1] is not None
        else None
    )
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mc_version": mc_version,
        "checks": ["mc alias export (output suppressed)", "mc ls <alias>/ (output suppressed)"],
        "aliases": results,
        "configured_endpoint_origins_distinct": endpoints_distinct,
        "cluster_identity_verified": False,
        "credential_role_verified": False,
        "credential_scope_attested_by_operator": args.confirm_designated_discovery_credentials,
        "admin_discovery_performed": False,
        "limitations": [
            "Different configured endpoint origins do not prove distinct cluster deployments.",
            "S3 ListBuckets success does not verify cluster identity, version, topology, or credential role.",
            "No administrative or mutating command is run by this probe.",
        ],
    }

    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if not args.confirm_designated_discovery_credentials:
        return 2
    return 0 if all(item["list_buckets"].get("success") for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
