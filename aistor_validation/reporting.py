"""JSON and self-contained HTML reports, both rendered from one sanitized document."""

from __future__ import annotations

import html
import json
import shlex
from pathlib import Path
from typing import Any

from .atomicio import atomic_write_json, atomic_write_text
from .evidence import sanitize
from .runner import REAL_TARGET
from .scenarios import LOST, SCENARIOS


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
_HEAD_BUCKET = "aws s3api head-bucket --bucket {bucket}"
_LIST_UPLOADS = "aws s3api list-multipart-uploads --bucket {bucket} --prefix {key}"
_LIST_VERSIONS = "aws s3api list-object-versions --bucket {bucket} --prefix {key}"
_HEAD_OBJECT = "aws s3api head-object --bucket {bucket} --key {key}"
COMMANDS = {
    # CLUSTER is an mc alias that uses the credential in the column "Sent as".
    "CreateServiceAccount": ("mc admin accesskey create CLUSTER [USER] --access-key {key} --expiry-duration TIME [--policy POLICY.json]",),
    "RemoveServiceAccount": ("mc admin accesskey rm CLUSTER {key}",),
    "InspectAccessKey": ("mc admin accesskey ls CLUSTER --self", "mc admin accesskey info CLUSTER {key}"),
    "ListAccessKeys": ("mc admin accesskey ls CLUSTER [USER]",),
    "AttachPolicy": ("mc admin policy attach CLUSTER {bucket} --user {bucket}",),
    "AssumeRole": ("aws sts assume-role --role-arn ROLE --role-session-name avf --duration-seconds 900 [--policy file://POLICY.json]",),
    "CreateBucket": ("aws s3api create-bucket --bucket {bucket}",),
    "PutBucketTagging": ("aws s3api put-bucket-tagging --bucket {bucket} --tagging 'TagSet=[{{Key=avf-ownership-marker,Value=MARKER}}]'",),
    "ListBuckets": ("aws s3api list-buckets",),
    "PutBucketPolicy": ("aws s3api put-bucket-policy --bucket {bucket} --policy file://POLICY.json",),
    "DeleteBucketPolicy": ("aws s3api delete-bucket-policy --bucket {bucket}",),
    "InspectBucket": (_HEAD_BUCKET, "aws s3api get-bucket-tagging --bucket {bucket}"),
    "DeleteBucket": ("aws s3api delete-bucket --bucket {bucket}",),
    "PutObject": ("aws s3api put-object --bucket {bucket} --key {key} --body FILE --metadata test-run-id=RUN,avf-ownership-marker=MARKER",),
    "CopyObject": ("aws s3api copy-object --bucket {bucket} --key {key} --copy-source BUCKET/KEY",),
    "PutObjectTagging": ("aws s3api put-object-tagging --bucket {bucket} --key {key} --tagging 'TagSet=[{{Key=NAME,Value=VALUE}}]'",),
    "GetObjectTagging": ("aws s3api get-object-tagging --bucket {bucket} --key {key}",),
    "DeleteObjectTagging": ("aws s3api delete-object-tagging --bucket {bucket} --key {key}",),
    "ListObjectsV2": ("aws s3api list-objects-v2 --bucket {bucket}",),
    "ListObjects": ("aws s3api list-objects --bucket {bucket}",),
    "GetBucketPolicy": ("aws s3api get-bucket-policy --bucket {bucket}",),
    "CreateMultipartUpload": ("aws s3api create-multipart-upload --bucket {bucket} --key {key}",),
    "UploadPart": ("aws s3api upload-part --bucket {bucket} --key {key} --upload-id ID --part-number N --body FILE",),
    "CompleteMultipartUpload": (
        "aws s3api complete-multipart-upload --bucket {bucket} --key {key} --upload-id ID --multipart-upload file://PARTS.json",
    ),
    "DeleteObjects": ("aws s3api delete-objects --bucket {bucket} --delete 'Objects=[{{Key=NAME}},{{Key=NAME}}]'",),
    "UploadPartCopy": (
        "aws s3api upload-part-copy --bucket {bucket} --key {key} --upload-id ID --part-number N --copy-source BUCKET/KEY "
        "--copy-source-range bytes=FIRST-LAST",
    ),
    "PresignedGetObject": ("aws s3 presign s3://BUCKET/KEY --expires-in SECONDS", "curl LINK"),
    "PresignedPutObject": ("curl --upload-file FILE LINK",),
    "AbortMultipartUpload": ("aws s3api abort-multipart-upload --bucket {bucket} --key {key} --upload-id ID",),
    "ListParts": ("aws s3api list-parts --bucket {bucket} --key {key} --upload-id ID",),
    "ListMultipartUploads": (_LIST_UPLOADS,),
    "InspectUpload": (_HEAD_BUCKET, "aws s3api get-bucket-tagging --bucket {bucket}", _LIST_UPLOADS),
    "GetObject": ("aws s3api get-object --bucket {bucket} --key {key} FILE",),
    "HeadObject": (_HEAD_OBJECT,),
    "InspectObject": (_HEAD_OBJECT,),
    "DeleteObject": ("aws s3api delete-object --bucket {bucket} --key {key}",),
    "PutBucketVersioning": ("aws s3api put-bucket-versioning --bucket {bucket} --versioning-configuration Status=Enabled",),
    "GetBucketVersioning": ("aws s3api get-bucket-versioning --bucket {bucket}",),
    "ListObjectVersions": (_LIST_VERSIONS,),
    "GetObjectVersion": ("aws s3api get-object --bucket {bucket} --key {key} --version-id ID FILE",),
    "HeadObjectVersion": (f"{_HEAD_OBJECT} --version-id ID",),
    "DeleteObjectVersion": ("aws s3api delete-object --bucket {bucket} --key {key} --version-id ID",),
    "GetBucketTagging": ("aws s3api get-bucket-tagging --bucket {bucket}",),
    "GetBucketReplication": ("aws s3api get-bucket-replication --bucket {bucket}",),
    "PutObjectVersionTagging": ("aws s3api put-object-tagging --bucket {bucket} --key {key} --version-id ID --tagging 'TagSet=[{{Key=NAME,Value=VALUE}}]'",),
    "GetObjectVersionTagging": ("aws s3api get-object-tagging --bucket {bucket} --key {key} --version-id ID",),
    "InspectReplicated": ("aws s3api get-bucket-tagging --bucket {bucket}", _LIST_VERSIONS, f"{_HEAD_OBJECT} --version-id ID"),
    "InspectVersions": (_HEAD_BUCKET, "aws s3api get-bucket-tagging --bucket {bucket}", _LIST_VERSIONS, f"{_HEAD_OBJECT} --version-id ID"),
}
CHECKS = {LOST.name: LOST, **{check.name: check for scenario in SCENARIOS.values() for check in scenario.checks}}
PARITY = {"SAME": "same", "DIFFERENT": "different; needs review"}
STYLE = (
    "body{font-family:sans-serif;margin:2rem;color:#1a1a1a;background:#fff;line-height:1.45}"
    "table{border-collapse:collapse;margin-bottom:1.5rem;font-size:.9rem}"
    "th,td{border:1px solid #767676;padding:.3rem .6rem;text-align:left;vertical-align:top;overflow-wrap:anywhere}"
    "th{background:#eee}code{white-space:pre-wrap}small{font-weight:normal}"
    "pre{background:#f6f6f6;border:1px solid #ccc;padding:.6rem;overflow-x:auto}tr.check{background:#e8f5e9}tr.error{background:#fff4d6}tr.bad{background:#fde0de}"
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
    scenario = SCENARIOS[state["scenario_id"]]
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
            **{key: state[key] for key in ("ownership_probe", "peer_ownership_probe", "high_risk_confirmation", "policies", "replication_recovery", "replication_arrivals", "temporary_logins", "identity_cleanup", "access_changes") if key in state},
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
            },
            *([_peer_cluster(state["peer"])] if "peer" in state else []),
        ],
        "scenarios": [
            {
                "title": scenario.title,
                "capability_ids": list(scenario.capability_ids),
                "operations": list(scenario.operations),
                **{
                    key: state[key]
                    for key in (
                        "scenario_id", "documented_support_status", "observed_test_outcome", "reason",
                        "cleanup_outcome", "cleanup_errors", "assertions", "required_permissions",
                        "missing_permissions",
                    )
                },
                "cluster_aliases": [state["cluster_alias"], *([state["peer"]["alias"]] if "peer" in state else [])],
                "test_identity_aliases": [state["test_identity_alias"]],
                "permission_preflight": preflight.get(state["permission_preflight"], state["permission_preflight"]),
                "documented_support_reference": None,
                **_parity(state),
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


def _peer_cluster(peer: dict[str, Any]) -> dict[str, Any]:
    return {
        "alias": peer["alias"], "expected_identity": peer["expected_identity"], "observed_identity": peer["observed_cluster_identity"],
        "identity_verification": "PASSED" if peer["identity_matches"] else "FAILED", "aistor_version": peer["aistor_version"],
        "aistor_build": None, "edition": None, "servers": peer["server_count"], "drives": None, "identity_provider": "UNKNOWN",
        "kms_configured": None,
    }


def _parity(state: dict[str, Any]) -> dict[str, Any]:
    """Compared with AWS documentation, and only from a real cluster (ADR-0005)."""
    scenario = SCENARIOS[state["scenario_id"]]
    url = scenario.aws_reference
    outcome = (state["observed_test_outcome"], state["reason"])
    parity = {
        ("PASS", "scenario_assertions_passed"): "SAME",
        ("FAIL", "assertion_failed"): "DIFFERENT",
    }.get(outcome, "UNKNOWN")
    whole = state["run_status"] == "COMPLETED" and state["evidence_status"] == "COMPLETE"
    if state["execution_target"] != REAL_TARGET or not whole or not url or parity == "UNKNOWN":
        return {"aws_parity": "UNKNOWN", "aws_parity_reference": None}
    reference = {"url": url, "accessed_on": scenario.sources_read_on, "applies_to": "AWS S3 documentation; other pages per check"}
    return {"aws_parity": parity, "aws_parity_reference": reference}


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
        if key in ("assertions", "policies"):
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
    if not key:  # a listing of the whole bucket
        templates = [t.removesuffix(" --prefix {key}") for t in templates]
    return "\n".join(t.format(bucket=shlex.quote(bucket), key=shlex.quote(key)) for t in templates)


def _steps(evidence: list[dict[str, Any]]) -> str:
    """Requests and checks in the order they happened."""
    rows, waiting, number = [], None, 0
    several = len({record.get("cluster_alias") for record in evidence}) > 1

    def row(kind: str, record: dict[str, Any], what: str, answer: str) -> None:
        nonlocal number
        number += 1
        cells = [str(number), str(record.get("timestamp_utc", ""))[11:23], record.get("user", ""), what,
                 (f"{record.get('cluster_alias')}: " if several else "") + str(record.get("resource_reference", "")), answer,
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
            what = f"Check: {check_text(record['assertion']['name'])}"
            row("check" if passed else "bad", record, what, "passed" if passed else "FAILED")
            continue
        failed = status == "ERROR"
        answer = " ".join(str(record[k]) for k in ("http_status", "error_code", "error_type") if record.get(k) is not None)
        row("error" if failed else "ok", record, operation, answer or str(status).lower())
    if waiting:
        row("bad", waiting, waiting.get("operation"), "no result recorded")
    head = "".join(
        f"<th>{h}</th>" for h in ("#", "Time (UTC)", "Sent as", "Request or check", "Bucket / object", "Answer", "ms", "Request ID",
                                  "Same request with the AWS CLI")
    )
    return f"<table><tr>{head}</tr>{''.join(rows)}</table>"


def _policies(policies: list[dict[str, Any]] | None) -> str:
    if policies is None:
        return "<p>This run did not read which policies were attached to the bucket or to the test user.</p>"
    parts = ["<p>No test attaches or changes a policy yet. This is what the cluster reported during the run. Values that look like secrets are replaced with [REDACTED].</p>"]
    for policy in policies:
        whose = (f"User {policy['name']}" if policy["name"] != "test user" else "Test user") if policy["attached_to"] == "user" else f"Bucket {policy['name']}"
        text = {
            "ATTACHED": "policy in force" if policy["attached_to"] == "user" else "a policy is attached",
            "NONE": "no policy is attached",
        }.get(policy["status"], f"could not be read ({policy['detail']})")
        parts.append(f"<h3>{html.escape(whose)}: {html.escape(text)}</h3>")
        if policy["document"] is not None:
            parts.append(f"<pre>{html.escape(json.dumps(policy['document'], indent=2, sort_keys=True))}</pre>")
    return "".join(parts)


def check_text(name: str) -> str:
    return CHECKS[name].text if name in CHECKS else str(name).replace("_", " ")


CHECK_LOGIN = "Make sure that the login avf-replica is enabled on the second cluster. The tool that disables it may have been stopped."
FINISH_IDENTITY = (
    "The user, group and policies of this run may still be there. If tools/identity_changes.py still runs, stop it with Ctrl-C and wait "
    "for its last message. Unless that says that everything is removed, run the tool with --finish."
)


def checks_by_hand(state: dict[str, Any]) -> str | None:
    """What the operator has to look at after a run whose second tool did not confirm the end."""
    if state.get("identity_cleanup") == "NOT_CONFIRMED":
        return FINISH_IDENTITY
    return CHECK_LOGIN if state.get("reason") == "outage_not_as_planned" else None
RECOVERY = {
    "BY_ITSELF": "the replication recovered by itself",
    "AFTER_ASKING": "the changes arrived only after the first cluster was asked about the files. Files that nobody reads may wait much longer",
    "INCOMPLETE": "not all changes arrived",
}


def outcome_html(value: str | None) -> str:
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
    recovery = RECOVERY.get(report["run"].get("replication_recovery"))
    if recovery:
        parts.append(f"<p>After the outage: <strong>{html.escape(recovery)}</strong></p>")
    if arrivals := report["run"].get("replication_arrivals"):
        parts.append("<h2>When the changes arrived, in seconds after the outage</h2>")
        parts.append(_table(
            ("Change", "Last found missing", "First seen", "Was the first cluster asked before?"),
            [(a["change"], "never" if a["missing_after_seconds"] is None else a["missing_after_seconds"],
              "not seen" if a["seen_after_seconds"] is None else a["seen_after_seconds"],
              "" if a["seen_after_seconds"] is None else "yes" if a["asked"] else "no") for a in arrivals],
        ))
    if changes := report["run"].get("access_changes"):
        parts.append("<h2>When access stopped, in seconds after the change</h2><p>Each credential was tried once per second on a new "
                     "connection. The cluster has several servers behind one address, and it is not certain that each of them was asked.</p>")
        parts.append(_table(
            ("Change", "Credential", "Should then", "Last accepted", "Last answer", "Requests"),
            [(c["change"], c["tried"], c["expected"], "never" if c["last_accepted_after_seconds"] is None else c["last_accepted_after_seconds"],
              c["last_answer"], c["requests"]) for c in changes],
        ))
    if logins := report["run"].get("temporary_logins"):
        parts.append("<h2>Temporary logins</h2><p>They cannot be deleted one by one. Each that was given stops by itself, at the latest at this time:</p>")
        parts.append(_table(("Login", "Answer", "Ends before (UTC)"), [(login["user"], login["answer"], login["ends_before_utc"]) for login in logins]))
    for scenario in report["scenarios"]:
        parts.append(f"<h2>{html.escape(str(scenario.get('title', 'Scenario')))} <small>{html.escape(str(scenario['scenario_id']))}</small></h2>")
        parts.append(
            f"<p>Test: {outcome_html(scenario.get('observed_test_outcome'))} ({html.escape(check_text(str(scenario.get('reason'))))}). "
            f"Cleanup: {outcome_html(scenario.get('cleanup_outcome'))}.</p>"
        )
        if by_hand := checks_by_hand({**report["run"], "reason": scenario.get("reason")}):
            parts.append(f"<p><strong>{html.escape(by_hand)}</strong></p>")
        known = SCENARIOS.get(scenario["scenario_id"])
        if known:
            parts.append(f"<h3>What this test is about</h3><p>{html.escape(known.about)}</p><p>{html.escape(known.limits)}</p>")
        parts.append(f"<p>Compared with AWS documentation: <strong>{PARITY.get(scenario.get('aws_parity'), 'not compared')}</strong></p>")
        parts.append("<h3>What was checked</h3>")
        parts.append(
            _table(
                ("Check", "Result", "Expected", "Observed", "Name", "AWS documentation"),
                [
                    (check_text(a["name"]), "passed" if a["passed"] is True else "FAILED", a["expected"], a["observed"], a["name"],
                     (CHECKS[a["name"]].source if a["name"] in CHECKS else None) or "not cited")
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
        "checks decide. Options of a request, such as a byte range, are not shown yet. The run's check of the cluster's identity is not listed. "
        "\"Sent as\" is empty for the framework's own user.</p>"
    )
    parts.append(_steps(report.get("evidence", [])))
    parts.append("<h2>Access and policies</h2>")
    parts.append(_policies(report["run"].get("policies")))
    parts.append("<p>The test user needs these permissions:</p>")
    for scenario in report["scenarios"]:
        items = "".join(f"<li><code>{html.escape(str(p))}</code></li>" for p in scenario.get("required_permissions", []))
        parts.append(f"<ul>{items}</ul>")
    parts.append("<h2>Registered resources</h2>")
    parts.append(
        _table(
            ("Cluster", "Type", "Name", "State"),
            [(r.get("cluster_alias", ""), r["resource_type"], r["name"], r["state"]) for r in report["resource_registry"]],
        )
    )
    parts.append("<details><summary>All recorded fields</summary>")
    parts.append("<h3>Run</h3>" + _fields_table(report["run"]))
    for name in ("clusters", "scenarios"):
        for record in report[name]:
            parts.append(f"<h3>{name[:-1].capitalize()}</h3>" + _fields_table(record))
    parts.append("</details></body></html>\n")
    return "".join(parts)
