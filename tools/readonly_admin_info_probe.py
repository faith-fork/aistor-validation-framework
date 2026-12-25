#!/usr/bin/env python3
"""Collect sanitized output from read-only `mc admin info` calls."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ALIASES = ("cl1miniossl", "cl2miniossl")


def run_admin_info(alias: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ("mc", "admin", "info", "--json", f"{alias}/"),
        capture_output=True,
        check=False,
        text=True,
        timeout=45,
    )


def collect_fields(raw: str) -> dict[str, Any]:
    documents = []
    for line in raw.splitlines():
        try:
            documents.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not documents:
        try:
            documents = [json.loads(raw)]
        except json.JSONDecodeError:
            documents = []

    versions: set[str] = set()
    commits: set[str] = set()
    deployment_hashes: set[str] = set()
    server_lists: list[list[Any]] = []
    drive_lists: list[list[Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = "".join(ch for ch in str(key).lower() if ch.isalnum())
                if isinstance(child, (str, int, float)):
                    scalar = str(child)
                    if normalized in {"version", "serverversion"} and scalar:
                        versions.add(scalar)
                    elif normalized in {"commitid", "buildid"} and scalar:
                        commits.add(scalar)
                    elif normalized == "deploymentid" and scalar:
                        deployment_hashes.add(hashlib.sha256(scalar.encode()).hexdigest()[:16])
                if normalized == "servers" and isinstance(child, list):
                    server_lists.append(child)
                if normalized == "drives" and isinstance(child, list):
                    drive_lists.append(child)
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    for document in documents:
        walk(document)

    servers = max(server_lists, key=len) if server_lists else None
    if servers is not None:
        drives = sum(
            len(server.get("drives", []))
            for server in servers
            if isinstance(server, dict) and isinstance(server.get("drives", []), list)
        )
        topology_source = "largest_servers_array"
    elif drive_lists:
        drives = max(len(items) for items in drive_lists)
        topology_source = "largest_drives_array_only"
    else:
        drives = None
        topology_source = None

    return {
        "versions": sorted(versions),
        "commit_ids": sorted(commits),
        "deployment_id_fingerprints": sorted(deployment_hashes),
        "server_count": len(servers) if servers is not None else None,
        "drive_count": drives,
        "topology_source": topology_source,
        "json_records_parsed": len(documents),
    }


def error_category(raw: str) -> str:
    message = raw.lower()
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
    }
    for category, markers in categories.items():
        if any(marker in message for marker in markers):
            return category
    return "unknown"


def probe(alias: str, allowed: bool) -> dict[str, Any]:
    if not allowed:
        return {"alias": alias, "attempted": False, "skipped_reason": "admin_info_scope_not_confirmed"}
    try:
        result = run_admin_info(alias)
    except subprocess.TimeoutExpired:
        return {"alias": alias, "attempted": True, "success": False, "error_category": "timeout"}
    except OSError as exc:
        return {
            "alias": alias,
            "attempted": False,
            "success": False,
            "error_category": type(exc).__name__,
        }

    summary: dict[str, Any] = {
        "alias": alias,
        "attempted": True,
        "exit_status": result.returncode,
        "success": result.returncode == 0,
    }
    if result.returncode == 0:
        summary["sanitized_info"] = collect_fields(result.stdout)
    else:
        summary["error_category"] = error_category(result.stdout + result.stderr)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--confirm-admin-info-read-only",
        action="store_true",
        help="confirm these aliases use designated non-root credentials authorized for read-only mc admin info",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(".local/readonly-admin-info.json"),
        help="sanitized report path (default: .local/readonly-admin-info.json)",
    )
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        print(f"Refusing to overwrite existing report: {args.output}", file=sys.stderr)
        return 2

    aliases = [probe(alias, args.confirm_admin_info_read_only) for alias in ALIASES]
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "check": "mc admin info --json <alias>/",
        "aliases": aliases,
        "admin_info_scope_attested_by_operator": args.confirm_admin_info_read_only,
        "raw_admin_output_included": False,
        "limitations": [
            "This command reports only fields present in mc admin info output.",
            "It does not inspect identity-provider, KMS, replication, or other feature configuration.",
            "A deployment ID fingerprint supports comparison but does not establish the expected cluster identity.",
            "No cluster resource is created, changed, or deleted.",
        ],
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    if not args.confirm_admin_info_read_only:
        return 2
    return 0 if all(item.get("success") for item in aliases) else 1


if __name__ == "__main__":
    raise SystemExit(main())
