"""Release comparison. The summaries are invented or come from the local stand-in, not from AIStor."""

import contextlib
import copy
import io
import json
import unittest
from unittest.mock import patch

from aistor_validation import cli, compare
from aistor_validation.engine import CATALOGUE_REVISION, RunEngine
from aistor_validation.known_differences import KNOWN
from aistor_validation.reporting import CHECKS
from aistor_validation.scenarios import DATA_CHECKS, ISOLATION_CHECKS, PROBE_ID, SCENARIOS
from tests import test_suite
from tests.s3_stub import error, send
from tests.schema_check import check_schema, errors
from tests.test_fake_execution import ROOT, read_json


SCHEMA = read_json(ROOT / "schemas/comparison-v1.schema.json")
NOW = "2026-12-27T00:00:00Z"
setUpModule = test_suite.setUpModule
if hasattr(test_suite, "tearDownModule"):
    tearDownModule = test_suite.tearDownModule


def run(name="T-1", outcome="PASS", clean=True, failed=()):
    return {
        "scenario_id": name, "title": "a test", "run_id": f"r-{name}", "run_status": "COMPLETED", "clean_pass": clean and outcome == "PASS",
        "observed_test_outcome": outcome, "reason": "some_reason", "aws_parity": "UNKNOWN", "cleanup_outcome": "SUCCEEDED",
        "checks_planned": 1, "checks_passed": 1, "manifest_sha256": "a" * 64,
        "failed_checks": [{"name": check, "expected": "x", "observed": "y"} for check in failed],
    }


def summary(*runs, release="old", start="2026-12-26T10:00:00Z", end="2026-12-26T11:00:00Z", not_run=(), **changes):
    return {
        "schema_version": 1, "summary_id": f"s-{release}", "started_at_utc": start, "updated_at_utc": end, "stopped_because": None,
        "runs": list(runs), "not_run": [{"scenario_id": n, "title": "a test", "reason": "stopped"} for n in not_run],
        "notice": None, "execution_target": "AISTOR", "framework_version": "1", "catalogue_revision": CATALOGUE_REVISION,
        "environment_profile_sha256": "b" * 64, "complete": not not_run, "all_passed": True,
        "cluster": {"alias": "lab", "observed_identity": "id", "aistor_version": release}, **changes,
    }


def after(*runs, **changes):
    return summary(*runs, **{"release": "new", "start": "2026-12-26T12:00:00Z", "end": "2026-12-26T13:00:00Z", **changes})


class VerdictTests(unittest.TestCase):
    def check(self, old, new, change, verdict, at=NOW):
        document = compare.compare(old, new, at)
        self.assertEqual(errors(document, SCHEMA), [])
        self.assertEqual((document["tests"][0]["change"], document["verdict"]), (change, verdict))
        compare.render_comparison(document)
        return document

    def test_each_change(self):
        check_schema(SCHEMA)
        failing = run(outcome="FAIL", failed=("object_tags_are_stored",))
        for old, new, change, verdict in (
            (run(), run(), "UNCHANGED", "NO_REGRESSION"),
            (run(), failing, "REGRESSION", "BLOCKED"),
            (run(clean=False), failing, "REGRESSION", "BLOCKED"),
            (failing, run(), "NEWLY_PASSING", "NO_REGRESSION"),
            (failing, failing, "STILL_NOT_PASSING", "REVIEW"),
            (run(outcome="ERROR"), failing, "STILL_NOT_PASSING", "REVIEW"),
            (run(), run(outcome="ERROR"), "NO_LONGER_VERIFIED", "REVIEW"),
            (run(), run(outcome="INCONCLUSIVE"), "NO_LONGER_VERIFIED", "REVIEW"),
            (run(), run(clean=False), "NOT_CLEAN", "REVIEW"),
            (failing, run(clean=False), "NOT_CLEAN", "REVIEW"),
        ):
            with self.subTest(change=change, old=old["observed_test_outcome"], new=new["observed_test_outcome"]):
                self.check(summary(old), after(new), change, verdict)

    def test_new_failure_in_a_test_that_already_failed(self):
        def failing(*names, passed=1, planned=3):
            return {**run(outcome="FAIL", failed=names), "checks_passed": passed, "checks_planned": planned}

        old, new = failing("a_check", passed=2), failing("a_check", "b_check")
        self.check(summary(old), after(new), "REGRESSION", "BLOCKED")
        self.check(summary(new), after(old), "STILL_NOT_PASSING", "REVIEW")
        self.check(summary(old), after(failing("b_check", passed=2)), "REGRESSION", "BLOCKED")
        self.check(summary(failing("a_check")), after(new), "STILL_NOT_PASSING", "REVIEW")  # b_check was perhaps never made
        lost = failing("a_check", "stored_object_is_found", passed=1)  # an extra check that is not planned
        self.check(summary(lost), after(new), "STILL_NOT_PASSING", "REVIEW")

    def test_known_differences_do_not_hold_up_an_upgrade(self):
        name = "S3-MPU-006"
        results = {check: entry.observed for (scenario, check), entry in KNOWN.items() if scenario == name}

        def failing(changed=(), **fields):
            failed = [{"name": check, "expected": "x", "observed": value} for check, value in {**results, **dict(changed)}.items()
                      if value is not None]
            return {**run(name, outcome="FAIL"), "reason": "assertion_failed", "failed_checks": failed,
                    "checks_planned": 4, "checks_passed": 4 - len(failed), **fields}

        by_start, listed, paged = "uploads_are_found_by_start_of_name", "uploads_of_a_bucket_are_listed", "uploads_are_listed_in_pages"
        usual, fewer = failing(), failing({listed: None})
        document = self.check(summary(usual), after(usual), "KNOWN_DIFFERENCE", "NO_REGRESSION")
        page = compare.render_comparison(document)
        for words in ("ignores the page size", "Seen on release 2026-09-19T17:05:25Z"):
            self.assertIn(words, page)
        self.assertNotIn("passed before", page)
        blocked = compare.render_comparison(compare.compare(summary(fewer), after(usual), NOW))
        self.assertEqual(blocked.count("But this check passed before."), 1)
        twice = failing({listed: None})
        twice["failed_checks"].append(twice["failed_checks"][0])
        self.check(summary(usual), after({**twice, "checks_passed": 1}), "STILL_NOT_PASSING", "REVIEW")  # one was never made
        for old, new, change, verdict in (
            (usual, fewer, "KNOWN_DIFFERENCE", "NO_REGRESSION"),
            # the first run must show the same kind of failure, or the check may have passed on the old release
            (run(name, outcome="ERROR"), usual, "STILL_NOT_PASSING", "REVIEW"),
            (run(name, outcome="SKIPPED"), usual, "STILL_NOT_PASSING", "REVIEW"),
            (failing(observed_test_outcome="INCONCLUSIVE", failed_checks=[], checks_passed=1), usual, "STILL_NOT_PASSING", "REVIEW"),
            (failing(checks_passed=0), usual, "STILL_NOT_PASSING", "REVIEW"),
            (failing({by_start: "folder/two.bin, folder/one.bin"}), usual, "STILL_NOT_PASSING", "REVIEW"),
            # a change of the undocumented order alone
            (usual, failing({listed: None, paged: "folder/one.bin, folder/two.bin (a page is too long)"}), "STILL_NOT_PASSING", "REVIEW"),
            (usual, run(name), "NEWLY_PASSING", "NO_REGRESSION"),
            (run(name), usual, "REGRESSION", "BLOCKED"),
            (fewer, usual, "REGRESSION", "BLOCKED"),
            (usual, failing({"uploads_are_found_by_full_name": "none"}), "REGRESSION", "BLOCKED"),
            (usual, failing({"stored_object_is_found": "none"}), "DATA_FAILURE", "BLOCKED"),
            (usual, failing({listed: "folder/two.bin"}), "STILL_NOT_PASSING", "REVIEW"),
            (usual, failing({paged: results[listed]}), "STILL_NOT_PASSING", "REVIEW"),  # known, but for another check
            (usual, failing(scenario_id="S3-OBJ-007"), "STILL_NOT_PASSING", "REVIEW"),
            (usual, failing(checks_passed=0), "STILL_NOT_PASSING", "REVIEW"),  # not every check was made
            (usual, failing(reason="product_error"), "STILL_NOT_PASSING", "REVIEW"),
            (usual, failing(run_status="ABORTED"), "STILL_NOT_PASSING", "REVIEW"),
            (usual, failing(cleanup_outcome="UNKNOWN"), "STILL_NOT_PASSING", "REVIEW"),
            (usual, failing(observed_test_outcome="ERROR"), "STILL_NOT_PASSING", "REVIEW"),
            (usual, failing(failed_checks=[], checks_passed=4), "STILL_NOT_PASSING", "REVIEW"),
        ):
            with self.subTest(change=change, new=new):
                old = {**old, "scenario_id": new["scenario_id"]}
                self.check(summary(old), after(new), change, verdict)

    def test_known_differences_are_explained_and_never_about_content(self):
        for (scenario, check), entry in KNOWN.items():
            self.assertIn(check, {c.name for c in SCENARIOS[scenario].checks})
            self.assertNotIn(check, DATA_CHECKS | ISOLATION_CHECKS)
            self.assertTrue(entry.observed and entry.meaning and entry.seen_on and entry.accepted_on)
            self.assertTrue(entry.source.startswith("https://docs.min.io/"))

    def test_wrong_data_blocks_without_a_baseline(self):
        for name in DATA_CHECKS:
            broken = run(outcome="FAIL", failed=(name,))
            self.check(summary(broken), after(broken), "DATA_FAILURE", "BLOCKED")
        self.check(summary(run(), release="new"), after(broken), "DATA_FAILURE", "BLOCKED")  # not even comparable

    def test_broken_isolation_blocks_without_a_baseline(self):
        for name in ISOLATION_CHECKS:
            broken = run(outcome="FAIL", failed=(name,))
            self.check(summary(broken), after(broken), "ISOLATION_FAILURE", "BLOCKED")
        self.check(summary(run(), release="new"), after(broken), "ISOLATION_FAILURE", "BLOCKED")  # not even comparable
        both = run(outcome="FAIL", failed=(name, "stored_object_is_found"))
        self.check(summary(run()), after(both), "DATA_FAILURE", "BLOCKED")

    def test_every_check_of_content_is_a_data_check(self):
        self.assertLessEqual(DATA_CHECKS, set(CHECKS))
        self.assertEqual({name for name, check in CHECKS.items() if "SHA-256" in check.text} | {
            "unusual_names_keep_their_content", "conditional_writes_keep_the_right_content",
            "copy_with_new_metadata_keeps_content", "range_returns_no_wrong_bytes", "stored_object_is_found",
            "tenant_reads_back_its_own_content", "current_version_is_the_newest", "overwritten_content_is_kept", "hidden_versions_keep_their_content",
            "removing_the_marker_brings_the_file_back", "each_version_keeps_its_content", "permanent_delete_keeps_the_others",
            "previous_version_becomes_current", "completed_copies_are_there", "copies_have_the_same_content",
            "deletes_keep_the_other_copies", "destination_keeps_its_own_file", "earlier_copies_stay_readable"}, DATA_CHECKS)

    def test_incomplete_runs_need_review(self):
        for old, new in ((summary(run(), complete=False), after(run())), (summary(run()), after(run(), complete=False))):
            self.check(old, new, "UNCHANGED", "REVIEW")

    def test_tests_that_did_not_run(self):
        self.check(summary(run()), after(run("T-2"), not_run=["T-1"]), "NO_LONGER_VERIFIED", "REVIEW")
        self.check(summary(run("T-2"), not_run=["T-1"]), after(run()), "NO_LONGER_VERIFIED", "REVIEW")  # T-2 is not mentioned
        document = self.check(summary(run("T-2"), not_run=["T-1"]), after(run("T-2"), not_run=["T-1"]), "STILL_NOT_PASSING", "REVIEW")
        self.assertEqual(document["tests"][0]["after"]["outcome"], "NOT_RUN")

    def test_worst_change_is_first_and_decides(self):
        old = summary(run("T-1"), run("T-2"), run("T-3"))
        new = after(run("T-1"), run("T-2", outcome="ERROR"), run("T-3", outcome="FAIL", failed=("object_tags_are_stored",)))
        document = self.check(old, new, "REGRESSION", "BLOCKED")
        self.assertEqual([test["scenario_id"] for test in document["tests"]], ["T-3", "T-2", "T-1"])

    def test_what_cannot_be_compared(self):
        other = {"alias": "lab", "observed_identity": "other", "aistor_version": "new"}
        for old, new, at, reason in (
            (summary(run()), after(run(), execution_target="LOCAL_STAND_IN"), NOW, "on something else"),
            (summary(run()), after(run(), framework_version="2"), NOW, "own code differs"),
            (summary(run()), after(run(), catalogue_revision="2"), NOW, "tests themselves"),
            (summary(run(), catalogue_revision="2"), after(run(), catalogue_revision="2"), NOW, "tests changed since"),
            (summary(run(), release="MIXED"), after(run()), NOW, "different ones"),
            (summary(run()), after(run(), environment_profile_sha256="c" * 64), NOW, "profile"),
            (summary(run()), after(run(), cluster=other), NOW, "same cluster"),
            (summary(run(), cluster={**other, "observed_identity": None, "aistor_version": "old"}),
             after(run(), cluster={**other, "observed_identity": None}), NOW, "same cluster"),
            (summary(run()), after(run(), cluster={**other, "observed_identity": "id", "aistor_version": None}), NOW, "unknown"),
            (summary(run()), after(run(), release="old"), NOW, "same AIStor release"),
            (summary(run()), after(run(), start="2026-12-26T10:59:59Z"), NOW, "before the first one ended"),
            (summary(run()), after(run()), "2027-01-02T11:00:01Z", "7 days"),
        ):
            with self.subTest(reason):
                document = self.check(old, new, "UNCHANGED", "NOT_COMPARABLE", at)
                self.assertEqual(len(document["not_comparable_because"]), 1)
                self.assertIn(reason, document["not_comparable_because"][0])
        self.check(summary(run()), after(run()), "UNCHANGED", "NO_REGRESSION", "2027-01-02T11:00:00Z")

    def test_page_escapes_and_shows_the_simulation_notice(self):
        broken = run("<s>", outcome="FAIL", failed=("<n>",))
        broken.update(title="<t>", reason="<r>")
        broken["failed_checks"][0].update(expected="<e>", observed="<o>")
        with patch.object(compare, "note", return_value="<k>"):
            page = compare.render_comparison(compare.compare(summary(run("<s>"), notice="<i>"), after(broken, release="<v>"), NOW))
        for tag in ("<s>", "<n>", "<t>", "<r>", "<e>", "<o>", "<i>", "<v>", "<k>"):
            self.assertNotIn(tag, page)
        self.assertIn("&lt;i&gt;", page)


class CompareCommandTests(test_suite.RunAllTests):
    """Real packages from the stand-in: one shared pair, to keep this quick."""

    def compare(self, before="old", newer="new"):
        out = io.StringIO()
        arguments = ["compare", "--before", self.output / before, "--after", self.output / newer, "--output-dir", self.dir / "cmp"]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([str(argument) for argument in arguments])
        return code, json.loads(out.getvalue())

    def test_from_run_to_comparison(self):
        few = [PROBE_ID, "S3-OBJ-010"]
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            self.assertEqual(self.run_all(summary_id="old")[0], 0)
            self.stub.versions = ["next-version"]
            self.assertEqual(self.run_all(summary_id="new")[0], 0)
            self.stub.answers["DeleteObjectTagging"] = lambda h: test_suite.test_real_target.send(h, 204) or "handled"
            self.assertEqual(self.run_all(summary_id="bad")[0], 1)
        self.stub.requests.clear()
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            code, output = self.compare()
        document = read_json(self.dir / "cmp/old-vs-new/comparison.json")
        self.assertEqual(errors(document, SCHEMA), [])
        self.assertEqual((code, output["verdict"], self.stub.requests), (0, "NO_REGRESSION", []), document["not_comparable_because"])
        self.assertEqual((self.dir / "cmp/old-vs-new").stat().st_mode & 0o777, 0o700)
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            self.assertEqual(self.compare()[0], 2)  # never overwritten
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            code, output = self.compare(newer="bad")
        self.assertEqual((code, output["verdict"], output["blocking_tests"]), (1, "BLOCKED", ["S3-OBJ-010"]))
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            self.rejects_what_does_not_match()

    def test_known_difference_from_run_to_comparison(self):
        def refuse(handler):
            if "//" not in handler.path:
                return None
            self.refused += 1
            return send(handler, 400, error("XMinioInvalidObjectName")) or "handled"

        self.refused = 0
        self.stub.answers["PutObject"] = refuse
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: [PROBE_ID, "S3-OBJ-007"]):
            self.assertEqual(self.run_all(summary_id="old")[0], 1)
            self.stub.versions = ["next-version"]
            self.assertEqual(self.run_all(summary_id="new")[0], 1)  # it still failed
            code, output = self.compare()
        self.assertEqual((self.refused, code, output["verdict"]), (2, 0, "NO_REGRESSION"))
        page = (self.output / "new/summary.html").read_text()
        self.assertIn("1 failed only as already known", page)
        self.assertIn("refuses a double slash", page)

    def test_wrong_data_is_found_when_a_later_test_was_aborted(self):
        original = RunEngine.run

        def break_later(engine):
            if engine.scenario_id == "S3-OBJ-010":
                self.stub.answers["ServerInfo"] = (503, "SlowDown", None)
            return original(engine)

        few = [PROBE_ID, "S3-OBJ-002", "S3-OBJ-010"]
        with patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            self.assertEqual(self.run_all(summary_id="old")[0], 0)
            self.stub.versions = ["next-version"]
            self.stub.answers["GetObject"] = (404, "NoSuchKey", None)
            with patch.object(RunEngine, "run", break_later):
                self.assertEqual(self.run_all(summary_id="new")[0], 1)
            code, output = self.compare()
        self.assertEqual((code, output["verdict"], output["blocking_tests"], output["execution_target"]),
                         (1, "BLOCKED", ["S3-OBJ-002"], "AISTOR"))
        failed = read_json(self.dir / "cmp/old-vs-new/comparison.json")["tests"][0]["after"]["failed_checks"]
        self.assertEqual([check["name"] for check in failed], ["stored_object_is_found"])

    def test_comparison_is_sanitized(self):
        side = summary(run())
        side["cluster"]["alias"] = "https://user:hunter2@host/"
        with patch.object(compare, "load_summary", return_value=side):
            _, directory = compare.write_comparison(self.dir, self.dir, self.dir / "out")
        self.assertNotIn("hunter2", (directory / "comparison.json").read_text())

    def rejects_what_does_not_match(self):
        path = self.output / "new/summary.json"
        good = read_json(path)

        def changed(edit):
            document = copy.deepcopy(good)
            edit(document)
            path.write_text(json.dumps(document))
            code, output = self.compare()
            self.assertEqual((code, output["error"]), (1, "evidence_package_rejected"))

        for edit in (
            lambda d: d["runs"][1].update(observed_test_outcome="FAIL"),
            lambda d: d["cluster"].update(aistor_version="other"),
            lambda d: d.update(schema_version=2),
            lambda d: d.update(schema_version=True),
            lambda d: d.update(runs=[]),
            lambda d: d.update(summary_id="../x"),
            lambda d: d["runs"][1].update(run_id="../new"),
            lambda d: d["runs"][1].update(manifest_sha256="A" * 64),
            lambda d: d["runs"].append(d["runs"][0]),
            lambda d: d.pop("not_run"),
            lambda d: d["runs"].pop(),  # hides a test
            lambda d: d.update(not_run=[{"scenario_id": "S3-OBJ-010", "reason": "x"}], runs=d["runs"][:1], complete=False, all_passed=False),
            lambda d: d.update(complete=False),
            lambda d: d.update(all_passed=False),
            lambda d: d.update(complete=1),
            lambda d: d.update(stopped_because=["x"]),
            lambda d: d.update(cluster=None),
        ):
            changed(edit)
        edited = copy.deepcopy(good)
        edited["started_at_utc"] = edited["updated_at_utc"] = "2030-01-01T00:00:00Z"
        path.write_text(json.dumps(edited))
        self.assertLess(compare.load_summary(path.parent)["updated_at_utc"], "2030")  # taken from the evidence
        path.write_text("[]")
        self.assertEqual(self.compare()[0], 1)
        path.write_text(json.dumps(good))
        report = self.output / "new-s3-obj-010/run.json"
        content = report.read_text()
        report.write_text(content.replace("PASS", "FAIL", 1))
        self.assertEqual(self.compare()[0], 1)
        real = compare.verify_package

        def changes_afterwards(package, digest):
            report.write_text(content)
            manifest = real(package, digest)
            report.write_text(content + " ")
            return manifest

        with patch.object(compare, "verify_package", changes_afterwards):
            self.assertEqual(self.compare()[0], 1)
        report.unlink()
        self.assertEqual(self.compare()[0], 1)
        self.assertFalse((self.dir / "cmp/x").exists())


# The inherited tests already run in test_suite.
for name in [n for n in dir(test_suite.RunAllTests) if n.startswith("test_")]:
    setattr(CompareCommandTests, name, None)


if __name__ == "__main__":
    unittest.main()
