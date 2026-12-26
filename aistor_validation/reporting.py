"""JSON and self-contained HTML reports, both rendered from one sanitized document."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from .atomicio import atomic_write_json, atomic_write_text
from .evidence import sanitize


CLEAN_CLEANUP_OUTCOMES = {"SUCCEEDED", "NOT_REQUIRED"}
NOTICES = {
    "FAKE_ADAPTER": "SIMULATION ONLY. This run used an in-process fake. "
    "It is not evidence of AIStor compatibility, support or behavior.",
    "LOCAL_STAND_IN": "SIMULATION ONLY. This run used a test server on this machine. "
    "It is not evidence of AIStor compatibility, support or behavior.",
}


RUN_REASONS = {
    "COMPLETED": "all_scenarios_finished",
    "CANCELLED": "operator_cancelled",
    "INTERRUPTED": "process_stopped_before_finishing",
    "ABORTED": "preflight_refused",
}
SCENARIO_FACTS = {
    "S3-OBJ-CRUD-FAKE-001": {
        "title": "Framework object CRUD vertical slice",
        "capability_ids": ["S3-OBJECT-CRUD"],
        "operations": ["CreateBucket", "PutBucketTagging", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket"],
    },
    "S3-OBJ-CRUD-001": {
        "title": "Small object put, get, head and delete",
        "capability_ids": ["S3-OBJECT-CRUD"],
        "operations": ["CreateBucket", "PutBucketTagging", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket"],
    },
    "S3-BKT-PROBE-002": {
        "title": "Bucket ownership probe, tag after create",
        "capability_ids": ["S3-BUCKET-LIFECYCLE"],
        "operations": ["CreateBucket", "PutBucketTagging", "HeadBucket", "GetBucketTagging", "DeleteBucket"],
    },
    "S3-BKT-PROBE-001": {  # retired; kept so that its one real run can still be reconciled
        "title": "Bucket ownership probe",
        "capability_ids": ["S3-BUCKET-LIFECYCLE"],
        "operations": ["CreateBucket", "HeadBucket", "GetBucketTagging", "DeleteBucket"],
    },
}


def is_clean_pass(run: dict[str, Any]) -> bool:
    return (
        run.get("run_status") == "COMPLETED"
        and run.get("observed_test_outcome") == "PASS"
        and run.get("cleanup_outcome") in CLEAN_CLEANUP_OUTCOMES
        and run.get("evidence_status") == "COMPLETE"
        and bool(run.get("assertions"))
        and all(assertion["passed"] is True for assertion in run["assertions"])
    )


def build_report(
    state: dict[str, Any], profile: dict[str, Any], evidence: list[dict[str, Any]], registry: list[dict[str, Any]]
) -> dict[str, Any]:
    """Arrange engine state as report version 2 (schemas/run-v2.schema.json)."""
    limits = profile["environment"]["limits"]
    started = state["scenario_started_at_utc"]
    preflight = {"PASSED_FAKE_SIMULATION": "PASSED"}
    records = [_evidence_record(number, state, record) for number, record in enumerate(evidence, start=1)]
    return {
        "schema_version": 2,
        "notice": NOTICES.get(state["execution_target"]),
        "clean_pass": is_clean_pass(state),
        "run": {
            **{
                key: state[key]
                for key in (
                    "run_id", "run_status", "execution_target", "framework_version", "catalogue_revision",
                    "environment_name", "environment_profile_revision", "environment_profile_sha256",
                    "environment_disposition", "ownership_marker", "started_at_utc", "ended_at_utc",
                    "cleanup_outcome", "evidence_status", "reconciliations",
                )
            },
            **({"ownership_probe": state["ownership_probe"]} if "ownership_probe" in state else {}),
            "reason": RUN_REASONS[state["run_status"]],
            "client": None,
            "execution_profile": "smoke",
            "filters": [],
            "limits": {
                "max_concurrency": limits["max_workers"],
                "max_object_size_bytes": limits["max_object_size_bytes"],
                "request_timeout_seconds": limits["request_timeout_seconds"],
            },
            "change_reference": None,
        },
        "clusters": [
            {
                "alias": state["cluster_alias"],
                "expected_identity": state["expected_cluster_identity"],
                "observed_identity": state["observed_cluster_identity"],
                "identity_verification": preflight.get(
                    state["cluster_identity_preflight"], state["cluster_identity_preflight"]
                ),
                "aistor_version": state["aistor_version"],
                "aistor_build": None,
                "edition": None,
                "servers": state["server_count"],
                "drives": None,
                "identity_provider": "UNKNOWN",
                "kms_configured": None,
            }
        ],
        "scenarios": [
            {
                **SCENARIO_FACTS[state["scenario_id"]],
                **{
                    key: state[key]
                    for key in (
                        "scenario_id", "documented_support_status", "observed_test_outcome", "reason",
                        "cleanup_outcome", "cleanup_errors", "assertions", "required_permissions",
                        "missing_permissions",
                    )
                },
                "cluster_aliases": [state["cluster_alias"]],
                "test_identity_aliases": [state["test_identity_alias"]],
                "permission_preflight": preflight.get(state["permission_preflight"], state["permission_preflight"]),
                "documented_support_reference": None,
                "aws_parity": "UNKNOWN",  # needs a documented comparison and a real cluster (ADR-0005)
                "aws_parity_reference": None,
                "retained_resource_reasons": [
                    f"retained by policy: {record['resource_id']}"
                    for record in registry
                    if record["state"] == "RETAINED_INTENTIONALLY"
                ],
                "attempts": state["attempt"] if started else 0,
                "started_at_utc": started,
                "ended_at_utc": state["ended_at_utc"] if started else None,
                "evidence_ids": [record["evidence_id"] for record in records],
                "resource_ids": [record["resource_id"] for record in registry],
            }
        ],
        "evidence": records,
        "resource_registry": registry,
    }


def _evidence_record(number: int, state: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    result = {key: value for key, value in record.items() if key != "simulated_request_id"}
    if "simulated_request_id" in record:
        result["request_id"] = f"simulated-{record['simulated_request_id']}"
    return {**result, "evidence_id": f"e{number:05d}", "scenario_id": state["scenario_id"]}


def write_reports(
    output_dir: str | Path, report: dict[str, Any], known_secrets: tuple[str, ...] = ()
) -> tuple[Path, Path]:
    directory = Path(output_dir)
    report = sanitize(report, known_secrets)
    json_path = directory / "run.json"
    html_path = directory / "report.html"
    atomic_write_json(json_path, report)
    atomic_write_text(html_path, render_html(report))
    return json_path, html_path


def _table(headers: tuple[str, ...], rows: list[tuple[Any, ...]]) -> str:
    head = "".join(f"<th>{html.escape(header)}</th>" for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(cell))}</td>" for cell in row) + "</tr>" for row in rows
    )
    return f"<table><tr>{head}</tr>{body}</table>"


def _fields_table(record: dict[str, Any]) -> str:
    """Every field except tables shown separately; nested values as readable text."""
    rows = []
    for key, value in sorted(record.items()):
        if key == "assertions":
            continue
        if isinstance(value, dict):
            value = ", ".join(f"{name}: {child}" for name, child in sorted(value.items()))
        elif isinstance(value, list):
            value = ", ".join(str(item) for item in value) or "none"
        rows.append((key, "not recorded" if value is None else value))
    return _table(("Field", "Value"), rows)


def render_html(report: dict[str, Any]) -> str:
    parts = [
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>',
        "Simulated validation run" if report["notice"] else "Validation run",
        "</title><style>body{font-family:sans-serif;margin:2rem}table{border-collapse:collapse;margin-bottom:1.5rem}"
        "th,td{border:1px solid #767676;padding:.3rem .6rem;text-align:left}"
        ".notice{border:3px solid #a30000;padding:1rem;font-weight:bold}</style></head><body>",
    ]
    if report["notice"]:
        parts.append(f'<p class="notice">{html.escape(report["notice"])}</p>')
    parts.append("<h1>Validation run</h1>")
    parts.append(f"<p>Clean pass: <strong>{'yes' if report['clean_pass'] else 'NO'}</strong></p>")
    parts.append(_fields_table(report["run"]))
    for cluster in report["clusters"]:
        parts.append(f"<h2>Cluster {html.escape(str(cluster['alias']))}</h2>")
        parts.append(_fields_table(cluster))
    for scenario in report["scenarios"]:
        parts.append(f"<h2>Scenario {html.escape(str(scenario['scenario_id']))}</h2>")
        parts.append(_fields_table(scenario))
        parts.append("<h3>Assertions</h3>")
        parts.append(
            _table(
                ("Assertion", "Passed", "Expected", "Observed"),
                [(a["name"], a["passed"], a["expected"], a["observed"]) for a in scenario["assertions"]],
            )
        )
    parts.append("<h2>Registered resources</h2>")
    parts.append(
        _table(
            ("Type", "Name", "State"),
            [(r["resource_type"], r["name"], r["state"]) for r in report["resource_registry"]],
        )
    )
    parts.append("</body></html>\n")
    return "".join(parts)
