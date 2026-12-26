"""JSON and self-contained HTML reports, both rendered from one sanitized document."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any

from .atomicio import atomic_write_json, atomic_write_text
from .evidence import sanitize


CLEAN_CLEANUP_OUTCOMES = {"SUCCEEDED", "NOT_REQUIRED"}
FAKE_NOTICE = (
    "SIMULATION ONLY. This run used an in-process fake. "
    "It is not evidence of AIStor compatibility, support or behavior."
)


def is_clean_pass(run: dict[str, Any]) -> bool:
    return run.get("observed_test_outcome") == "PASS" and run.get("cleanup_outcome") in CLEAN_CLEANUP_OUTCOMES


def write_reports(
    output_dir: str | Path,
    run_result: dict[str, Any],
    evidence: list[dict[str, Any]],
    registry: list[dict[str, Any]],
    known_secrets: tuple[str, ...] = (),
) -> tuple[Path, Path]:
    directory = Path(output_dir)
    report = sanitize(
        {
            "schema_version": 1,
            "notice": FAKE_NOTICE if run_result.get("execution_target") == "FAKE_ADAPTER" else None,
            "clean_pass": is_clean_pass(run_result),
            "run": run_result,
            "evidence": evidence,
            "resource_registry": registry,
        },
        known_secrets,
    )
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


def render_html(report: dict[str, Any]) -> str:
    run = report["run"]
    scalars = [(key, value) for key, value in sorted(run.items()) if not isinstance(value, (list, dict))]
    lists = [
        (key, ", ".join(str(item) for item in run[key]) or "none")
        for key in ("cleanup_errors", "missing_permissions", "required_permissions")
        if key in run
    ]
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
    parts.append(_table(("Field", "Value"), scalars + lists))
    parts.append("<h2>Assertions</h2>")
    parts.append(
        _table(
            ("Assertion", "Passed", "Expected", "Observed"),
            [(a["name"], a["passed"], a["expected"], a["observed"]) for a in run.get("assertions", [])],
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
