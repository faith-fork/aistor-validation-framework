"""All tests in a row, against the local https stand-in. Nothing here is evidence about AIStor."""

import contextlib
import io
import json
import re
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from aistor_validation import cli, scenarios
from aistor_validation.engine import RunEngine
from aistor_validation.scenarios import CANCEL_ID, OBJECT_ID, PROBE_ID, SCENARIOS
from aistor_validation.suite import _write, completeness, render_summary, scenarios_to_run
from tests import test_real_target
from tests.schema_check import check_schema, errors
from tests.test_fake_execution import ROOT, read_json


SCHEMA = read_json(ROOT / "schemas/summary-v1.schema.json")
LIMITS = {"max_workers": 1, "request_timeout_seconds": 5, "max_object_size_bytes": 6 * 1024 * 1024}
setUpModule = test_real_target.setUpModule
if hasattr(test_real_target, "tearDownModule"):
    tearDownModule = test_real_target.tearDownModule


class RunAllTests(test_real_target.RealTargetTestCase):
    def setUp(self):
        super().setUp()
        # A shell ignores SIGINT for background jobs; do not depend on how the tests were started.
        self.addCleanup(signal.signal, signal.SIGINT, signal.signal(signal.SIGINT, signal.default_int_handler))
        self.add_tenants(limits=LIMITS)
        from tests import test_logins  # it uses this module too

        test_logins.fake_mc(self)
        test_logins.jump(self, self.stub)
        self.write_tenant("tenant-c", test_logins.C, test_logins.C_SECRET)
        self.stub.users[test_logins.C] = (test_logins.C_SECRET, read_json(ROOT / "examples/tenant-policies/avf-tenant-c.json"))
        users = self.profile["environment"]["clusters"][0]["tenant_users"]
        self.profile = self.make_profile(cluster={"tenant_users": {**users, "tenant-c": "secretref://tenant-c"}}, limits=LIMITS)
        wait = patch.object(scenarios, "LINK_WAIT", 2.5)  # still longer than the link of one second lives
        wait.start()
        self.addCleanup(wait.stop)

    def run_all(self, *extra, real="lab-a", summary_id="all"):
        path = self.dir / "profile.json"
        path.write_text(json.dumps(self.profile))
        arguments = ["run-all", "--profile", path, "--output-dir", self.output, "--summary-id", summary_id, *extra]
        if real:
            arguments += ["--real-cluster", real]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main([str(argument) for argument in arguments])
        return code, json.loads(out.getvalue())

    def summary(self, summary_id="all"):
        document = read_json(self.output / summary_id / "summary.json")
        self.assertEqual(errors(document, SCHEMA), [])
        page = (self.output / summary_id / "summary.html").read_text()
        self.assertEqual(page, render_summary(document))
        links = re.findall(r'href="([^"]+)"', page)
        self.assertEqual(len(links), len(document["runs"]))
        for link in links:
            self.assertTrue((self.output / summary_id / link).is_file(), link)
        everything = [run["scenario_id"] for run in document["runs"]] + [item["scenario_id"] for item in document["not_run"]]
        self.assertEqual(sorted(everything), sorted(scenarios_to_run(False)))  # nothing is silently missing
        return document

    def test_high_risk_tests_are_not_included(self):
        """They need a confirmation each, and another profile or another program, so with them the combined run could never be complete."""
        two = {name for name, s in SCENARIOS.items() if (s.two_clusters or s.identity) and s.on_real_cluster}
        self.assertTrue(two)
        self.assertFalse(two & set(scenarios_to_run(False)))

    def test_everything_passes(self):
        check_schema(SCHEMA)
        code, output = self.run_all()
        summary = self.summary()
        self.assertEqual((code, output["all_passed"], summary["complete"], summary["not_run"]), (0, True, True, []))
        self.assertEqual([run["scenario_id"] for run in summary["runs"]][:3], [PROBE_ID, OBJECT_ID, CANCEL_ID])
        self.assertEqual({run["scenario_id"] for run in summary["runs"]}, {n for n, s in SCENARIOS.items() if s.on_real_cluster and s.risk is None})
        self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))
        for run in summary["runs"]:
            self.assertEqual(self.report(run["run_id"])["run"]["run_id"], run["run_id"])
            self.assertEqual(run["checks_passed"], run["checks_planned"])
        self.assertEqual((self.output / "all").stat().st_mode & 0o777, 0o700)
        self.stub.requests.clear()
        code, output = self.run_all()  # the same ID again
        self.assertEqual((code, output["error"], self.stub.requests), (2, "run_refused", []))

    def test_failed_check_is_shown_and_the_rest_still_runs(self):
        self.stub.answers["DeleteObjectTagging"] = lambda handler: test_real_target.send(handler, 204) or "handled"
        code, output = self.run_all()
        summary = self.summary()
        self.assertEqual((code, output["all_passed"], summary["complete"]), (1, False, True))
        failed = [(run["scenario_id"], check["name"]) for run in summary["runs"] for check in run["failed_checks"]]
        # The stand-in says "removed" to everyone here, so the tenant tests rightly report it as well.
        self.assertEqual(failed, [("S3-OBJ-010", "object_tags_are_removed"), ("IAM-TEN-003", "other_tenant_cannot_change"),
                                  ("IAM-TEN-005", "reader_cannot_change")])
        self.assertIn("No tag is left after removing them", (self.output / "all/summary.html").read_text())

    def stopped(self, reason, *ran):
        summary = self.summary()
        self.assertIn(reason, summary["stopped_because"])
        self.assertEqual([run["scenario_id"] for run in summary["runs"]], list(ran))
        self.assertFalse(summary["complete"] or summary["all_passed"])
        return summary

    def test_stops_when_something_is_left_behind(self):
        self.stub.answers["DeleteObject"] = (503, "SlowDown", None)
        self.assertEqual(self.run_all()[0], 1)
        self.stopped("left something behind", PROBE_ID, OBJECT_ID)

    def test_stops_when_the_probe_fails(self):
        self.stub.repeat_create_succeeds = True
        self.assertEqual(self.run_all()[0], 1)
        self.stopped("probe did not pass", PROBE_ID)

    def test_cancel_stops_the_sequence(self):
        def interrupt(handler):
            signal.raise_signal(signal.SIGINT)

        self.stub.answers["PutObject"] = interrupt
        self.assertEqual(self.run_all()[0], 130)
        self.stopped("cancelled", PROBE_ID, OBJECT_ID)
        self.assertEqual(self.stub.buckets, {})

    def few(self, *names):
        return patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(names))

    def test_cancel_during_cleanup_stops_the_sequence(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(number), self.few(PROBE_ID, OBJECT_ID, "S3-OBJ-010"):
                self.stub.requests.clear()
                old = signal.signal(signal.SIGHUP, signal.SIG_DFL)
                self.addCleanup(signal.signal, signal.SIGHUP, old)
                self.stub.answers["DeleteBucket"] = lambda handler: (  # of the second test, whose steps are then over
                    signal.raise_signal(number) if "PutObject" in self.stub.operations() else None)
                code, output = self.run_all(summary_id=f"c{int(number)}")
                self.assertEqual((code, output["ran"], output["not_run"], output["all_passed"]), (130, 2, 1, False))
                self.assertEqual(output["stopped_because"], "cancelled by the operator")
                self.assertEqual(self.stub.buckets, {})

    def test_cancel_before_the_first_test(self):
        with patch.object(cli._Sequence, "cancel_requested", True, create=True), \
                patch.object(cli._Sequence, "__init__", lambda sequence: setattr(sequence, "engine", None)):
            code, output = self.run_all()
        self.assertEqual((code, output["error"], self.stub.requests), (130, "interrupted", []))
        self.assertFalse((self.output / "all").exists())

    def test_cancel_just_before_a_test_starts_reaches_it(self):
        sequence, engine = cli._Sequence(), Mock()
        sequence.request_cancel()
        sequence.execute(engine)
        self.assertEqual([call[0] for call in engine.method_calls], ["request_cancel", "run"])

    def test_cancel_between_two_tests(self):
        real = RunEngine.finished_report

        def then_signal(engine):
            report = real(engine)
            signal.raise_signal(signal.SIGTERM)
            return report

        with patch.object(RunEngine, "finished_report", then_signal), self.few(PROBE_ID, OBJECT_ID):
            code, output = self.run_all()
        self.assertEqual((code, output["ran"], output["not_run"]), (130, 1, 1))

    def test_second_signal_stops_at_once_and_names_the_run(self):
        def twice(handler):
            signal.raise_signal(signal.SIGINT)  # two different ones: equal signals may arrive as one
            signal.raise_signal(signal.SIGTERM)

        self.stub.answers["PutObject"] = twice
        with self.few(PROBE_ID, OBJECT_ID):
            code, output = self.run_all()
        self.assertEqual((code, output["error"], output["run_id"]), (130, "interrupted", "all-s3-obj-crud-001"))
        summary = read_json(self.output / "all/summary.json")
        self.assertIn("reconcile the run all-s3-obj-crud-001", summary["not_run"][0]["reason"])
        self.assertIn("did not finish", summary["stopped_because"])

    def test_only_completed_runs_make_a_complete_summary(self):
        for status, complete in (("COMPLETED", True), ("ABORTED", False), ("CANCELLED", False)):
            self.assertEqual(completeness([{"run_status": status, "clean_pass": True}], False),
                             {"complete": complete, "all_passed": complete})

    def test_summary_names_the_test_in_progress(self):
        seen = []
        self.stub.answers["PutObject"] = lambda handler: seen.append(read_json(self.output / "all/summary.json"))
        with self.few(PROBE_ID, OBJECT_ID):
            self.run_all()
        self.assertIn("reconcile the run all-s3-obj-crud-001", seen[0]["not_run"][0]["reason"])
        self.assertFalse(seen[0]["complete"])

    def test_aborted_test_stops_and_keeps_what_was_known(self):
        original = RunEngine.run

        def run(engine):
            if engine.scenario_id == OBJECT_ID:
                self.stub.answers["ServerInfo"] = (503, "SlowDown", None)
            return original(engine)

        with patch.object(RunEngine, "run", run), self.few(PROBE_ID, OBJECT_ID, "S3-OBJ-010"):
            self.assertEqual(self.run_all()[0], 1)
        summary = read_json(self.output / "all/summary.json")
        self.assertEqual([r["run_status"] for r in summary["runs"]], ["COMPLETED", "ABORTED"])
        self.assertEqual((summary["cluster"]["aistor_version"], len(summary["not_run"])), ("test-version", 1))
        self.assertIn("was aborted", summary["stopped_because"])

    def test_finished_report_is_verified_and_locked(self):
        original = RunEngine.finished_report
        for problem in ("changed", "locked"):
            def broken(engine):
                if problem == "changed":
                    (engine.output_dir / "report.html").write_text("other")
                    return original(engine)
                with engine._exclusive_run_lock(create=False):
                    return original(engine)

            with self.subTest(problem), patch.object(RunEngine, "finished_report", broken), self.few(PROBE_ID):
                self.assertIn(self.run_all(summary_id=problem)[0], (1, 2))
                self.assertFalse((self.output / problem).exists())

    def test_summary_hides_known_secrets(self):
        with patch("aistor_validation.suite.CANCELLED", f"x {test_real_target.SECRET}"), self.few(PROBE_ID, OBJECT_ID, "S3-OBJ-010"):
            self.stub.answers["DeleteBucket"] = lambda handler: (
                signal.raise_signal(signal.SIGTERM) if "PutObject" in self.stub.operations() else None)
            self.run_all()
        self.assertEqual(read_json(self.output / "all/summary.json")["stopped_because"], "x [REDACTED]")
        self.assertNotIn(test_real_target.SECRET, (self.output / "all/summary.html").read_text())

    def test_crash_leaves_a_summary_of_what_was_finished(self):
        original = RunEngine.run

        def run(engine):
            if engine.scenario_id == CANCEL_ID:
                raise OSError("disk")
            return original(engine)

        with patch.object(RunEngine, "run", run):
            code, output = self.run_all()
        self.assertEqual((code, output["error"], output["run_id"]), (3, "framework_error", "all-s3-mpu-002"))
        self.stopped("did not finish", PROBE_ID, OBJECT_ID)

    def test_uploads_are_skipped_when_cancelling_does_not_work(self):
        self.stub.answers["ListMultipartUploads"] = (403, "AccessDenied", None)
        self.assertEqual(self.run_all()[0], 1)
        summary = self.summary()
        self.assertEqual({item["scenario_id"] for item in summary["not_run"]}, {
            *(f"S3-MPU-00{number}" for number in (1, 3, 4, 5, 6)), "IAM-TEN-002", "IAM-TEN-003", "IAM-TEN-005"})
        self.assertEqual(self.stub.operations().count("CreateMultipartUpload"), 0)
        self.assertFalse(summary["complete"])

    def test_refusals_leave_no_summary(self):
        self.assertEqual(self.run_all(real="other")[0], 2)
        self.assertEqual(self.run_all(real=None)[0], 2)
        self.assertEqual(self.run_all(summary_id="x" * 41)[0], 2)
        self.assertEqual(self.run_all(summary_id="../x")[0], 2)
        self.assert_nothing_written()
        self.assertFalse(self.output.exists() and any(self.output.rglob("summary.json")))

    def test_existing_directory_is_never_reused(self):
        (self.output / "all").mkdir(parents=True)  # an old summary whose runs were deleted
        (self.output / "link").symlink_to(self.dir / "nowhere")
        for name in ("all", "link"):
            self.assertEqual(self.run_all(summary_id=name)[0], 2)
        self.assertEqual((self.stub.requests, list((self.output / "all").iterdir())), ([], []))

    def test_summary_is_sanitized(self):
        with patch("aistor_validation.suite.render_summary", return_value=""):
            _write(self.dir / "new", {"text": f"x {test_real_target.SECRET} y"}, (test_real_target.SECRET,))
        self.assertNotIn(test_real_target.SECRET, (self.dir / "new/summary.json").read_text())

    def test_page_escapes_what_the_service_answered(self):
        document = {
            "notice": None, "cluster": {"alias": "<i>", "aistor_version": "<b>"}, "started_at_utc": "a", "updated_at_utc": "b",
            "all_passed": False, "stopped_because": "<u>", "not_run": [{"scenario_id": CANCEL_ID, "title": "<s>", "reason": "<q>"}],
            "runs": [{
                "run_id": "r", "run_status": "COMPLETED", "scenario_id": PROBE_ID, "title": "<p1>", "clean_pass": False, "observed_test_outcome": "FAIL",
                "reason": "<em>", "checks_passed": 0, "checks_planned": 1, "aws_parity": "UNKNOWN", "cleanup_outcome": "<h9>",
                "failed_checks": [{"name": "<n>", "expected": "<e>", "observed": "<o>"}],
            }],
        }
        with patch("aistor_validation.suite.known_note", return_value="<k>"):
            page = render_summary(document)
        for tag in ("<k>", "<i>", "<b>", "<u>", "<s>", "<q>", "<p1>", "<em>", "<h9>", "<n>", "<e>", "<o>"):
            self.assertNotIn(tag, page)


class SimulatedTests(unittest.TestCase):
    def test_simulated_cluster(self):
        with tempfile.TemporaryDirectory() as directory:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                code = cli.main(["run-all", "--profile", str(ROOT / "examples/fake-environment.json"), "--output-dir", directory])
            output = json.loads(out.getvalue())
            self.assertEqual((code, output["ran"], output["not_run"]), (0, 2, 0))
            summary = read_json(Path(directory) / output["summary_id"] / "summary.json")
            self.assertEqual(errors(summary, SCHEMA), [])
            self.assertIn("SIMULATION ONLY", summary["notice"])
            self.assertIn("SIMULATION ONLY", Path(output["summary_html"]).read_text())


if __name__ == "__main__":
    unittest.main()
