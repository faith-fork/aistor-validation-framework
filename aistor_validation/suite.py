"""All tests in a row, each as its own run, with one summary page.

Every test keeps its own run directory, ownership records and evidence, so a problem in one cannot affect
the cleanup of another. The summary only repeats what those runs recorded.
"""

from __future__ import annotations

import html
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .atomicio import atomic_write_json, atomic_write_text, fsync_directory
from .engine import RunConflict, RunEngine, validate_run_id
from .evidence import sanitize
from .known_differences import fails_only_as_known, note as known_note
from .reporting import CLEAN_CLEANUP_OUTCOMES, PARITY, STYLE, check_text, outcome_html
from .scenarios import CANCEL_ID, OBJECT_ID, PROBE_ID, SCENARIOS


SUMMARY_VERSION = 1
CANCELLED = "cancelled by the operator"
MAX_ID_LENGTH = 40  # the test's ID is added to it to make each run ID
FIRST = (PROBE_ID, OBJECT_ID, CANCEL_ID)  # the others rely on what these show


def scenarios_to_run(simulated: bool) -> list[str]:
    """Tests with a risk are left out: each run needs a confirmation of its own, and some another profile or a second tool."""
    allowed = [name for name, s in SCENARIOS.items()
               if s.steps and s.on_real_cluster and s.risk is None and (s.in_fake or not simulated)]
    return [name for name in FIRST if name in allowed] + [name for name in allowed if name not in FIRST]


def validate_summary_id(summary_id: str, known_secrets: tuple[str, ...] = ()) -> str:
    if len(validate_run_id(summary_id, known_secrets)) > MAX_ID_LENGTH:
        raise RunConflict(f"the summary ID must have at most {MAX_ID_LENGTH} characters")
    return summary_id


def run_id_for(summary_id: str, scenario_id: str) -> str:
    return f"{summary_id}-{scenario_id.lower()}"


def run_all(
    *,
    summary_id: str,
    output_root: Path,
    simulated: bool,
    make_engine: Callable[[str, str, str], RunEngine],  # scenario ID, run ID, run ID of the probe
    execute: Callable[[RunEngine], dict[str, Any]],
    cancelled: Callable[[], bool] = lambda: False,
    note: Callable[[str], None],
    known_secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    directory = output_root / summary_id
    if directory.exists() or directory.is_symlink():
        raise RunConflict("this summary ID was already used; choose a new one")
    waiting = scenarios_to_run(simulated)
    summary: dict[str, Any] = {
        "schema_version": SUMMARY_VERSION, "summary_id": summary_id, "started_at_utc": now(), "stopped_because": None,
        "runs": [], "not_run": [],
    }

    def save(stopped_because: str | None = None, started: str | None = None) -> None:
        summary["stopped_because"] = stopped_because
        left = [_not_run(name, stopped_because or "not reached yet") for name in waiting]
        if started and not stopped_because:  # what a reader finds if this process is killed
            left[0]["reason"] = f"started; if run-all is no longer running, reconcile the run {started}"
        _write(directory, _finished({**summary, "not_run": [*summary["not_run"], *left]}, bool(waiting)), known_secrets)

    while waiting:
        if cancelled():  # between two tests, or while the last one was cleaning up
            if not summary["runs"]:
                raise KeyboardInterrupt  # nothing ran, so there is nothing to sum up
            save(CANCELLED)
            break
        scenario_id = waiting[0]
        scenario = SCENARIOS[scenario_id]
        passed = {run["scenario_id"] for run in summary["runs"] if run["clean_pass"]}
        if scenario.needs and scenario.needs not in passed:
            summary["not_run"].append(_not_run(waiting.pop(0), f"{scenario.needs} did not pass"))
            save()
            continue
        engine = make_engine(scenario_id, run_id_for(summary_id, scenario_id), run_id_for(summary_id, PROBE_ID))
        if summary["runs"]:
            save(started=engine.run_id)
        try:
            execute(engine)
            report, digest = engine.finished_report()
        except BaseException:
            # The run itself is recovered with reconcile. Without any earlier run there is nothing to sum up.
            if summary["runs"]:
                save(f"{scenario_id} did not finish; reconcile the run {engine.run_id}, if it exists")
            raise
        waiting.pop(0)
        run = run_entry(report, digest)
        summary["runs"].append(run)
        add_facts(summary, report)
        note(f"{run['scenario_id']}: {run['observed_test_outcome']}, cleanup {run['cleanup_outcome']}")
        reason = _why_stop(run)
        save(reason)
        if reason:
            break
    return _finished({**summary, "not_run": summary["not_run"] + [_not_run(n, summary["stopped_because"]) for n in waiting]},
                     bool(waiting))


def _why_stop(run: dict[str, Any]) -> str | None:
    if run["run_status"] != "COMPLETED":
        return f"{run['scenario_id']} was {run['run_status'].lower()}: {run['reason']}"
    if run["cleanup_outcome"] not in CLEAN_CLEANUP_OUTCOMES:
        return f"{run['scenario_id']} left something behind; reconcile the run {run['run_id']} first"
    if run["scenario_id"] == PROBE_ID and not run["clean_pass"]:
        return "the ownership probe did not pass, so nothing else may run"
    return None


def _finished(summary: dict[str, Any], unfinished: bool) -> dict[str, Any]:
    runs = summary["runs"]
    return {
        **summary,
        "updated_at_utc": now(),
        **completeness(runs, unfinished or bool(summary["not_run"])),
    }


def completeness(runs: list[dict[str, Any]], missing: bool) -> dict[str, bool]:
    complete = not missing and all(run["run_status"] == "COMPLETED" for run in runs)
    return {"complete": complete, "all_passed": complete and all(run["clean_pass"] for run in runs)}


def _not_run(scenario_id: str, reason: str | None) -> dict[str, Any]:
    return {"scenario_id": scenario_id, "title": SCENARIOS[scenario_id].title, "reason": reason}


def common_facts(report: dict[str, Any]) -> dict[str, Any]:
    """The same for every completed run: the engine refuses a probe from another cluster or release."""
    run, cluster = report["run"], report["clusters"][0]
    return {
        "notice": report["notice"],
        **{key: run[key] for key in ("execution_target", "framework_version", "catalogue_revision", "environment_profile_sha256")},
        "cluster": {key: cluster[key] for key in ("alias", "observed_identity", "aistor_version")},
    }


def add_facts(summary: dict[str, Any], report: dict[str, Any]) -> None:
    """Keep what the first run found. A run that could not check the target knows less, not better."""
    facts = common_facts(report)
    known = summary.get("cluster", facts["cluster"])
    summary.update({**facts, "cluster": {key: facts["cluster"][key] if known[key] is None else known[key] for key in known}})


def run_entry(report: dict[str, Any], manifest_sha256: str) -> dict[str, Any]:
    run, scenario = report["run"], report["scenarios"][0]
    assertions = scenario["assertions"]
    return {
        "scenario_id": scenario["scenario_id"], "title": scenario["title"], "run_id": run["run_id"],
        "run_status": run["run_status"], "clean_pass": report["clean_pass"],
        **{key: scenario[key] for key in ("observed_test_outcome", "reason", "aws_parity", "cleanup_outcome")},
        "checks_planned": len(SCENARIOS[scenario["scenario_id"]].checks),
        "checks_passed": sum(a["passed"] is True for a in assertions),
        "failed_checks": [{k: a[k] for k in ("name", "expected", "observed")} for a in assertions if a["passed"] is not True],
        "manifest_sha256": manifest_sha256,
    }


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _write(directory: Path, summary: dict[str, Any], known_secrets: tuple[str, ...]) -> None:
    """After every test, so that a run that is killed still leaves a summary of what was finished."""
    if not directory.is_dir():
        directory.mkdir(mode=0o700)
        fsync_directory(directory.parent)
    summary = sanitize(summary, known_secrets)
    atomic_write_json(directory / "summary.json", summary)
    atomic_write_text(directory / "summary.html", render_summary(summary))


def render_summary(summary: dict[str, Any]) -> str:
    def cell(value: Any) -> str:
        return f"<td>{html.escape(str(value))}</td>"

    runs, cluster = summary["runs"], summary["cluster"]
    passed = sum(run["clean_pass"] for run in runs)
    total = len(runs) + len(summary["not_run"])
    parts = [
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>Test summary</title>'
        f"<style>{STYLE}</style></head><body>"
    ]
    if summary["notice"]:
        parts.append(f'<p class="notice">{html.escape(summary["notice"])}</p>')
    parts.append(
        f"<h1>Test summary</h1><p>Cluster <strong>{html.escape(str(cluster['alias']))}</strong>, AIStor release "
        f"<strong>{html.escape(str(cluster['aistor_version'] or 'unknown'))}</strong>, "
        f"{html.escape(summary['started_at_utc'])} to {html.escape(summary['updated_at_utc'])}</p>"
    )
    kind = "ok" if summary["all_passed"] else "bad"
    parts.append(f'<p><strong class="{kind}">{passed} of {total} tests passed and cleaned up after themselves.</strong></p>')
    accepted = sum(fails_only_as_known(run) for run in runs)
    if accepted:
        parts.append(f"<p>{accepted} failed only as already known and accepted by the owner; see the failed checks below.</p>")
    if summary["stopped_because"]:
        parts.append(f"<p>Stopped early: {html.escape(summary['stopped_because'])}.</p>")
    parts.append(
        "<p>Each test ran once, with small files or a few parts. A pass covers only what the test checks; its report "
        "says what it does not cover. This page does not decide whether to upgrade.</p>"
    )
    rows = []
    for run in runs:
        scenario = SCENARIOS[run["scenario_id"]]
        checks = f"{run['checks_passed']} of {run['checks_planned']}"
        rows.append(
            f'<tr><td><a href="../{html.escape(run["run_id"])}/report.html">{html.escape(run["title"])}</a><br>'
            f"<small>{html.escape(run['scenario_id'])}</small></td>{cell(scenario.about)}"
            f"<td>{outcome_html(run['observed_test_outcome'])}<br><small>{html.escape(check_text(run['reason']))}</small></td>"
            f"{cell(checks)}"
            f"{cell(PARITY.get(run['aws_parity'], 'not compared'))}<td>{outcome_html(run['cleanup_outcome'])}</td></tr>"
        )
    for item in summary["not_run"]:
        rows.append(
            f"<tr><td>{html.escape(item['title'])}<br><small>{html.escape(item['scenario_id'])}</small></td>"
            f"{cell(SCENARIOS[item['scenario_id']].about)}<td>{outcome_html('NOT RUN')}<br>"
            f"<small>{html.escape(item['reason'])}</small></td><td></td><td></td><td></td></tr>"
        )
    head = "".join(f"<th>{name}</th>" for name in (
        "Test", "What it is about", "Result", "Checks passed", "Compared with AWS documentation", "Cleanup"))
    parts.append(f"<table><tr>{head}</tr>{''.join(rows)}</table>")
    failed = [(run, check) for run in runs for check in run["failed_checks"]]
    if failed:
        parts.append("<h2>Failed checks</h2><table><tr><th>Test</th><th>Check</th><th>Expected</th><th>Observed</th><th>Known difference</th></tr>")
        parts += [
            f"<tr>{cell(run['title'])}{cell(check_text(check['name']))}{cell(check['expected'])}{cell(check['observed'])}"
            f"{cell(known_note(run['scenario_id'], check))}</tr>"
            for run, check in failed
        ]
        parts.append("</table>")
    parts.append("</body></html>\n")
    return "".join(parts)
