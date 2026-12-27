"""Compare two run-all summaries: one before and one after an AIStor upgrade.

Contacts nothing. The rules are the owner's release gate (docs/testing/qualification-plan.md#release-gate).
A result that is unclear is never reported as "no regression".
"""

from __future__ import annotations

import hashlib
import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .atomicio import atomic_write_json, atomic_write_text, fsync_directory
from . import suite
from .engine import CATALOGUE_REVISION, InvalidRunId, RunConflict, validate_run_id
from .evidence import sanitize
from .known_differences import fails_only_as_known, note
from .package import MANIFEST, PackageError, is_sha256, verify_package
from .reporting import PARITY, STYLE, check_text, outcome_html
from .scenarios import DATA_CHECKS, ISOLATION_CHECKS, LOST
from .suite import SUMMARY_VERSION, add_facts, common_facts, completeness, now, run_entry


COMPARISON_VERSION = 1
BASELINE_MAX_AGE = timedelta(days=7)
CONTEXT = ("execution_target", "framework_version", "catalogue_revision", "environment_profile_sha256", "notice", "cluster")

# What happened to one test, worst first: its meaning, and whether it blocks or needs review.
CHANGES = {
    "DATA_FAILURE": ("stored data came back wrong or not at all", "BLOCKED"),
    "ISOLATION_FAILURE": ("a tenant could do something that must be refused", "BLOCKED"),
    "REGRESSION": ("passed before, or one of its checks did, and fails now", "BLOCKED"),
    "NO_LONGER_VERIFIED": ("passed before, no clear result now", "REVIEW"),
    "STILL_NOT_PASSING": ("did not pass before or now", "REVIEW"),
    "NOT_CLEAN": ("passes, but the run was not clean", "REVIEW"),
    "KNOWN_DIFFERENCE": ("fails only as already known and accepted by the owner", None),
    "NEWLY_PASSING": ("did not pass before, passes now", None),
    "UNCHANGED": ("passes, as before", None),
}
VERDICTS = {
    "BLOCKED": ("bad", "Do not upgrade production: a release blocker was found."),
    "NOT_COMPARABLE": ("bad", "No conclusion: these two runs cannot be compared."),
    "REVIEW": ("unsure", "Needs review before a decision."),
    "NO_REGRESSION": ("ok", "No regression found in these tests."),
}


def load_summary(directory: Path) -> dict[str, Any]:
    """The summary, after checking it against the evidence of every run beside it."""
    try:
        summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
        if type(summary["schema_version"]) is not int or summary["schema_version"] != SUMMARY_VERSION:
            raise PackageError("the summary version is not supported")
        validate_run_id(summary["summary_id"])
        if not summary["runs"]:
            raise PackageError("the summary holds no run")
        facts: dict[str, Any] = {}
        reports = []
        for claimed in summary["runs"]:
            if not is_sha256(claimed["manifest_sha256"]):
                raise PackageError("the summary holds an invalid digest")
            package = directory.parent / validate_run_id(claimed["run_id"])
            report = _verified_report(package, claimed["manifest_sha256"])
            recorded = {**run_entry(report, claimed["manifest_sha256"]), "checks_planned": claimed["checks_planned"]}
            if recorded != claimed:
                raise PackageError("the summary does not match the evidence of its runs")
            add_facts(facts, report)
            reports.append(report)
        for report in reports:
            found = common_facts(report)
            if report["run"]["run_status"] != "COMPLETED":  # it may have stopped before, or because of, these facts
                found["cluster"] = facts["cluster"]
            if found != {key: summary[key] for key in CONTEXT}:
                raise PackageError("the summary does not match the evidence of its runs")
        _check_the_rest(summary)
        # From the evidence, not from the summary: these decide whether two runs can be compared.
        summary["started_at_utc"] = _seconds(min(_time(report["run"]["started_at_utc"]) for report in reports))
        summary["updated_at_utc"] = _seconds(max(_time(report["run"]["ended_at_utc"]) for report in reports))
        return summary
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError, InvalidRunId) as exc:
        raise PackageError("a summary, or the evidence of one of its runs, is missing or cannot be read") from exc


def _check_the_rest(summary: dict[str, Any]) -> None:
    """What no single run can prove: that every test is listed, once, and what the summary says about all of them."""
    for item in summary["not_run"]:
        if set(item) != {"scenario_id", "title", "reason"} or not all(isinstance(text, str) and text for text in item.values()):
            raise PackageError("the summary's list of tests that did not run is damaged")
    names = [item["scenario_id"] for item in summary["runs"] + summary["not_run"]]
    if len(set(names)) != len(names):
        raise PackageError("the summary lists a test twice")
    if summary["catalogue_revision"] == CATALOGUE_REVISION:  # else see _problems
        if set(names) != set(suite.scenarios_to_run(summary["execution_target"] == "FAKE_ADAPTER")):
            raise PackageError("the summary does not list every test")
    if any(summary[key] is not value for key, value in completeness(summary["runs"], bool(summary["not_run"])).items()):
        raise PackageError("the summary contradicts itself")
    if not isinstance(summary["stopped_because"], (str, type(None))):
        raise PackageError("the summary is damaged")


def _verified_report(package: Path, manifest_sha256: str) -> dict[str, Any]:
    manifest = verify_package(package, manifest_sha256)
    content = (package / "run.json").read_bytes()  # checked again: it could have changed since
    if {"path": "run.json", "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()} not in manifest["files"]:
        raise PackageError(f"{MANIFEST} does not describe the report")
    return json.loads(content)


def compare(before: dict[str, Any], after: dict[str, Any], at_utc: str) -> dict[str, Any]:
    old, new = ({run["scenario_id"]: run for run in summary["runs"]} for summary in (before, after))
    left_out = [{item["scenario_id"]: item for item in summary["not_run"]} for summary in (before, after)]
    names = list(dict.fromkeys([*new, *left_out[1], *old, *left_out[0]]))
    tests = [_test(name, old.get(name), new.get(name), left_out) for name in names]
    problems = _problems(before, after, at_utc)
    effects = {CHANGES[test["change"]][1] for test in tests}
    if not (before["complete"] and after["complete"]):
        effects.add("REVIEW")
    if any(test["change"] in ("DATA_FAILURE", "ISOLATION_FAILURE") for test in tests):
        verdict = "BLOCKED"  # needs no baseline
    elif problems:
        verdict = "NOT_COMPARABLE"
    else:
        verdict = next((name for name in ("BLOCKED", "REVIEW") if name in effects), "NO_REGRESSION")
    order = list(CHANGES)
    return {
        "schema_version": COMPARISON_VERSION, "compared_at_utc": at_utc, "verdict": verdict,
        "not_comparable_because": problems, "notice": after["notice"] or before["notice"],
        "before": _side(before), "after": _side(after),
        "tests": sorted(tests, key=lambda test: order.index(test["change"])),
    }


def _test(name: str, old: dict[str, Any] | None, new: dict[str, Any] | None, left_out: list[dict[str, Any]]) -> dict[str, Any]:
    passed_before = old is not None and old["observed_test_outcome"] == "PASS"
    if new and any(check["name"] in DATA_CHECKS for check in new["failed_checks"]):
        change = "DATA_FAILURE"
    elif new and any(check["name"] in ISOLATION_CHECKS for check in new["failed_checks"]):
        change = "ISOLATION_FAILURE"
    elif new and new["observed_test_outcome"] == "PASS":
        change = "NOT_CLEAN" if not new["clean_pass"] else "UNCHANGED" if passed_before else "NEWLY_PASSING"
    elif passed_before:
        change = "REGRESSION" if new and new["observed_test_outcome"] == "FAIL" else "NO_LONGER_VERIFIED"
    elif old and new and _fails_more(old, new):
        change = "REGRESSION"
    else:
        # The old run must show it too: one that ended early or failed otherwise may hide that the check passed there.
        known_in_both = old and new and fails_only_as_known(old) and fails_only_as_known(new)
        change = "KNOWN_DIFFERENCE" if known_in_both else "STILL_NOT_PASSING"
    known = new or old or left_out[1].get(name) or left_out[0][name]
    return {
        "scenario_id": name, "title": known["title"], "change": change,
        "before": _result(old, left_out[0].get(name)), "after": _result(new, left_out[1].get(name)),
    }


def _fails_more(old: dict[str, Any], new: dict[str, Any]) -> bool:
    """Whether a check fails now that certainly passed before, in a test that failed before too."""
    if not old["observed_test_outcome"] == new["observed_test_outcome"] == "FAIL":
        return False
    failed, fails = ({check["name"] for check in run["failed_checks"]} for run in (old, new))
    every_check_was_made = old["checks_passed"] + len(failed - {LOST.name}) == old["checks_planned"]
    return every_check_was_made and bool(fails - failed)


def _result(run: dict[str, Any] | None, skipped: dict[str, Any] | None) -> dict[str, Any]:
    if run is None:
        return {"outcome": "NOT_RUN", "reason": skipped["reason"] if skipped else "not part of this run", "aws_parity": "UNKNOWN",
                "cleanup_outcome": None, "failed_checks": [], "run_id": None, "manifest_sha256": None}
    return {"outcome": run["observed_test_outcome"],
            **{key: run[key] for key in ("reason", "aws_parity", "cleanup_outcome", "failed_checks", "run_id", "manifest_sha256")}}


def _problems(before: dict[str, Any], after: dict[str, Any], at_utc: str) -> list[str]:
    found = [
        text for key, text in (
            ("execution_target", "one ran on a cluster and the other on something else"),
            ("framework_version", "the framework's own code differs"),
            ("catalogue_revision", "the tests themselves changed between the runs"),
            ("environment_profile_sha256", "the environment profile differs"),
        ) if before[key] != after[key]
    ]
    if CATALOGUE_REVISION not in (before["catalogue_revision"], after["catalogue_revision"]):
        found.append("the tests changed since these runs; use the framework version that made them")
    old, new = before["cluster"], after["cluster"]
    if not old["observed_identity"] or old["observed_identity"] != new["observed_identity"]:
        found.append("they are not from the same cluster")
    if {old["aistor_version"], new["aistor_version"]} & {None, "", "MIXED"}:
        found.append("an AIStor release is unknown, or the servers ran different ones")
    elif old["aistor_version"] == new["aistor_version"]:
        found.append("both ran on the same AIStor release")
    if _time(after["started_at_utc"]) < _time(before["updated_at_utc"]):
        found.append("the second run started before the first one ended")
    if _time(at_utc) - _time(before["updated_at_utc"]) > BASELINE_MAX_AGE:
        found.append("the first run is more than 7 days old")
    return found


def _time(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("a time without a time zone")
    return moment


def _seconds(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _side(summary: dict[str, Any]) -> dict[str, Any]:
    keys = ("summary_id", "started_at_utc", "updated_at_utc", "complete", "stopped_because", *CONTEXT)
    return {key: summary[key] for key in keys if key != "notice"}


def write_comparison(before: Path, after: Path, output_root: Path) -> tuple[dict[str, Any], Path]:
    document = sanitize(compare(load_summary(before), load_summary(after), now()))
    directory = output_root / f"{document['before']['summary_id']}-vs-{document['after']['summary_id']}"
    try:
        directory.mkdir(mode=0o700, parents=True)
    except OSError as exc:
        raise RunConflict("the directory for this comparison exists or cannot be created") from exc
    fsync_directory(directory.parent)
    atomic_write_json(directory / "comparison.json", document)
    atomic_write_text(directory / "comparison.html", render_comparison(document))
    return document, directory


def render_comparison(document: dict[str, Any]) -> str:
    def text(value: Any) -> str:
        return html.escape(str(value))

    def result(side: dict[str, Any]) -> str:
        more = "" if side["outcome"] == "PASS" else f"<br><small>{text(check_text(side['reason']))}</small>"
        return f"<td>{outcome_html(side['outcome'])}{more}</td>"

    old, new = document["before"], document["after"]
    kind, meaning = VERDICTS[document["verdict"]]
    parts = [
        '<!doctype html>\n<html lang="en"><head><meta charset="utf-8"><title>Release comparison</title>'
        f"<style>{STYLE}</style></head><body>"
    ]
    if document["notice"]:
        parts.append(f'<p class="notice">{text(document["notice"])}</p>')
    parts.append(f'<h1>Release comparison</h1><p><strong class="{kind}">{meaning}</strong></p>')
    if document["not_comparable_because"]:
        items = "".join(f"<li>{text(reason)}</li>" for reason in document["not_comparable_because"])
        parts.append(f"<p>The runs cannot be compared because:</p><ul>{items}</ul>")
    counts = [(sum(t["change"] == name for t in document["tests"]), words) for name, (words, _) in CHANGES.items()]
    parts.append("<ul>" + "".join(f"<li>{count}: {words}</li>" for count, words in counts if count) + "</ul>")
    parts.append("<table><tr><th></th><th>Before</th><th>After</th></tr>")
    for name, read in (
        ("AIStor release", lambda s: s["cluster"]["aistor_version"] or "unknown"), ("Cluster", lambda s: s["cluster"]["alias"]),
        ("Run", lambda s: s["summary_id"]), ("Started (UTC)", lambda s: s["started_at_utc"]),
        ("Every test ran to its end", lambda s: "yes" if s["complete"] else f"no: {s['stopped_because'] or 'some were skipped or stopped'}"),
    ):
        parts.append(f"<tr><th>{name}</th><td>{text(read(old))}</td><td>{text(read(new))}</td></tr>")
    parts.append("</table><h2>Every test</h2><table><tr>" + "".join(f"<th>{name}</th>" for name in (
        "Test", "What changed", "Before", "After", "Compared with AWS documentation, before", "The same, after")) + "</tr>")
    for test in document["tests"]:
        words, effect = CHANGES[test["change"]]
        style = {"BLOCKED": ' class="bad"', "REVIEW": ' class="error"'}.get(effect, "")
        parity = "".join(f"<td>{PARITY.get(test[side]['aws_parity'], 'not compared')}</td>" for side in ("before", "after"))
        parts.append(
            f"<tr{style}><td>{text(test['title'])}<br><small>{text(test['scenario_id'])}</small></td>"
            f"<td>{words}</td>{result(test['before'])}{result(test['after'])}{parity}</tr>"
        )
    parts.append("</table>")
    def difference(test: dict[str, Any], when: str, check: dict[str, Any]) -> str:
        words = note(test["scenario_id"], check)
        failed_before = check["name"] in {c["name"] for c in test["before"]["failed_checks"]}
        new_failure = when == "after" and test["change"] == "REGRESSION" and not failed_before
        return f"{words}. But this check passed before." if new_failure and words != "no" else words

    failed = [(t, when, c) for t in document["tests"] for when in ("before", "after") for c in t[when]["failed_checks"]]
    if failed:
        parts.append("<h2>Failed checks</h2><table><tr><th>Test</th><th>Run</th><th>Check</th><th>Expected</th><th>Observed</th><th>Known difference</th></tr>")
        parts += [
            f"<tr><td>{text(test['title'])}</td><td>{when}</td><td>{text(check_text(check['name']))}</td>"
            f"<td>{text(check['expected'])}</td><td>{text(check['observed'])}</td><td>{text(difference(test, when, check))}</td></tr>" for test, when, check in failed
        ]
        parts.append("</table>")
    parts.append(
        "<p>Each test ran once per release and covers only what its report says. This page compares outcomes, not speed, "
        "and cannot find new features. It does not show tenant isolation, encryption or replication until there are tests "
        "for them. The decision to upgrade is yours.</p></body></html>\n"
    )
    return "".join(parts)
