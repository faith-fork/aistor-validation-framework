#!/usr/bin/env python3
"""Generate deterministic IAM inventory and API-operation mappings from AWS JSON."""

from __future__ import annotations

import argparse
import csv
import json
import re
from pathlib import Path
from typing import Any


MATRIX_ROW = re.compile(
    r"\| ([A-Za-z][A-Za-z0-9]+) \| (?:DOCUMENTED_SUPPORTED|DOCUMENTED_UNSUPPORTED|DOCUMENTED_DIFFERENCE"
    r"|CONDITIONAL|UNKNOWN|OUT_OF_SCOPE_PROFILE) \|.*\|\s*"
)


def parse_operation_matrix(path: Path) -> set[str]:
    """Read the operation tables, refusing any row that would otherwise be dropped silently."""
    text = path.read_text(encoding="utf-8")
    names: set[str] = set()
    in_matrix = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.startswith("## "):
            in_matrix = line.strip() == "## Operation matrix"
        if not in_matrix or "|" not in line:
            continue
        if line.startswith("| AWS API operation |") or re.fullmatch(r"\|(?:\s*:?-+:?\s*\|)+\s*", line):
            continue
        match = MATRIX_ROW.fullmatch(line)
        if match is None:
            raise ValueError(f"operation matrix line {number} is not a valid row")
        if match.group(1) in names:
            raise ValueError(f"operation matrix line {number} repeats {match.group(1)}")
        names.add(match.group(1))
    declared = re.findall(r"This matrix contains (\d+) API operations", text)
    if len(declared) != 1 or int(declared[0]) != len(names):
        raise ValueError(f"operation matrix has {len(names)} rows, which does not match its declared count")
    return names


def normalize(
    source: dict[str, Any],
    permission_only_evidence: dict[str, Any],
    matrix_operations: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    actions = sorted(source["Actions"], key=lambda item: item["Name"])
    explicit_permission_only = set(permission_only_evidence["actions"])
    action_names = {action["Name"] for action in actions}
    if not explicit_permission_only.issubset(action_names):
        raise ValueError("permission-only evidence names an action absent from the AWS snapshot")
    resources = sorted(source["Resources"], key=lambda item: item["Name"])
    condition_keys = sorted(source["ConditionKeys"], key=lambda item: item["Name"])
    operations_by_action: dict[str, set[str]] = {}
    for operation in source["Operations"]:
        for authorizer in operation.get("AuthorizedActions", []):
            if authorizer.get("Service") == "s3":
                operations_by_action.setdefault(authorizer["Name"], set()).add(operation["Name"])
    normalized_actions = []
    for action in actions:
        api_operations = sorted(operations_by_action.get(action["Name"], set()))
        if api_operations and action["Name"] in explicit_permission_only:
            raise ValueError(f"action has both an operation mapping and permission-only evidence: {action['Name']}")
        if api_operations:
            action_kind = "HAS_OPERATION_MAPPING"
        elif action["Name"] in explicit_permission_only:
            action_kind = "PERMISSION_ONLY"
        else:
            action_kind = "NO_OPERATION_MAPPING"
        normalized_actions.append(
            {
                "name": action["Name"],
                "action_kind": action_kind,
                "api_operations": api_operations,
                "resource_types": sorted(item["Name"] for item in action.get("Resources", [])),
                "condition_keys": sorted(action.get("ActionConditionKeys", [])),
                "dependent_actions": sorted(action.get("DependentActions", [])),
                "annotations": action.get("Annotations", {}),
                "supported_by": action.get("SupportedBy", {}),
            }
        )

    mappings = []
    for operation in sorted(source["Operations"], key=lambda item: item["Name"]):
        authorizers = operation.get("AuthorizedActions", [])
        s3_actions = sorted(
            {item["Name"] for item in authorizers if item.get("Service") == "s3"}
        )
        other_actions = sorted(
            {f"{item.get('Service', 'unknown')}:{item['Name']}" for item in authorizers if item.get("Service") != "s3"}
        )
        mappings.append(
            {
                "operation": operation["Name"],
                "mapping_status": "AWS_PUBLISHED" if s3_actions else "UNCERTAIN",
                "in_operation_matrix": matrix_operations is not None and operation["Name"] in matrix_operations,
                "aws_published_authorizers": [f"s3:{name}" for name in s3_actions],
                "other_service_authorizers": other_actions,
                "minimum_permissions_status": "UNKNOWN",
                "minimum_required_actions": [],
                "uncertainty_reason": "" if s3_actions else (
                    "AWS source has no S3 AuthorizedActions entry for this operation"
                    if not authorizers
                    else "AWS source lists authorizers only for other services"
                ),
                "sdk": sorted(
                    (f"{item.get('Package', '')}:{item.get('Name', '')}.{item.get('Method', '')}" for item in operation.get("SDK", []))
                ),
            }
        )

    inventory = {
        "source_service": source["Name"],
        "source_service_name": source["ServiceName"],
        "source_version": source["Version"],
        "action_classification_evidence": {
            "has_operation_mapping": "AWS service-reference Operations[].AuthorizedActions contains an s3 authorizer for the action.",
            "permission_only": permission_only_evidence,
            "no_operation_mapping": "No s3 AuthorizedActions association was present in the captured JSON and no explicit permission-only evidence was supplied.",
        },
        "actions": normalized_actions,
        "resources": resources,
        "condition_keys": condition_keys,
        "dependent_actions": sorted(
            {name for action in actions for name in action.get("DependentActions", [])}
        ),
    }
    return inventory, mappings


def write_outputs(source_path: Path, output_dir: Path, operation_matrix_path: Path, permission_only_evidence_path: Path) -> None:
    source = json.loads(source_path.read_text(encoding="utf-8"))
    permission_only_evidence = json.loads(permission_only_evidence_path.read_text(encoding="utf-8"))
    matrix_operations = parse_operation_matrix(operation_matrix_path)
    unmatched = matrix_operations - {operation["Name"] for operation in source["Operations"]}
    if unmatched:
        raise ValueError(f"operation matrix names operations absent from the AWS snapshot: {sorted(unmatched)}")
    inventory, mappings = normalize(source, permission_only_evidence, matrix_operations)
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "s3-iam-inventory.json").write_text(
        json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    with (output_dir / "s3-api-operation-iam-mapping.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "operation",
                "in_operation_matrix",
                "mapping_status",
                "aws_published_authorizers",
                "other_service_authorizers",
                "minimum_permissions_status",
                "minimum_required_actions",
                "uncertainty_reason",
                "sdk",
            ],
            lineterminator="\n",
        )
        writer.writeheader()
        for mapping in mappings:
            writer.writerow(
                {
                    **mapping,
                    "aws_published_authorizers": ";".join(mapping["aws_published_authorizers"]),
                    "other_service_authorizers": ";".join(mapping["other_service_authorizers"]),
                    "minimum_required_actions": ";".join(mapping["minimum_required_actions"]),
                    "sdk": ";".join(mapping["sdk"]),
                }
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/aws-service-reference/s3.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("generated/iam"))
    parser.add_argument("--operation-matrix", type=Path, default=Path("docs/capability-inventory/aws-s3-operation-matrix.md"))
    parser.add_argument("--permission-only-evidence", type=Path, default=Path("data/aws-service-reference/s3-permission-only-evidence.json"))
    args = parser.parse_args()
    write_outputs(args.source, args.output_dir, args.operation_matrix, args.permission_only_evidence)


if __name__ == "__main__":
    main()
