"""JSON and self-contained HTML reports, both rendered from one sanitized document."""

from __future__ import annotations

import html
import shlex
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

_HEAD_BUCKET = "aws s3api head-bucket --bucket {bucket}"
_HEAD_OBJECT = "aws s3api head-object --bucket {bucket} --key {key}"
COMMANDS = {
    "CreateBucket": ("aws s3api create-bucket --bucket {bucket}",),
    "PutBucketTagging": ("aws s3api put-bucket-tagging --bucket {bucket} --tagging 'TagSet=[{{Key=avf-ownership-marker,Value=MARKER}}]'",),
    "InspectBucket": (_HEAD_BUCKET, "aws s3api get-bucket-tagging --bucket {bucket}"),
    "DeleteBucket": ("aws s3api delete-bucket --bucket {bucket}",),
    "PutObject": ("aws s3api put-object --bucket {bucket} --key {key} --body FILE --metadata test-run-id=RUN,avf-ownership-marker=MARKER",),
    "GetObject": ("aws s3api get-object --bucket {bucket} --key {key} FILE",),
    "HeadObject": (_HEAD_OBJECT,),
    "InspectObject": (_HEAD_OBJECT,),
    "DeleteObject": ("aws s3api delete-object --bucket {bucket} --key {key}",),
}
_OBJECT_ABOUT = (
    "Can an application store a small file, read it back unchanged, see its details, and delete it? The test creates its "
    "own bucket, stores one text file of about 30 bytes, reads it back and compares it, checks its size and metadata, "
    "deletes it, and then deletes the bucket.",
    "It does not cover large files, versioning, policies, encryption or replication.",
)
_PROBE_LIMIT = "It does not cover objects. A failure means that the framework's own safety rule does not work here, not that AIStor is faulty."
ABOUT = {
    "S3-OBJ-CRUD-FAKE-001": _OBJECT_ABOUT,
    "S3-OBJ-CRUD-001": _OBJECT_ABOUT,
    "S3-BKT-PROBE-002": (
        "Can the framework prove which buckets it created, so that it never deletes someone else's? The test creates one "
        "empty bucket, tags it, reads the tag back, tries to create the same bucket again, which must be refused, and "
        "then deletes it.",
        _PROBE_LIMIT,
    ),
    "S3-BKT-PROBE-001": (
        "Does the cluster store a tag that is sent together with the request to create a bucket? This test was replaced "
        "by S3-BKT-PROBE-002.",
        _PROBE_LIMIT,
    ),
}
CHECKS = {
    "get_object_payload_matches": "The content read back is the content that was stored (SHA-256)",
    "head_content_length_matches": "The reported size is right",
    "head_metadata_matches": "The metadata was kept",
    "head_ownership_marker_matches": "The ownership marker was kept",
    "delete_object_removed_payload": "The object is gone after the delete",
    "tag_set_after_create_is_stored": "The bucket tag was stored",
    "repeated_create_conflicts": "Creating the same bucket again is refused",
    "delete_bucket_removed_it": "The bucket is gone after the delete",
}
STYLE = (
    "body{font-family:sans-serif;margin:2rem;color:#1a1a1a;background:#fff;line-height:1.45}"
    "table{border-collapse:collapse;margin-bottom:1.5rem;font-size:.9rem}"
    "th,td{border:1px solid #767676;padding:.3rem .6rem;text-align:left;vertical-align:top;overflow-wrap:anywhere}"
    "th{background:#eee}code{white-space:pre-wrap}small{font-weight:normal}"
    "tr.check{background:#e8f5e9}tr.error{background:#fff4d6}tr.bad{background:#fde0de}"
    "strong.ok{color:#0b6623}strong.bad{color:#a30000}strong.unsure{color:#7a4b00}"
    ".notice{border:3px solid #a30000;padding:1rem;font-weight:bold}"
)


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


def _command(record: dict[str, Any]) -> str:
    """AWS CLI commands for the same request, so that a reader can recognize and repeat it."""
    templates = COMMANDS.get(record.get("operation"))
    if not templates:
        return ""
    bucket, _, key = str(record.get("resource_reference", "")).partition("/")
    return "\n".join(t.format(bucket=shlex.quote(bucket), key=shlex.quote(key)) for t in templates)


def _steps(evidence: list[dict[str, Any]]) -> str:
    """Requests and checks in the order they happened."""
    rows, waiting, number = [], None, 0

    def row(kind: str, record: dict[str, Any], what: str, answer: str) -> None:
        nonlocal number
        number += 1
        cells = [str(number), str(record.get("timestamp_utc", ""))[11:23], what, record.get("resource_reference", ""), answer,
                 record.get("elapsed_ms", ""), record.get("request_id", "")]
        body = "".join(f"<td>{html.escape(str(cell))}</td>" for cell in cells)
        command = _command(record)
        if command:
            body += f"<td><code>{html.escape(command)}</code></td>"
        else:
            body += "<td></td>"
        rows.append(f'<tr class="{kind}">{body}</tr>')

    for record in evidence:
        operation, status = record.get("operation", "unknown"), record.get("status", "unknown")
        if waiting and (operation, record.get("resource_reference")) != (
            waiting.get("operation"), waiting.get("resource_reference")
        ):
            row("bad", waiting, waiting.get("operation"), "no result recorded")
            waiting = None
        if status == "STARTED":
            waiting = record
            continue
        waiting = None
        if "assertion" in record:
            passed = record["assertion"]["passed"] is True
            what = f"Check: {_plain(record['assertion']['name'])}"
            row("check" if passed else "bad", record, what, "passed" if passed else "FAILED")
            continue
        failed = status == "ERROR"
        answer = " ".join(str(record[k]) for k in ("http_status", "error_code", "error_type") if record.get(k) is not None)
        row("error" if failed else "ok", record, operation, answer or str(status).lower())
    if waiting:
        row("bad", waiting, waiting.get("operation"), "no result recorded")
    head = "".join(
        f"<th>{h}</th>" for h in ("#", "Time (UTC)", "Request or check", "Bucket / object", "Answer", "ms", "Request ID",
                                  "Same request with the AWS CLI")
    )
    return f"<table><tr>{head}</tr>{''.join(rows)}</table>"


def _plain(name: str) -> str:
    return CHECKS.get(name, str(name).replace("_", " "))


def _outcome(value: str | None) -> str:
    kind = {"PASS": "ok", "SUCCEEDED": "ok", "NOT_REQUIRED": "ok", "FAIL": "bad", "FAILED": "bad", "ERROR": "bad"}
    return f'<strong class="{kind.get(value, "unsure")}">{html.escape(str(value))}</strong>'


def render_html(report: dict[str, Any]) -> str:
    title = "Simulated validation run" if report["notice"] else "Validation run"
    parts = [f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>{title}</title><style>{STYLE}</style></head><body>']
    if report["notice"]:
        parts.append(f'<p class="notice">{html.escape(report["notice"])}</p>')
    parts.append("<h1>Validation run</h1>")
    parts.append(f"<p>Clean pass: <strong>{'yes' if report['clean_pass'] else 'NO'}</strong></p>")
    for cluster in report["clusters"]:
        parts.append(
            f"<p>Cluster <strong>{html.escape(str(cluster['alias']))}</strong>, AIStor release "
            f"<strong>{html.escape(str(cluster.get('aistor_version') or 'unknown'))}</strong></p>"
        )
    for scenario in report["scenarios"]:
        parts.append(f"<h2>{html.escape(str(scenario.get('title', 'Scenario')))} <small>{html.escape(str(scenario['scenario_id']))}</small></h2>")
        parts.append(
            f"<p>Test: {_outcome(scenario.get('observed_test_outcome'))} ({html.escape(_plain(str(scenario.get('reason'))))}). "
            f"Cleanup: {_outcome(scenario.get('cleanup_outcome'))}.</p>"
        )
        about = ABOUT.get(scenario["scenario_id"], ())
        if about:
            parts.append("<h3>What this test is about</h3>" + "".join(f"<p>{html.escape(text)}</p>" for text in about))
        parts.append("<h3>What was checked</h3>")
        parts.append(
            _table(
                ("Check", "Result", "Expected", "Observed", "Name"),
                [
                    (_plain(a["name"]), "passed" if a["passed"] is True else "FAILED", a["expected"], a["observed"], a["name"])
                    for a in scenario["assertions"]
                ],
            )
            if scenario["assertions"]
            else "<p>No check was reached.</p>"
        )
    parts.append("<h2>What was done, in order</h2>")
    parts.append(
        "<p>The framework sends these requests with boto3, not with the AWS CLI. The commands show the same operation "
        "and need your own <code>--endpoint-url</code> and credential. An error can be the expected answer: the "
        "checks decide. The run's check of the cluster's identity is not listed.</p>"
    )
    parts.append(_steps(report.get("evidence", [])))
    parts.append("<h2>Access and policies</h2>")
    parts.append(
        "<ul><li><strong>Bucket policy:</strong> this framework version never sets one, and does not read whether one is "
        "attached.</li><li><strong>User policy:</strong> not read from the cluster, so it is not shown here.</li></ul>"
        "<p>The test user needs these permissions:</p>"
    )
    for scenario in report["scenarios"]:
        items = "".join(f"<li><code>{html.escape(str(p))}</code></li>" for p in scenario.get("required_permissions", []))
        parts.append(f"<ul>{items}</ul>")
    parts.append("<h2>Registered resources</h2>")
    parts.append(
        _table(
            ("Type", "Name", "State"),
            [(r["resource_type"], r["name"], r["state"]) for r in report["resource_registry"]],
        )
    )
    parts.append("<details><summary>All recorded fields</summary>")
    parts.append("<h3>Run</h3>" + _fields_table(report["run"]))
    for name in ("clusters", "scenarios"):
        for record in report[name]:
            parts.append(f"<h3>{name[:-1].capitalize()}</h3>" + _fields_table(record))
    parts.append("</details></body></html>\n")
    return "".join(parts)
