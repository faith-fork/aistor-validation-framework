"""Stable JSON and self-contained HTML report writers."""

from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any


def write_reports(
    output_dir: str | Path,
    run_result: dict[str, Any],
    evidence: list[dict[str, Any]],
    registry: list[dict[str, Any]],
) -> tuple[Path, Path]:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    report = {
        "schema_version": 1,
        "run": run_result,
        "evidence": evidence,
        "resource_registry": registry,
    }
    json_path = directory / "run.json"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    rows = []
    for key in ("run_id", "execution_target", "scenario_id", "observed_test_outcome", "cleanup_outcome", "reason"):
        value = html.escape(str(run_result.get(key, "")))
        rows.append(f"<tr><th>{html.escape(key)}</th><td>{value}</td></tr>")
    html_text = "<!doctype html>\n<html lang=\"en\"><meta charset=\"utf-8\"><title>Validation run</title>\n"
    html_text += "<body><h1>Validation run</h1><table>" + "".join(rows) + "</table></body></html>\n"
    html_path = directory / "report.html"
    html_path.write_text(html_text, encoding="utf-8")
    return json_path, html_path
