"""Copies between two clusters, against two local stand-ins. Nothing here is evidence about AIStor."""

import copy
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from aistor_validation import replication
from aistor_validation.config import ProfileError, validate_profile
from aistor_validation.credentials import Credentials
from aistor_validation.errors import (
    PermissionDenied, ProductError, RequestNotSent, RequestTimeout, ResourceNotFound, ResponseLost,
)
from aistor_validation.engine import InvalidRunId, RunConflict, validate_run_id
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.outage import OutageControl, OutageNotAsPlanned
from aistor_validation.registry import OwnershipViolation, ResourceRegistry
from aistor_validation.reporting import _command
from aistor_validation.runner import cluster_locks, lock_directory
from aistor_validation.s3_adapter import S3Adapter, ServiceBusy, UnexpectedAnswer
from aistor_validation.scenarios import SCENARIOS
from tests.s3_stub import Stub, error, send
from tests.schema_check import errors
from tests.test_fake_execution import PROFILE, ROOT, RUN_ID, RUN_V2, new_engine, read_json
from tests.test_s3_adapter import CREDENTIALS, drop


FILES, CHANGES, ONE_WAY, UPLOAD = TESTS = ("REPL-BKT-001", "REPL-BKT-003", "REPL-BKT-009", "REPL-BKT-010")
STEPS = {"put_object": "PutObject", "delete_object": "DeleteObject", "put_object_tagging": "PutObjectTagging",
         "create_multipart_upload": "CreateMultipartUpload", "upload_part": "UploadPart",
         "complete_multipart_upload": "CompleteMultipartUpload", "abort_multipart_upload": "AbortMultipartUpload"}
BUCKET, ARN = "avf-repl-oneway", "arn:minio:replication::synthetic-target:avf-repl-oneway"
OTHER = Credentials("avf-runner-2", "synthetic-second-secret")
RULE = ("<ReplicationConfiguration><Role></Role><Rule><ID>one</ID><Status>Enabled</Status><Priority>1</Priority>"
        "<DeleteMarkerReplication><Status>Enabled</Status></DeleteMarkerReplication><DeleteReplication><Status>Enabled</Status></DeleteReplication>"
        f"<Destination><Bucket>{ARN}</Bucket></Destination><Filter><Prefix></Prefix></Filter></Rule></ReplicationConfiguration>")


class ReplicationTestCase(unittest.TestCase):
    def setUp(self):
        for name, value in (("COPY_LIMIT_SECONDS", 0.6), ("TOLERANCE_SECONDS", 1.0), ("FURTHER_WAIT_SECONDS", 0.1)):
            patcher = patch.object(replication, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.start()

    def start(self):
        """Two new clusters with the fixed buckets and the rule, as an operator would set them up."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.source, self.target = Stub(), Stub()
        for stub, identity, prefix in ((self.source, "fake-deployment-a", "s"), (self.target, "fake-deployment-b", "t")):
            self.addCleanup(stub.close)
            stub.deployment_id, stub.version_prefix = identity, prefix
            stub.buckets[BUCKET], stub.history[BUCKET] = {"avf-fixed-bucket": "replication"}, {}
        self.source.copies[BUCKET], self.source.rules[BUCKET] = self.target, RULE

    def profile(self):
        profile = copy.deepcopy(PROFILE)
        environment = profile["environment"]
        environment["limits"].update(request_timeout_seconds=1, max_object_size_bytes=6 * 1024 * 1024)
        profile["test_identity_alias"] = "secretref://lab-a"
        for cluster, stub, name in zip(environment["clusters"], (self.source, self.target), ("lab-a", "lab-b")):
            cluster["alias"], cluster["expected_identity"] = name, stub.deployment_id
            cluster["endpoint"], cluster["credentials"] = stub.url, {"tenant": f"secretref://{name}"}
        environment["replication"] = {"source": "lab-a", "destination": "lab-b", "bucket": BUCKET, "rule_destination": ARN}
        return profile

    def engine(self, scenario=FILES, **options):
        profile = self.profile()
        limits = profile["environment"]["limits"]

        def connect(stub, credentials):
            return S3Adapter(endpoint=stub.url, credentials=credentials, request_timeout_seconds=limits["request_timeout_seconds"],
                             max_object_size_bytes=limits["max_object_size_bytes"])

        return new_engine(self.dir, connect(self.source, CREDENTIALS), **{
            "profile": profile, "peer": connect(self.target, OTHER), "scenario_id": scenario,
            "known_secrets": (*CREDENTIALS.secret_values(), *OTHER.secret_values()), **options})

    def go(self, scenario=FILES):
        engine = self.engine(scenario)
        return engine, engine.run()

    def report(self):
        report = read_json(self.dir / RUN_ID / "run.json")
        self.assertEqual(errors(report, RUN_V2), [])
        for path in (self.dir / RUN_ID).iterdir():
            self.assertNotIn("synthetic-se", path.read_text(encoding="utf-8"), path.name)
        return report

    def failed(self, result):
        return {a["name"] for a in result["assertions"] if not a["passed"]}

    def states(self, engine):
        return {(r["cluster_alias"], r["state"]) for r in engine.registry.ordered_records()}

    def assert_empty(self):
        for stub in (self.source, self.target):
            self.assertEqual({k: v for k, v in stub.history[BUCKET].items() if v}, {})
            self.assertEqual(stub.uploads, {})
            self.assertIn(BUCKET, stub.buckets)
            self.assertFalse({"DeleteBucket", "CreateBucket", "PutBucketTagging", "PutBucketVersioning"} & set(stub.operations()))


class PassTests(ReplicationTestCase):
    def test_each_passes_and_leaves_only_the_fixed_buckets(self):
        for scenario in TESTS:
            with self.subTest(scenario):
                self.start()
                engine, result = self.go(scenario)
                report = self.report()
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"),
                                 (result["reason"], result["cleanup_errors"], [a for a in result["assertions"] if not a["passed"]]))
                self.assert_empty()
                self.assertEqual([c["alias"] for c in report["clusters"]], ["lab-a", "lab-b"])
                self.assertEqual({r["cluster_alias"] for r in report["resource_registry"]}, {"lab-a", "lab-b"})
                used = {e["operation"] for e in report["evidence"]}
                self.assertEqual(used - {"Assertion", "InspectReplicated", "InspectUpload", "ReadUserPolicy", "CopyArrived", "ChangeArrived"} - {"HeadObjectVersion"},
                                 set(SCENARIOS[scenario].operations) - {"HeadObjectVersion"})
                for record in report["evidence"]:
                    if record["operation"] not in ("Assertion", "ReadUserPolicy", "CopyArrived", "ChangeArrived"):
                        self.assertTrue(_command(record), record["operation"])
                page = (self.dir / RUN_ID / "report.html").read_text()
                self.assertIn("lab-b: ", page)


class _Outage:
    """Interrupts the copies of the stand-in. ``after`` says what the source does with them once it is over."""

    def __init__(self, source, after="alone", works=True):
        self.source, self.after, self.works, self.calls = source, after, works, []

    def is_ready(self):
        return True

    def begin(self):
        self.calls.append("begin")
        if self.works:
            self.source.held = []

    def end(self, *, wait=True):
        self.calls.append("end" if wait else "end, not waiting")
        if self.after == "alone" and self.source.held is not None:
            self.source.deliver()
        elif self.after in ("HeadObject", "ListObjectVersions"):  # it tries again only when a client asks like this
            def asked(handler):
                if self.source.held is not None:
                    self.source.deliver()
            self.source.answers[self.after] = asked


class OutageTests(ReplicationTestCase):
    WRITES, CHANGED, LONG = OUTAGES = ("REPL-BKT-006", "REPL-BKT-011", "REPL-BKT-012")

    def setUp(self):
        super().setUp()
        for name, value in (("OUTAGE_SETTLE_SECONDS", 0), ("FURTHER_WAIT_SECONDS", 2.4), ("WATCH_SECONDS", 0.6)):
            patcher = patch.object(replication, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def interrupt(self, scenario, after="alone", **options):
        self.outage = _Outage(self.source, after, **options)
        engine = self.engine(scenario, outage=self.outage)
        return engine, engine.run()

    def recovered(self):
        return next(e["status"] for e in self.report()["evidence"] if e["operation"] == "RecoveredByItself")

    def test_passes_whether_the_source_needs_to_be_asked_or_not(self):
        for scenario in self.OUTAGES:
            for after, status in (("alone", "SUCCESS"), ("HeadObject", "ERROR"), ("ListObjectVersions", "ERROR")):
                with self.subTest(scenario=scenario, after=after):
                    self.start()
                    _, result = self.interrupt(scenario, after)
                    self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"),
                                     (result["reason"], result["cleanup_errors"], self.failed(result)))
                    self.assertEqual((self.recovered(), self.outage.calls), (status, ["begin", "end"]))
                    recovery = "BY_ITSELF" if after == "alone" else "AFTER_ASKING"
                    self.assertEqual(self.report()["run"]["replication_recovery"], recovery)
                    self.assertEqual(errors(read_json(self.dir / RUN_ID / "run-state.json"), read_json(ROOT / "schemas/run-state-v1.schema.json")), [])
                    for arrival in self.report()["run"]["replication_arrivals"]:
                        self.assertEqual(arrival["asked"], after != "alone")
                        self.assertGreaterEqual(arrival["seen_after_seconds"], arrival["missing_after_seconds"] or 0)
                        self.assertEqual(arrival["missing_after_seconds"] is None, after == "alone")
                    self.assertIn("recovered by itself" if after == "alone" else "only after the first cluster was asked",
                                  (self.dir / RUN_ID / "report.html").read_text().split("<h2>")[0])
                    used = {e["operation"] for e in self.report()["evidence"]} - {"Assertion", "InspectReplicated", "ReadUserPolicy", "CopyArrived"}
                    self.assertEqual(used, set(SCENARIOS[scenario].operations))
                    self.assert_empty()

    def test_changes_that_never_arrive_fail_and_stay(self):
        expected = {self.WRITES: {"changes_arrive_after_the_outage", "source_reports_the_copies_as_completed"},
                    self.LONG: {"changes_arrive_after_the_outage", "source_reports_the_copies_as_completed"},
                    self.CHANGED: {"new_file_is_copied", "changed_tags_are_copied", "permanent_delete_is_copied", "delete_marker_is_copied",
                                   "source_reports_the_copies_as_completed"}}
        for scenario, checks in expected.items():
            with self.subTest(scenario):
                self.start()
                _, result = self.interrupt(scenario, "never")
                self.assertEqual((result["observed_test_outcome"], self.failed(result), result["cleanup_outcome"]), ("FAIL", checks, "UNKNOWN"))
                self.assertTrue(any(self.source.history[BUCKET].values()))
                self.assertEqual(result["replication_recovery"], "INCOMPLETE")
                self.assertEqual({(a["seen_after_seconds"], a["asked"]) for a in result["replication_arrivals"]}, {(None, False)})
                self.assertGreater(min(a["missing_after_seconds"] for a in result["replication_arrivals"]), 0.9)  # both waits
                self.assertIn("not seen", (self.dir / RUN_ID / "report.html").read_text())
                self.source.deliver()
                self.assertEqual(self.engine(scenario).reconcile_and_cleanup(0), ("SUCCEEDED", []))
                self.assert_empty()

    def test_copy_that_is_only_called_complete_is_lost_data(self):
        for scenario in self.OUTAGES:
            with self.subTest(scenario=scenario):
                self.start()
                outage = _Outage(self.source)

                def lose(real=outage.end, **options):
                    self.source.copy_fault = lambda change, version: "lost" if change == "write" else None
                    real(**options)

                outage.end = lose
                result = self.engine(scenario, outage=outage).run()
                self.assertEqual(result["observed_test_outcome"], "FAIL")
                self.assertIn("completed_copies_are_there", self.failed(result))

    def test_copy_that_arrives_between_two_questions_is_not_lost(self):
        self.start()
        outage, engine = _Outage(self.source, "never"), None
        engine = self.engine(self.WRITES, outage=outage)
        real = replication._status

        def then_it_arrives(run, name, version, **options):
            if replication._only_called_complete.__code__ is sys._getframe(1).f_code and not options:
                self.source.deliver() if self.source.held is not None else None
                return "COMPLETED"
            return real(run, name, version, **options)

        with patch.object(replication, "_status", then_it_arrives):
            result = engine.run()
        self.assertNotIn("completed_copies_are_there", self.failed(result))

    def test_source_is_not_asked_before_it_had_its_time(self):
        for scenario in self.OUTAGES:
            with self.subTest(scenario):
                self.start()
                outage, asked = _Outage(self.source), []
                real = outage.end

                def end(real=real, asked=asked, **options):
                    asked.append(self.source.operations()[len(before):])
                    real(**options)

                before = []
                begin = outage.begin
                outage.begin = lambda begin=begin, before=before: (before.extend(self.source.operations()), begin())
                outage.end = end
                self.assertEqual(self.engine(scenario, outage=outage).run()["observed_test_outcome"], "PASS")
                changes = {"PutObject", "PutObjectTagging", "DeleteObject"}
                last = max(n for n, name in enumerate(asked[0]) if name in changes)
                self.assertEqual(asked[0][last + 1:], [])

    def test_slow_copies_before_the_outage_prove_nothing(self):
        self.source.held = []
        looks = []

        def arrive(handler):
            looks.append(1)
            if len(looks) == 6 and self.source.held is not None:
                self.source.deliver()

        self.target.answers["ListObjectVersions"] = arrive
        with patch.object(replication, "COPY_LIMIT_SECONDS", 20), patch.object(replication, "FURTHER_WAIT_SECONDS", 0.6):
            _, result = self.interrupt(self.WRITES)
        self.assertEqual((result["observed_test_outcome"], result["reason"], self.outage.calls), ("INCONCLUSIVE", "outage_not_as_planned", []))

    def test_source_must_call_the_first_copies_complete(self):
        self.source.answers["HeadObject"] = lambda handler: [
            v.update(status="PENDING") for versions in self.source.history[BUCKET].values() for v in versions] and None
        _, result = self.interrupt(self.WRITES)
        self.assertEqual((self.failed(result), self.outage.calls), ({"replication_works_before_the_outage"}, []))

    def test_waits_until_every_server_has_heard_of_it(self):
        waits = []
        with patch.object(replication, "OUTAGE_SETTLE_SECONDS", 0.123), \
                patch.object(replication.time, "sleep", side_effect=lambda s, real=time.sleep: (waits.append(s), real(s))):
            self.interrupt(self.WRITES)
        self.assertIn(0.123, waits)

    def test_interruption_that_does_not_work_proves_nothing(self):
        for scenario in self.OUTAGES:
            with self.subTest(scenario):
                self.start()
                _, result = self.interrupt(scenario, works=False)
                self.assertEqual((result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                                 ("INCONCLUSIVE", "outage_not_as_planned", "SUCCEEDED"))
                self.assertIn("avf-replica is enabled", (self.dir / RUN_ID / "report.html").read_text())
                self.assertEqual(self.outage.calls, ["begin", "end"])
                self.assert_empty()

    def test_end_is_always_asked_for(self):
        self.source.answers["PutObject"] = lambda handler: (
            send(handler, 500, error("InternalError")) or "handled" if self.source.operations().count("PutObject") == 2 else None)
        self.interrupt(self.WRITES)
        self.assertEqual(self.outage.calls, ["begin", "end"])
        self.start()
        outage = _Outage(self.source)
        outage.begin = Mock(side_effect=OutageNotAsPlanned("no answer"))
        result = self.engine(self.WRITES, outage=outage).run()
        self.assertEqual((result["reason"], outage.calls, result["cleanup_outcome"]), ("outage_not_as_planned", ["end"], "SUCCEEDED"))

    def test_no_outage_if_replication_did_not_work_before(self):
        self.source.copy_fault = lambda change, version: "never"
        _, result = self.interrupt(self.WRITES)
        self.assertEqual((result["observed_test_outcome"], self.failed(result)), ("FAIL", {"replication_works_before_the_outage"}))
        self.assertEqual(self.outage.calls, [])

    def after_begin(self, scenario, spoil):
        outage = _Outage(self.source)
        begin = outage.begin
        outage.begin = lambda: (begin(), spoil())
        return self.engine(scenario, outage=outage).run()

    def test_wrong_copies_are_noticed(self):
        for scenario in self.OUTAGES:
            for fault, check in (({"body": b"other"}, "copies_have_the_same_content"), ({"metadata": {}}, "copies_have_the_same_metadata"),
                                 ({"tags": {"x": "y"}}, "copies_have_the_same_tags"), ({"status": "none"}, "copies_are_marked_as_replicas")):
                with self.subTest(scenario=scenario, check=check):
                    self.start()
                    result = self.after_begin(scenario, lambda fault=fault: setattr(
                        self.source, "copy_fault", lambda change, version: fault if change == "write" and version["body"] is not None else None))
                    self.assertIn(check, self.failed(result))

    def test_tag_change_that_damages_the_content_is_noticed(self):
        result = self.after_begin(self.CHANGED, lambda: setattr(
            self.source, "copy_fault", lambda change, version: {"body": b"other"} if change == "tags" else None))
        self.assertEqual(self.failed(result), {"deletes_keep_the_other_copies"})

    def test_earlier_copy_that_is_damaged_during_the_outage_is_noticed(self):
        def damage():
            for versions in self.target.history[BUCKET].values():
                for version in versions:
                    version["body"] = b"other"

        self.assertEqual(self.failed(self.after_begin(self.WRITES, damage)), {"earlier_copies_stay_readable"})

    def test_file_that_disappears_again_is_noticed(self):
        for scenario in (self.WRITES, self.LONG):
            with self.subTest(scenario):
                self.start()

                def compare_and_lose(*args, real=replication._compare_with_marks):
                    real(*args)
                    for versions in self.target.history[BUCKET].values():
                        versions.clear()

                with patch.object(replication, "_compare_with_marks", compare_and_lose):
                    _, result = self.interrupt(scenario)
                self.assertEqual(self.failed(result), {"changes_arrive_after_the_outage"})

    def test_change_that_is_undone_later_is_noticed(self):
        """A permanently deleted version comes back after it was seen gone."""
        real, removed = self.source.copy, []

        def copy_and_remember(change, bucket, key, version):
            if change == "delete" and not removed:
                removed.extend((key, dict(v)) for v in self.target.history[bucket][key] if v["id"] == version["id"])
            real(change, bucket, key, version)

        def back(handler):
            if removed and self.target.operations().count("GetObject") == 3:
                key, version = removed[0]
                if version["id"] not in [v["id"] for v in self.target.history[BUCKET][key]]:
                    self.target.history[BUCKET][key].insert(0, version)

        self.source.copy, self.target.answers["GetObject"] = copy_and_remember, back
        _, result = self.interrupt(self.CHANGED)
        self.assertEqual(self.failed(result), {"permanent_delete_is_copied"})

    def test_source_that_loses_its_own_change_is_noticed(self):
        def lose(real, handler=None):
            for versions in self.source.history[BUCKET].values():
                versions[:] = [v for v in versions if v.get("body") is not None]

        outage = _Outage(self.source)
        end = outage.end

        def end_and_lose(**options):
            end(**options)
            lose(None)

        outage.end = end_and_lose
        result = self.engine(self.CHANGED, outage=outage).run()
        self.assertIn("source_lists_its_own_changes", self.failed(result))

    def test_first_problem_is_kept_if_the_end_is_not_confirmed(self):
        for problem, expected in ((lambda handler: send(handler, 500, error("InternalError")) or "handled", ("FAIL", "product_error", "COMPLETED")),
                                  (lambda handler: self.running.request_cancel(), ("INCONCLUSIVE", "run_cancelled", "CANCELLED"))):
            with self.subTest(expected):
                self.start()
                outage = _Outage(self.source)
                outage.end = Mock(side_effect=OutageNotAsPlanned("no answer"))
                self.running = self.engine(self.WRITES, outage=outage)
                self.source.answers["PutObject"] = lambda handler, problem=problem: (
                    problem(handler) if self.source.operations().count("PutObject") == 2 else None)
                result = self.running.run()
                self.assertEqual((result["observed_test_outcome"], result["reason"], result["run_status"]), expected)
                outage.end.assert_called_once_with(wait=True)

    def test_second_ctrl_c_asks_for_the_end_but_does_not_wait(self):
        def stop(handler):
            if self.source.operations().count("PutObject") == 2:
                self.stopping = True

        outage, real = _Outage(self.source), S3Adapter.put_version

        def interrupted(adapter, *args, **options):
            if outage.calls:
                raise KeyboardInterrupt
            return real(adapter, *args, **options)

        with patch.object(S3Adapter, "put_version", interrupted), self.assertRaises(KeyboardInterrupt):
            self.engine(self.WRITES, outage=outage).run()
        self.assertEqual(outage.calls, ["begin", "end, not waiting"])
        self.assertEqual(self.engine(self.WRITES).reconcile_and_cleanup(0)[0], "SUCCEEDED")
        self.assert_empty()

    def test_control_is_needed_and_only_for_these_tests(self):
        self.assertEqual({name for name, s in SCENARIOS.items() if s.risk == "critical" and not s.identity}, set(self.OUTAGES))
        for scenario, outage in ((self.WRITES, None), (FILES, _Outage(self.source)), (self.WRITES, OutageControl(self.dir / "missing"))):
            with self.subTest(scenario=scenario), self.assertRaises(RunConflict):
                self.engine(scenario, outage=outage).run()
        self.assertEqual((self.source.requests, self.target.requests), ([], []))


class LongWaitTests(ReplicationTestCase):
    LONG = OutageTests.LONG

    def setUp(self):
        super().setUp()
        for name, value in (("OUTAGE_SETTLE_SECONDS", 0), ("FURTHER_WAIT_SECONDS", 2.4), ("WATCH_SECONDS", 20)):
            patcher = patch.object(replication, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def one_stays(self, then=lambda looks: None):
        """All but the first file arrive at once. ``then`` is called at each later look at the destination."""
        outage, looks = _Outage(self.source, "never"), []
        self.then = None  # may be set later, and then gets the request too
        end = outage.end

        def end_and_deliver(**options):
            end(**options)
            self.source.held, waiting = self.source.held[:1], self.source.held[1:]
            for change in waiting:
                self.source.copy(*change)

            def look(handler):
                looks.append(time.monotonic())
                return self.then(looks, handler) if self.then else then(looks)

            self.target.answers["ListObjectVersions"] = look

        outage.end = end_and_deliver
        self.looks = looks
        return self.engine(self.LONG, outage=outage)

    def arrivals(self, result):
        return {a["change"]: a for a in result["replication_arrivals"]}

    def test_time_of_each_file_is_recorded(self):
        def then(looks):
            if len(looks) == 11:  # a run that is killed now must not lose the times it already knows
                on_disk.update(self.arrivals(read_json(self.dir / RUN_ID / "run-state.json")))
            return self.source.deliver() if len(looks) == 12 else None

        on_disk = {}
        result = self.one_stays(then).run()
        self.assertEqual([name for name, a in on_disk.items() if a["seen_after_seconds"] is None], ["change-1.txt"])
        self.assertGreater(on_disk["change-1.txt"]["missing_after_seconds"], 0.5)  # from the look before, not from the first
        self.assertEqual((result["observed_test_outcome"], result["replication_recovery"]), ("PASS", "BY_ITSELF"), self.failed(result))
        arrivals = self.arrivals(result)
        self.assertEqual(list(arrivals), [f"change-{n}.txt" for n in range(1, 7)])
        late = arrivals.pop("change-1.txt")
        self.assertTrue(0 < late["missing_after_seconds"] <= late["seen_after_seconds"], late)
        self.assertGreater(late["seen_after_seconds"], 1)
        self.assertTrue(all(a["missing_after_seconds"] is None and a["seen_after_seconds"] < 1 for a in arrivals.values()), arrivals)
        self.assertIn("change-1.txt", (self.dir / RUN_ID / "report.html").read_text().split("<h2>")[1])
        self.assert_empty()

    def test_source_is_left_alone_while_it_waits(self):
        asked = []

        def then(looks):
            asked.append(len(self.source.requests))
            if len(looks) == 14:
                self.source.deliver()

        self.assertEqual(self.one_stays(then).run()["replication_recovery"], "BY_ITSELF")
        self.assertEqual(len(set(asked[:14])), 1)

    def test_short_network_problem_does_not_end_the_wait(self):
        engine = self.one_stays()
        real, calls = S3Adapter.list_versions, []

        def flaky(adapter, *args):
            if self.looks and adapter is engine.peer:
                calls.append(1)
                if 8 <= len(calls) <= 10:
                    raise ResponseLost("no answer")
                if len(calls) == 13:
                    self.source.deliver()
            return real(adapter, *args)

        with patch.object(S3Adapter, "list_versions", flaky):
            result = engine.run()
        self.assertEqual((result["observed_test_outcome"], result["replication_recovery"], result["cleanup_outcome"]), ("PASS", "BY_ITSELF", "SUCCEEDED"))

    def test_server_errors_and_refusals_do_not_end_the_wait(self):
        faults = iter([(500, "InternalError"), (503, "SlowDown"), (403, "AccessDenied")])

        def then(looks, handler=None):
            if len(looks) in (8, 9, 10):
                status, code = next(faults)
                return send(handler, status, error(code)) or "handled"
            return self.source.deliver() if len(looks) == 14 else None

        engine = self.one_stays()
        self.then = then
        result = engine.run()
        self.assertEqual((result["observed_test_outcome"], result["replication_recovery"]), ("PASS", "BY_ITSELF"), result["reason"])
        self.assertEqual(sum(e["status"] == "ERROR" for e in self.report()["evidence"]), 3)

    def test_run_that_is_stopped_while_it_waits_keeps_the_times_and_cleans_up(self):
        def then(looks):
            if len(looks) == 9:
                engine.request_cancel()
                self.source.answers["ListObjectVersions"] = lambda handler: self.source.deliver() if self.source.held is not None else None

        engine = self.one_stays(then)
        result = engine.run()
        self.assertEqual((result["run_status"], result["cleanup_outcome"]), ("CANCELLED", "SUCCEEDED"))
        arrivals = self.arrivals(result)
        self.assertEqual({name for name, a in arrivals.items() if a["seen_after_seconds"] is None}, {"change-1.txt"})
        self.assertGreater(arrivals["change-1.txt"]["missing_after_seconds"], 0.2)  # from the last look, not from the first
        self.assertNotIn("replication_recovery", result)
        self.assertIn("not seen", (self.dir / RUN_ID / "report.html").read_text())
        self.assert_empty()


class CheckTests(ReplicationTestCase):
    # One test each, so that they can run at the same time.
    def test_wrong_copies_of_files(self):
        self.wrong_copies_fail_the_right_checks(FILES)

    def test_wrong_copies_of_changes(self):
        self.wrong_copies_fail_the_right_checks(CHANGES)

    def test_wrong_copies_of_an_upload(self):
        self.wrong_copies_fail_the_right_checks(UPLOAD)

    def wrong_copies_fail_the_right_checks(self, wanted):
        def only(kind, answer):
            return lambda change, version: answer if change == kind else None

        def no_marker(change, version):
            return "never" if version["body"] is None else None

        cases = (
            (FILES, only("write", "lost"), {"completed_copies_are_there", "copies_arrive_in_time"}),
            (FILES, only("write", {"body": b"other"}), {"copies_have_the_same_content"}),
            (FILES, only("write", {"tags": {}}), {"copies_have_the_same_tags"}),
            (UPLOAD, only("write", {"body": b"only the first part"}), {"copies_have_the_same_content"}),
            (UPLOAD, only("write", {"tags": {}}), {"copies_have_the_same_tags"}),
            (UPLOAD, only("write", {"metadata": {}}), {"copies_have_the_same_metadata"}),
            (UPLOAD, only("write", "lost"), {"completed_copies_are_there", "copies_arrive_in_time"}),
            (FILES, only("write", {"status": "none"}), {"copies_are_marked_as_replicas"}),
            (CHANGES, only("tags", {"tags": {"state": "first"}}), {"changed_tags_are_copied"}),
            (CHANGES, only("delete", "never"), {"permanent_delete_is_copied", "delete_marker_is_copied"}),
            (CHANGES, no_marker, {"delete_marker_is_copied", "copy_is_hidden_too"}),
            (CHANGES, lambda change, version: {"body": b"other"} if version["body"] and b"one" in version["body"] else None,
             {"deletes_keep_the_other_copies"}),
        )
        for scenario, fault, expected in [case for case in cases if case[0] == wanted]:
            with self.subTest(expected):
                self.start()
                self.source.copy_fault = fault
                _, result = self.go(scenario)
                self.report()
                self.assertEqual(result["observed_test_outcome"], "FAIL")
                self.assertEqual(self.failed(result), expected)

    def test_other_metadata_on_the_copy(self):
        self.source.copy_fault = lambda change, version: {"metadata": {**version["metadata"], "x-amz-meta-color": "red"}}
        _, result = self.go()
        self.assertEqual((self.failed(result), result["cleanup_outcome"]), ({"copies_have_the_same_metadata"}, "SUCCEEDED"))
        self.assert_empty()

    def test_late_is_a_failure_but_not_lost_data(self):
        self.source.held = []
        engine, result = self.go()
        self.assertEqual(self.failed(result), {"copies_arrive_in_time", "source_reports_the_copies_as_completed"})
        # The copies may still come, so nothing was deleted.
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
        self.assertNotIn("DeleteObject", self.source.operations())
        self.assertEqual(self.states(engine), {("lab-a", "CREATE_CONFIRMED"), ("lab-b", "STATE_UNKNOWN")})
        self.source.deliver()
        again = self.engine()
        self.assertEqual(again.reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()
        self.report()

    def test_copy_that_arrives_during_the_last_question_is_only_late(self):
        self.source.held = []

        def arrives(handler):
            if self.source.held is not None:
                self.source.deliver()

        self.source.answers["HeadObject"] = arrives
        _, result = self.go()
        self.assertEqual(self.failed(result), {"copies_arrive_in_time"})
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")

    def test_file_that_is_copied_back(self):
        self.target.copies[BUCKET] = self.source
        engine, result = self.go(ONE_WAY)
        self.assertEqual(self.failed(result), {"nothing_is_copied_back"})
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED", result["cleanup_errors"])
        self.assert_empty()

    def test_destination_loses_its_own_file(self):
        def change(handler):
            for versions in self.target.history[BUCKET].values():
                for version in versions:
                    if version["body"] == b"written at the destination\n":
                        version["body"] = b"changed"

        self.source.answers["PutObject"] = change
        _, result = self.go(ONE_WAY)
        self.assertEqual(self.failed(result), {"destination_keeps_its_own_file"})

    def test_order_and_the_source_itself(self):
        def swapped(handler):
            versions = next(iter(self.target.history[BUCKET].values()), None)
            if versions and len(versions) == 3 and "PutObjectTagging" not in self.source.operations():
                versions.sort(key=lambda v: v["body"])

        self.target.answers["ListObjectVersions"] = swapped
        _, result = self.go(CHANGES)
        self.assertEqual(self.failed(result), {"versions_are_copied_in_order"})
        self.start()

        def loses_one(handler):
            if "versionId" not in handler.query:
                next(iter(self.source.history[BUCKET].values())).pop(0)

        self.source.answers["DeleteObject"] = loses_one
        _, result = self.go(CHANGES)
        self.assertEqual(self.failed(result), {"source_keeps_its_own_versions"})

    def test_an_unreachable_destination_is_not_a_fault_of_the_product(self):
        self.target.answers["GetObject"] = (403, "AccessDenied", None)
        _, result = self.go()
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("INCONCLUSIVE", "authorization_failure"))
        self.start()
        self.target.answers["GetObject"] = drop
        _, result = self.go()
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("INCONCLUSIVE", "connectivity_failure"))
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")

    def test_wrong_content_is_kept_when_a_later_request_fails(self):
        def second_breaks(handler):
            if self.target.operations().count("GetObject") > 1:
                return drop(handler)

        self.source.copy_fault = lambda change, version: {"body": b"other"} if change == "write" else None
        self.target.answers["GetObject"] = second_breaks
        _, result = self.go()
        self.assertEqual((result["observed_test_outcome"], self.failed(result)), ("FAIL", {"copies_have_the_same_content"}))

    def test_write_without_its_own_version_and_delete_without_a_marker(self):
        self.source.answers["PutObject"] = lambda handler: send(handler, 200, headers={"ETag": '"x"'}) or "handled"
        _, result = self.go()
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("FAIL", "product_error"))
        self.start()
        self.source.answers["DeleteObject"] = lambda handler: None if "versionId" in handler.query else send(handler, 204) or "handled"
        _, result = self.go(CHANGES)
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("FAIL", "product_error"))
        self.assert_empty()


class SetupTests(ReplicationTestCase):
    def test_rule_as_aistor_returns_it_is_accepted(self):
        self.source.rules[BUCKET] = (
            '<ReplicationConfiguration xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Role></Role><Rule><ID>avf-oneway</ID>'
            "<Status>Enabled</Status><Priority>1</Priority><DeleteMarkerReplication><Status>Enabled</Status></DeleteMarkerReplication>"
            f"<DeleteReplication><Status>Enabled</Status></DeleteReplication><Destination><Bucket>{ARN}</Bucket></Destination>"
            "<Filter><And></And><Tag></Tag></Filter><SourceSelectionCriteria><ReplicaModifications><Status>Enabled</Status>"
            "</ReplicaModifications></SourceSelectionCriteria><ExistingObjectReplication><Status>Disabled</Status>"
            "</ExistingObjectReplication></Rule></ReplicationConfiguration>")
        self.assertEqual(self.go()[1]["observed_test_outcome"], "PASS")

    def test_nothing_is_written_if_the_setup_is_not_the_approved_one(self):
        def change(text, new):
            return lambda: self.source.rules.update({BUCKET: RULE.replace(text, new)})

        def foreign(stub, body=b"x"):
            return lambda: stub.add_version(BUCKET, "someone-elses.txt", body, {})

        cases = {
            "no rule": lambda: self.source.rules.clear(),
            "disabled": change("<ID>one</ID><Status>Enabled", "<ID>one</ID><Status>Disabled"),
            "elsewhere": change(ARN, ARN.replace("synthetic", "other")),
            "filter": change("<Filter><Prefix></Prefix>", "<Filter><Prefix>a/</Prefix>"),
            "tag filter": change("<Filter><Prefix></Prefix>", "<Filter><Tag><Key>a</Key><Value>b</Value></Tag>"),
            "old prefix": change("<Priority>", "<Prefix>a/</Prefix><Priority>"),
            "permanent deletes off": change("<DeleteReplication><Status>Enabled", "<DeleteReplication><Status>Disabled"),
            "permanent deletes not mentioned": change("<DeleteReplication><Status>Enabled</Status></DeleteReplication>", ""),
            "another target as role": change("<Role></Role>", "<Role>arn:minio:replication::other:elsewhere</Role>"),
            "no markers": change("<DeleteMarkerReplication><Status>Enabled", "<DeleteMarkerReplication><Status>Disabled"),
            "two rules": lambda: self.source.rules.update(
                {BUCKET: RULE.replace("</Rule>", "</Rule>" + RULE[RULE.index("<Rule>"):RULE.index("</Rule>") + 7], 1)}),
            "rule back": lambda: self.target.rules.update({BUCKET: RULE}),
            "source tag": lambda: self.source.buckets.update({BUCKET: {}}),
            "target tag": lambda: self.target.buckets.update({BUCKET: {"avf-fixed-bucket": "other"}}),
            "source versions": lambda: self.source.history.pop(BUCKET),
            "target versions": lambda: self.target.history.pop(BUCKET),
            "source bucket": lambda: self.source.buckets.clear(),
            "target bucket": lambda: self.target.buckets.clear(),
            "source full": foreign(self.source),
            "target full": lambda: self.target.add_version(BUCKET, "someone-elses.txt", b"x", {}),
            "target marker": lambda: self.target.add_version(BUCKET, "someone-elses.txt"),
        }
        for name, spoil in cases.items():
            with self.subTest(name):
                self.start()
                if name == "source full":
                    spoil = foreign(self.source)
                spoil()
                for scenario in (FILES,) if name != "no rule" else TESTS:
                    temporary = tempfile.TemporaryDirectory()
                    self.addCleanup(temporary.cleanup)
                    self.dir = Path(temporary.name)
                    _, result = self.go(scenario)
                    self.assertEqual((result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                                     ("INCONCLUSIVE", "replication_setup_not_as_approved", "NOT_REQUIRED"))
                for stub in (self.source, self.target):
                    self.assertFalse([o for o in stub.operations() if o.startswith(("Put", "Delete", "Create", "Post"))])

    def test_both_clusters_are_checked_before_anything_is_written(self):
        for spoil, reason in (
            (lambda: setattr(self.target, "versions", ["other-version"]), "clusters_run_different_releases"),
            (lambda: [setattr(s, "versions", ["one", "two"]) for s in (self.source, self.target)], "clusters_run_different_releases"),
            (lambda: self.target.answers.update(ScopeCheck=(404, "NoSuchBucket", None)), "credential_not_limited"),
        ):
            with self.subTest(reason):
                self.start()
                spoil()
                _, result = self.go()
                self.assertEqual((result["run_status"], result["reason"]), ("ABORTED", reason))
                self.report()
        self.start()
        engine = self.engine()
        self.target.deployment_id = "someone-elses"
        result = engine.run()
        self.assertEqual((result["run_status"], result["reason"]), ("ABORTED", "cluster_identity_mismatch"))
        self.assertEqual(self.report()["clusters"][1]["identity_verification"], "FAILED")
        self.assertNotIn("PutObject", self.source.operations())
        facts = engine.check_target()
        self.assertEqual((facts["identity_matches"], facts["peer"]["identity_matches"]), (True, False))

    def test_a_second_run_on_either_cluster_is_refused(self):
        engine = self.engine()
        with engine._exclusive_cluster():
            with self.assertRaises(RunConflict):
                self.engine(run_id="second").run()
        with cluster_locks(["fake-deployment-b"], lock_directory("LOCAL_STAND_IN", self.dir)), self.assertRaises(RunConflict):
            self.engine(run_id="third").run()

    def test_profile_rules(self):
        validate_profile(self.profile())

        def broken(change):
            profile = self.profile()
            change(profile["environment"])
            with self.assertRaises(ProfileError):
                validate_profile(profile)

        for change in (
            lambda e: e["replication"].update(source="lab-b", destination="lab-a"),
            lambda e: e["replication"].update(bucket="avf-other"),
            lambda e: e["replication"].update(bucket="avf-repl-one-way"),
            lambda e: e["replication"].update(rule_destination="somewhere"),
            lambda e: e["replication"].pop("rule_destination"),
            lambda e: e["replication"].update(more="x"),
            lambda e: e.pop("replication"),
            lambda e: e["clusters"].pop(),
            lambda e: e["clusters"][1].pop("endpoint"),
            lambda e: e["clusters"][1].update(endpoint=e["clusters"][0]["endpoint"] + "/"),
            lambda e: e["clusters"][1].update(credentials=e["clusters"][0]["credentials"]),
        ):
            broken(change)

    def test_engine_needs_two_adapters_exactly_with_a_replication_profile(self):
        with self.assertRaises(ValueError):
            self.engine(peer=None)
        profile = self.profile()
        del profile["environment"]["replication"], profile["environment"]["clusters"][1]
        with self.assertRaises(ValueError):
            self.engine(profile=profile)
        with self.assertRaises(RunConflict):
            self.engine(profile=profile, peer=None).run()

    def test_run_id_cannot_look_like_a_fixed_bucket(self):
        for name in ("repl", "repl-1", "REPL_oneway"):
            with self.assertRaises(InvalidRunId):
                validate_run_id(name)
        validate_run_id("replica")

    def test_registry_accepts_only_fixed_buckets_and_own_names(self):
        registry = ResourceRegistry(self.dir / "registry.json", "r1")
        registry.initialize("a" * 32)

        def register(name, kind="replicated"):
            registry.register_intent(cluster_alias="lab-a", cluster_identity="i", scenario_id="s", resource_type=kind, name=name,
                                     created_at_utc="2026-01-01T00:00:00Z")

        register(f"{BUCKET}/{registry.prefix}x")
        register(f"{BUCKET}/{registry.prefix}x", "upload")
        for name, kind in ((f"{BUCKET}/avf-other", "replicated"), (f"customer/{registry.prefix}x", "replicated"),
                           (f"{registry.prefix}b/{registry.prefix}x", "replicated"), (BUCKET, "replicated"), (BUCKET, "bucket"),
                           (f"{BUCKET}/avf-other", "upload"), (f"{BUCKET}", "upload"),
                           (f"{BUCKET}/{registry.prefix}x", "object"), (f"{BUCKET}/{registry.prefix}x", "versions")):
            with self.subTest(name=name, kind=kind), self.assertRaises(OwnershipViolation):
                register(name, kind)

    def test_policy_keeps_the_fixed_buckets(self):
        statements = read_json(ROOT / "examples/runner-policy.json")["Statement"]
        denied = next(s for s in statements if s["Effect"] == "Deny" and s.get("Resource") == ["arn:aws:s3:::avf-repl-*"])
        self.assertLessEqual({"s3:CreateBucket", "s3:DeleteBucket", "s3:PutBucketTagging", "s3:PutBucketVersioning"}, set(denied["Action"]))
        allowed = {action for s in statements if s["Effect"] == "Allow" for action in s["Action"]}
        for scenario in TESTS:
            self.assertLessEqual(SCENARIOS[scenario].permissions, allowed)


class CleanupTests(ReplicationTestCase):
    def test_foreign_versions_are_never_deleted_on_either_side(self):
        for side in ("source", "target"):
            for body, metadata in ((b"foreign", {}), (b"foreign", {"x-amz-meta-avf-ownership-marker": "other"})):
                with self.subTest(side=side, metadata=metadata):
                    self.start()
                    stub = getattr(self, side)

                    def add(handler, stub=stub, body=body, metadata=metadata):
                        if self.target.operations().count("GetObject") == 1:
                            key = next(iter(self.source.history[BUCKET]))
                            stub.add_version(BUCKET, key, body, metadata)

                    self.target.answers["GetObject"] = add
                    engine, result = self.go()
                    self.assertEqual((result["cleanup_outcome"], result["cleanup_errors"]), ("FAILED", ["OwnershipViolation"]))
                    left = [v for versions in stub.history[BUCKET].values() for v in versions]
                    self.assertIn(b"foreign", [v["body"] for v in left])

    def test_a_bucket_that_lost_its_tag_stops_the_deletes(self):
        def untag(handler):
            self.source.buckets[BUCKET] = {}

        self.target.answers["GetObject"] = untag
        _, result = self.go()
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertNotIn("DeleteObject", self.source.operations())
        self.assertNotIn("DeleteObject", self.target.operations())

    def test_only_a_delete_marker_is_left(self):
        """It carries no mark of ours, so our random name in a tagged fixed bucket decides."""
        def keep_the_marker(change, version):
            return "never" if change == "delete" and version["body"] is None else None

        self.source.copy_fault = keep_the_marker
        engine, result = self.go(CHANGES)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"), result["cleanup_errors"])
        self.assertIn("DeleteObject", self.target.operations())
        self.assert_empty()

    def test_marker_in_a_bucket_without_its_tag_is_left_alone(self):
        def only_a_marker_without_a_tag(handler):
            if self.target.operations().count("GetObject") == 2:
                for name, versions in self.target.history[BUCKET].items():
                    self.target.history[BUCKET][name] = versions[-1:]
                self.target.buckets[BUCKET] = {}

        self.source.copy_fault = lambda change, version: "never" if change == "delete" else None
        self.target.answers["GetObject"] = only_a_marker_without_a_tag
        _, result = self.go(CHANGES)
        self.assertEqual(result["cleanup_errors"], ["OwnershipViolation"])
        self.assertNotIn("DeleteObject", self.target.operations())

    def test_copy_that_is_missing_although_reported_complete_stops_the_deletes(self):
        """It may still arrive after the cleanup, and so may a delete marker, whose status nobody can ask for."""
        def lose_the_marker(change, version):
            return "lost" if version["body"] is None else None

        for scenario, fault, deletes in ((FILES, lambda change, version: "lost", 0), (CHANGES, lose_the_marker, 2)):
            with self.subTest(scenario):
                self.start()
                self.source.copy_fault = fault
                _, result = self.go(scenario)
                self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
                self.assertEqual(self.source.operations().count("DeleteObject"), deletes)  # only those of the test itself
                self.assertNotIn("DeleteObject", self.target.operations())

    def test_foreign_version_that_appears_later_stops_the_delete(self):
        def add(name):
            self.source.add_version(BUCKET, name.partition("/")[2], b"foreign", {})

        real = replication._all_copied

        def copied_and_then_changed(run, name):
            answer = real(run, name)
            if answer:
                add(name)
            return answer

        with patch.object(replication, "_all_copied", copied_and_then_changed):
            _, result = self.go()
        self.assertEqual((result["cleanup_outcome"], set(result["cleanup_errors"])), ("FAILED", {"OwnershipViolation"}))
        self.assertNotIn("DeleteObject", self.source.operations())
        self.start()
        self.source.answers["PutObjectTagging"] = lambda handler: add(handler.path.partition("?")[0].strip("/")) if "tagging" in handler.query else None
        _, result = self.go(CHANGES)
        self.assertEqual(result["reason"], "framework_or_adapter_error")
        self.assertNotIn("DeleteObject", self.source.operations())

    def test_refused_delete_can_be_repeated(self):
        self.source.answers["DeleteObject"] = (403, "AccessDenied", None)
        engine, result = self.go(ONE_WAY)
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertIn(("lab-a", "CREATE_CONFIRMED"), self.states(engine))  # refused, so nothing was deleted
        self.source.answers.clear()
        self.assertEqual(self.engine(ONE_WAY).reconcile_and_cleanup(0)[0], "SUCCEEDED")
        self.assert_empty()

    def test_deletes_that_do_not_travel_are_finished_at_the_destination(self):
        self.source.copy_fault = lambda change, version: "never" if change == "delete" else None
        _, result = self.go()
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"))
        self.assertEqual(self.target.operations().count("DeleteObject"), 3)
        self.assert_empty()

    def test_source_that_never_reports_completion_keeps_everything(self):
        self.source.answers["HeadObject"] = lambda handler: [
            v.update(status="FAILED") for versions in self.source.history[BUCKET].values() for v in versions] and None
        _, result = self.go()
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
        self.assertNotIn("DeleteObject", self.source.operations())

    def test_delete_that_does_nothing_is_not_confirmed(self):
        self.target.answers["DeleteObject"] = lambda handler: send(handler, 204) or "handled"
        self.source.copy_fault = lambda change, version: "never" if change == "delete" else None
        engine, result = self.go()
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertNotIn("DELETE_CONFIRMED", {state for _, state in self.states(engine)})

    def test_unanswered_writes_stay_open_until_the_settle_period(self):
        def store_and_drop(handler):
            bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
            self.source.PutObject(_Silent(handler), bucket, key, handler.body)
            return drop(handler)

        for number, before in ((1, "NOT_CREATED"), (2, "DELETE_CONFIRMED")):
            for stored in (True, False):
                with self.subTest(number=number, stored=stored):
                    self.start()

                    def answer(handler, number=number, stored=stored):
                        if self.source.operations().count("PutObject") == number:
                            return store_and_drop(handler) if stored else drop(handler)

                    self.source.answers["PutObject"] = answer
                    engine, result = self.go(CHANGES)
                    self.assertEqual(result["reason"], "connectivity_failure")
                    if number == 1 and stored:
                        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
                    else:
                        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
                        again = self.engine(CHANGES)
                        self.assertEqual(again.reconcile_and_cleanup(3600)[0], "UNKNOWN")
                        again = self.engine(CHANGES)
                        # Never created is nothing to clean up; the other was deleted.
                        self.assertEqual(again.reconcile_and_cleanup(0)[0], "NOT_REQUIRED" if before == "NOT_CREATED" else "SUCCEEDED")
                        self.assertEqual({state for _, state in self.states(again)}, {before})
                    self.assert_empty()

    def test_late_write_after_the_first_cleanup_is_found(self):
        def lose_the_second(handler):
            if self.source.operations().count("PutObject") == 2:
                self.late = (handler.path.strip("/").partition("/")[2], handler.body,
                             {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta-")})
                return drop(handler)

        self.source.answers["PutObject"] = lose_the_second
        _, result = self.go(CHANGES)
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
        key, body, metadata = self.late
        self.source.add_version(BUCKET, key, body, metadata)
        self.source.travel("write", BUCKET, key, self.source.history[BUCKET][key][-1])
        self.assertEqual(self.engine(CHANGES).reconcile_and_cleanup(0)[0], "SUCCEEDED")
        self.assert_empty()

    def test_someone_else_removed_the_file(self):
        def vanish(handler):
            for stub in (self.source, self.target):
                stub.history[BUCKET].clear()

        self.target.answers["GetObject"] = vanish
        engine, result = self.go(ONE_WAY)
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
        self.assertIn(("lab-b", "MISSING"), self.states(engine))

    def test_unreachable_destination_deletes_nothing(self):
        def unreachable(handler):
            if "GetObject" in self.target.operations():
                return drop(handler)

        self.target.answers["ListObjectVersions"] = unreachable
        _, result = self.go()
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertNotIn("DeleteObject", self.source.operations())
        self.target.answers.clear()
        self.assertEqual(self.engine().reconcile_and_cleanup(0)[0], "SUCCEEDED")
        self.assert_empty()

    def test_reconcile_refuses_another_second_cluster(self):
        self.source.held = []
        self.go()
        engine = self.engine()
        self.target.deployment_id = "someone-elses"
        with self.assertRaises(RunConflict):
            engine.reconcile_and_cleanup(0)
        self.assertNotIn("DeleteObject", self.source.operations())

    def stop_after_each_change(self, scenario):
        """The process dies right after the service has applied a change, whichever it is."""
        self.start()
        self.go(scenario)
        count = sum(o in STEPS.values() for s in (self.source, self.target) for o in s.operations())
        self.assertGreater(count, 2)
        for stop_at in range(1, count + 1):
            with self.subTest(scenario=scenario, stop_at=stop_at):
                self.start()
                engine, changes = self.engine(scenario), [0]
                for adapter in (engine.adapter, engine.peer):
                    real = adapter._send

                    def dies(operation, *rest, real=real, **parameters):
                        answer = real(operation, *rest, **parameters)
                        if operation in STEPS:
                            changes[0] += 1
                            if changes[0] == stop_at:
                                raise SimulatedInterruption
                        return answer

                    adapter._send = dies
                with self.assertRaises(SimulatedInterruption):
                    engine.run()
                self.assertIn(self.engine(scenario).reconcile_and_cleanup(0)[0], ("SUCCEEDED",))
                self.assert_empty()

    # One test each, so that they can run at the same time.
    def test_copying_files_stopped_after_each_change(self):
        self.stop_after_each_change(FILES)

    def test_copying_changes_stopped_after_each_change(self):
        self.stop_after_each_change(CHANGES)

    def test_one_way_stopped_after_each_change(self):
        self.stop_after_each_change(ONE_WAY)

    def test_upload_stopped_after_each_change(self):
        self.stop_after_each_change(UPLOAD)


class TwelfthReviewTests(ReplicationTestCase):
    """Each showed a defect that an independent review had found."""

    def verdict(self, result):
        """What a release comparison makes of this result if there was no earlier passing run."""
        from aistor_validation.compare import DATA_CHECKS
        return bool(self.failed(result) & DATA_CHECKS)

    def made(self, result):
        return {a["name"] for a in result["assertions"]}

    def arrive_after(self, *seconds):
        """Every write is copied that long after it was sent, whatever the test is doing then."""
        self.source.held, writes = [], []

        def written(handler):
            writes.append(time.monotonic())

        def deliver_due(handler):
            for change in list(self.source.held or ()):
                number = self.numbers.setdefault(change[3]["id"], len(self.numbers))
                if number >= len(seconds) or time.monotonic() - writes[number] >= seconds[number]:
                    self.source.held.remove(change)
                    self.source.copy(*change)

        self.numbers = {}
        self.source.answers["PutObject"] = written
        self.target.answers["ListObjectVersions"] = self.target.answers["HeadObject"] = deliver_due

    def test_each_file_has_its_own_five_minutes_from_its_write(self):
        for scenario in (FILES, CHANGES):
            with self.subTest(scenario), patch.object(replication, "COPY_LIMIT_SECONDS", 0.8), patch.object(replication, "TOLERANCE_SECONDS", 0.1):
                self.start()
                self.arrive_after(0.5, 1.1, 1.7)
                _, result = self.go(scenario)
                self.assertIn("copies_arrive_in_time", self.failed(result))
                late = next(a for a in result["assertions"] if a["name"] == "copies_arrive_in_time")["observed"]
                self.assertEqual(late.count("|"), 1, late)  # two of three
                self.assertNotIn("completed_copies_are_there", self.failed(result))

    def test_measured_time_starts_with_the_write(self):
        with patch.object(replication, "COPY_LIMIT_SECONDS", 5):
            self.arrive_after(0.3, 0.6, 0.9)
            _, result = self.go()
        self.assertEqual(result["observed_test_outcome"], "PASS")
        times = [e["elapsed_ms"] for e in self.report()["evidence"] if e["operation"] == "CopyArrived"]
        self.assertEqual(len(times), 3)
        for measured, least in zip(sorted(times), (300, 600, 900)):
            self.assertGreaterEqual(measured, least)

    def test_first_seen_after_the_limit_is_late(self):
        """The look at the limit found it, but its answer took so long that nobody can tell."""
        def slow(handler):
            if "PutObject" in self.source.operations():
                time.sleep(0.4)

        self.target.answers["ListObjectVersions"] = slow
        with patch.object(replication, "COPY_LIMIT_SECONDS", 0.1), patch.object(replication, "TOLERANCE_SECONDS", 0.1):
            _, result = self.go()
        self.assertIn("copies_arrive_in_time", self.failed(result))

    def test_late_copy_is_compared(self):
        self.source.held = []
        self.source.copy_fault = lambda change, version: {"body": b"damaged", "metadata": {}, "tags": {"x": "y"}, "status": "none"}

        def arrives(handler):
            if self.source.held is not None:
                self.source.deliver()

        self.source.answers["HeadObject"] = arrives
        _, result = self.go()
        self.assertLessEqual({"copies_arrive_in_time", "copies_have_the_same_content", "copies_have_the_same_metadata",
                              "copies_have_the_same_tags", "copies_are_marked_as_replicas"}, self.failed(result))
        self.assertTrue(self.verdict(result))

    def test_nothing_passes_about_copies_that_never_came(self):
        compared = {"copies_have_the_same_content", "copies_have_the_same_metadata", "copies_have_the_same_tags", "copies_are_marked_as_replicas"}
        self.source.held = []
        _, result = self.go()
        self.assertFalse(self.made(result) & compared)
        self.assertEqual(result["observed_test_outcome"], "FAIL")
        self.assertFalse(self.verdict(result))  # late, not lost
        # One of three missing: the others say nothing about it, but a wrong one still counts.
        for wrong in (False, True):
            self.start()
            self.source.copy_fault = lambda change, version, wrong=wrong: (
                None if change != "write" else "never" if version["body"] == b"" else {"body": b"other"} if wrong else None)
            _, result = self.go()
            self.assertEqual(self.made(result) & compared, {"copies_have_the_same_content"} if wrong else set())
            self.assertEqual(self.verdict(result), wrong)

    def test_absence_counts_only_if_the_control_travelled(self):
        self.source.held = []
        _, result = self.go(ONE_WAY)
        self.assertNotIn("nothing_is_copied_back", self.made(result))
        self.assertIn("destination_keeps_its_own_file", self.made(result))
        self.assertEqual(result["reason"], "assertion_failed")

    def test_every_test_asks_for_the_replica_mark(self):
        for scenario in TESTS:
            with self.subTest(scenario):
                self.start()
                self.source.copy_fault = lambda change, version: {"status": "none"}
                _, result = self.go(scenario)
                self.assertEqual(self.failed(result), {"copies_are_marked_as_replicas"})

    def test_the_test_itself_deletes_nothing_before_the_source_is_done(self):
        self.source.answers["HeadObject"] = lambda handler: [
            v.update(status="PENDING") for versions in self.source.history[BUCKET].values() for v in versions] and None
        _, result = self.go(CHANGES)
        self.assertEqual(self.failed(result), {"source_reports_the_copies_as_completed"})
        self.assertNotIn("DeleteObject", self.source.operations())

    def test_source_that_keeps_a_version_stops_the_delete_at_the_destination(self):
        self.source.answers["DeleteObject"] = lambda handler: send(handler, 204) or "handled"
        _, result = self.go()
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertNotIn("DeleteObject", self.target.operations())
        self.source.answers.clear()
        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_write_that_lands_during_the_cleanup_can_be_reconciled(self):
        late = []

        def lose_the_second(handler):
            if self.source.operations().count("PutObject") == 2:
                late.append((handler.path.strip("/").partition("/")[2], handler.body,
                             {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta-")}))
                return drop(handler)

        def lands(handler):
            if late and "DeleteObject" in self.source.operations():
                key, body, metadata = late.pop()
                self.source.add_version(BUCKET, key, body, metadata)
                self.source.travel("write", BUCKET, key, self.source.history[BUCKET][key][-1])

        self.source.answers["PutObject"], self.target.answers["ListObjectVersions"] = lose_the_second, lands
        _, result = self.go(CHANGES)
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertNotIn("DeleteObject", self.target.operations())
        self.assertEqual(self.engine(CHANGES).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_nothing_is_called_deleted_without_a_delete(self):
        real = replication._all_copied

        def by_hand():
            for stub in (self.source, self.target):
                stub.history[BUCKET].clear()

        def foreign():
            for key in list(self.source.history[BUCKET]):
                self.source.add_version(BUCKET, key, b"foreign", {})

        for meddle, first in ((foreign, "FAILED"), (by_hand, "UNKNOWN")):
            with self.subTest(first):
                self.start()

                def copied_and_then_changed(run, name):
                    answer = real(run, name)
                    if answer:
                        meddle()
                    return answer

                with patch.object(replication, "_all_copied", copied_and_then_changed):
                    engine, result = self.go()
                self.assertEqual(result["cleanup_outcome"], first)
                self.assertFalse({"DELETE_INTENT", "CLEANUP_FAILED", "DELETE_CONFIRMED"} & {state for _, state in self.states(engine)})
                by_hand()
                again = self.engine()
                self.assertEqual(again.reconcile_and_cleanup(0)[0], "UNKNOWN")
                self.assertIn(("lab-a", "MISSING"), self.states(again))
                self.assertNotIn("DeleteObject", self.source.operations() + self.target.operations())

    def test_foreign_version_at_the_destination_leaves_the_state_alone(self):
        """It appears after the source was emptied."""
        def appears(handler):
            if "DeleteObject" in self.source.operations():
                for key, versions in self.target.history[BUCKET].items():
                    if not any(v["body"] == b"foreign" for v in versions):
                        self.target.add_version(BUCKET, key, b"foreign", {})

        self.source.copy_fault = lambda change, version: "never" if change == "delete" else None
        self.target.answers["ListObjectVersions"] = appears
        engine, result = self.go()
        self.assertEqual((result["cleanup_outcome"], set(result["cleanup_errors"])), ("FAILED", {"OwnershipViolation"}))
        self.assertNotIn("DeleteObject", self.target.operations())
        self.assertNotIn(("lab-b", "CLEANUP_FAILED"), self.states(engine))

    def test_both_adapters_are_checked(self):
        with self.assertRaisesRegex(ValueError, "redaction"):
            self.engine(known_secrets=CREDENTIALS.secret_values())
        slow = S3Adapter(endpoint=self.target.url, credentials=OTHER, request_timeout_seconds=9, max_object_size_bytes=1)
        with self.assertRaisesRegex(ValueError, "limits"):
            self.engine(peer=slow)
        mixed = self.engine().peer
        mixed.execution_target = "AISTOR"
        with self.assertRaisesRegex(ValueError, "both simulated"):
            self.engine(peer=mixed)


class UploadTestCase(ReplicationTestCase):
    """Uploads in parts into a bucket that no run owns, and that never goes away."""

    def answer(self, operation, number, answer):
        def replace(handler):
            if self.source.operations().count(operation) == number:
                return answer(handler)

        self.source.answers[operation] = replace

    def open_uploads(self):
        return [upload["name"] for upload in self.source.uploads.values()]

    def stored_and_dropped(self, operation):
        def answer(handler):
            bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
            getattr(self.source, operation)(_Silent(handler), bucket, key, handler.body)
            return drop(handler)
        return answer


class UploadTests(UploadTestCase):
    def test_failed_part_leaves_no_upload(self):
        self.answer("UploadPart", 2, drop)
        engine, result = self.go(UPLOAD)
        self.assertEqual((result["reason"], result["cleanup_outcome"]), ("connectivity_failure", "UNKNOWN"))  # the part could still arrive
        self.assertEqual(self.open_uploads(), [])
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_unanswered_start_and_end(self):
        for operation in ("CreateMultipartUpload", "CompleteMultipartUpload"):
            for stored in (True, False):
                with self.subTest(operation=operation, stored=stored):
                    self.start()
                    self.answer(operation, 1, self.stored_and_dropped(operation) if stored else drop)
                    _, result = self.go(UPLOAD)
                    self.assertEqual(result["reason"], "connectivity_failure")
                    self.assertIn(result["cleanup_outcome"], ("SUCCEEDED", "UNKNOWN"))
                    if result["cleanup_outcome"] == "UNKNOWN":
                        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(3600)[0], "UNKNOWN")
                        wanted = "NOT_REQUIRED" if operation == "CreateMultipartUpload" else "SUCCEEDED"
                        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0), (wanted, []))
                    self.assert_empty()

    def test_upload_is_ended_before_its_file_is_judged(self):
        """The completion is unanswered, and takes effect only if the upload is still there by then."""
        late = []

        def later(handler):
            late.append((_Silent(handler), *handler.path.partition("?")[0].strip("/").partition("/")[::2], handler.body))
            return drop(handler)

        def lands(handler):  # while cleanup looks at the second cluster
            if late:
                self.source.CompleteMultipartUpload(*late.pop())

        self.answer("CompleteMultipartUpload", 1, later)
        self.target.answers["ListObjectVersions"] = lands
        _, result = self.go(UPLOAD)
        self.assertEqual((result["cleanup_outcome"], late, self.source.history[BUCKET]), ("UNKNOWN", [], {}))
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0)[0], "SUCCEEDED")

    def test_slow_copy_does_not_spoil_the_record_of_the_upload(self):
        self.source.held = []
        self.answer("CompleteMultipartUpload", 1, self.stored_and_dropped("CompleteMultipartUpload"))
        _, result = self.go(UPLOAD)
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0)[0], "UNKNOWN")  # long after the settle period
        self.source.deliver()
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_upload_in_a_bucket_that_lost_its_tag_is_left_alone(self):
        def untag(handler):
            self.source.buckets[BUCKET] = {}
            return drop(handler)

        self.answer("UploadPart", 2, untag)
        _, result = self.go(UPLOAD)
        self.assertEqual((result["cleanup_outcome"], result["cleanup_errors"]), ("FAILED", ["OwnershipViolation"]))
        self.assertNotIn("AbortMultipartUpload", self.source.operations())

    def test_other_names_uploads_are_left_alone(self):
        self.source.uploads["foreign"] = {"name": (BUCKET, "avf-someone-elses.bin"), "metadata": {}, "parts": {}, "tags": {}}
        self.answer("UploadPart", 2, drop)
        self.go(UPLOAD)
        self.assertEqual(self.open_uploads(), [(BUCKET, "avf-someone-elses.bin")])

    def test_nothing_is_deleted_while_the_copy_is_still_being_sent(self):
        def sending(handler):
            key = next(iter(self.source.history[BUCKET]))
            self.target.uploads["copy"] = {"name": (BUCKET, key), "metadata": {}, "parts": {}, "tags": {}}

        self.target.answers["GetObject"] = sending
        _, result = self.go(UPLOAD)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "UNKNOWN"))
        self.assertNotIn("DeleteObject", self.source.operations())
        self.target.uploads.clear()
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_a_version_id_is_needed(self):
        self.answer("CompleteMultipartUpload", 1,
                    lambda handler: send(handler, 200, b'<R><ETag>"stub-2"</ETag></R>') or "handled")
        _, result = self.go(UPLOAD)
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("FAIL", "product_error"))


class ThirteenthReviewTests(UploadTestCase):
    """Defects that the second review of the replication code had found."""

    def by_hand(self):
        for stub in (self.source, self.target):
            stub.history[BUCKET].clear()

    def test_abort_whose_answer_is_lost_is_still_our_abort(self):
        self.source.answers.update(CompleteMultipartUpload=drop, AbortMultipartUpload=self.stored_and_dropped("AbortMultipartUpload"))
        _, result = self.go(UPLOAD)
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertEqual(self.open_uploads(), [])
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(3600)[0], "UNKNOWN")  # the completion could still arrive
        again = self.engine(UPLOAD)
        self.assertEqual(again.reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertIn(("lab-a", "DELETE_CONFIRMED"), self.states(again))
        self.report()
        self.assert_empty()

    def test_upload_that_vanished_without_our_abort_is_missing(self):
        """Also if an abort was tried, but could not even be sent, or was clearly refused."""
        for answer in (None, (403, "AccessDenied", None)):
            with self.subTest(answer=answer):
                self.start()

                def lost(handler, answer=answer):
                    if answer is None:
                        self.source.uploads.clear()
                    return drop(handler)

                self.source.answers["CompleteMultipartUpload"] = lost
                if answer:
                    self.source.answers["AbortMultipartUpload"] = answer
                self.go(UPLOAD)
                self.source.uploads.clear()
                again = self.engine(UPLOAD)
                self.assertEqual(again.reconcile_and_cleanup(0)[0], "UNKNOWN")
                self.assertIn(("lab-a", "MISSING"), self.states(again))

    def test_changes_that_are_seen_too_late_fail(self):
        checks = {"PutObjectTagging": "changed_tags_are_copied", "version": "permanent_delete_is_copied", "marker": "delete_marker_is_copied"}
        for change, check in checks.items():
            with self.subTest(change):
                self.start()
                slow = []

                def changed(handler, change=change):
                    if change == "PutObjectTagging" or ("versionId" in handler.query) == (change == "version"):
                        slow.append(1)

                def answer(handler):
                    if slow:
                        slow.clear()
                        time.sleep(0.6)

                self.source.answers["PutObjectTagging" if change == "PutObjectTagging" else "DeleteObject"] = changed
                self.target.answers["GetObjectTagging"] = self.target.answers["ListObjectVersions"] = answer
                with patch.object(replication, "COPY_LIMIT_SECONDS", 0.3), patch.object(replication, "TOLERANCE_SECONDS", 0.1):
                    _, result = self.go(CHANGES)
                self.assertEqual(self.failed(result), {check}, result["reason"])

    def test_what_was_already_wrong_is_kept_when_a_later_request_fails(self):
        def breaks_after(stub, operation, number):
            def answer(handler):
                if stub.operations().count(operation) > number:
                    return drop(handler)
            stub.answers[operation] = answer

        # Lost, late, without its mark, and with other metadata or tags.
        for fault, broken, expected in (
            ("lost", ("source", "HeadObject", 1), {"completed_copies_are_there", "copies_arrive_in_time"}),
            ("never", ("source", "HeadObject", 1), {"copies_arrive_in_time"}),
            ({"status": "none"}, ("target", "HeadObject", 1), {"copies_are_marked_as_replicas"}),
            ({"metadata": {}, "tags": {"x": "y"}}, ("target", "GetObjectTagging", 1), {"copies_have_the_same_metadata", "copies_have_the_same_tags"}),
        ):
            with self.subTest(expected):
                self.start()
                self.source.copy_fault = lambda change, version, fault=fault: fault if change == "write" else None
                breaks_after(getattr(self, broken[0]), *broken[1:])
                _, result = self.go()
                self.assertEqual((result["observed_test_outcome"], self.failed(result)), ("FAIL", expected))

    def test_late_is_kept_when_waiting_for_another_file_fails(self):
        looks = []

        def answer(handler):  # the first look finds the first file overdue; the second one breaks
            if self.source.operations().count("PutObject") == 3:
                looks.append(1)
                if len(looks) > 1:
                    return drop(handler)

        def slow(handler):
            if self.source.operations().count("PutObject") == 2:
                time.sleep(0.6)

        self.source.answers["PutObject"], self.target.answers["ListObjectVersions"] = slow, answer
        self.source.copy_fault = lambda change, version: "never"
        with patch.object(replication, "COPY_LIMIT_SECONDS", 0.4):
            _, result = self.go()
        self.assertEqual((result["observed_test_outcome"], self.failed(result)), ("FAIL", {"copies_arrive_in_time"}))

    def test_version_that_appears_after_the_check_is_not_deleted_before_it_is_copied(self):
        real, added = replication._all_copied, []

        def copied_and_then_another(run, name):
            answer = real(run, name)
            if answer and not added:
                key = name.partition("/")[2]
                self.source.held = []
                newest = self.source.history[BUCKET][key][-1]
                added.append(self.source.add_version(BUCKET, key, b"unanswered write", newest["metadata"]))
                self.source.travel("write", BUCKET, key, self.source.history[BUCKET][key][-1])
            return answer

        with patch.object(replication, "_all_copied", copied_and_then_another):
            _, result = self.go(ONE_WAY)
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")
        self.assertIn(added[0], [v["id"] for versions in self.source.history[BUCKET].values() for v in versions])
        self.source.deliver()
        self.assertEqual(self.engine(ONE_WAY).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_refused_or_unsent_delete_is_not_recorded_as_sent(self):
        self.source.answers["DeleteObject"] = (403, "AccessDenied", None)
        engine, result = self.go()
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertFalse({"DELETE_INTENT", "CLEANUP_FAILED"} & {state for _, state in self.states(engine)})
        self.by_hand()
        again = self.engine()
        self.assertEqual(again.reconcile_and_cleanup(0)[0], "UNKNOWN")
        self.assertIn(("lab-a", "MISSING"), self.states(again))

    def test_delete_that_worked_in_part_is_recorded(self):
        def second_is_refused(handler):
            if self.source.operations().count("DeleteObject") == 4:  # two by the test itself
                return send(handler, 403, error("AccessDenied")) or "handled"

        self.source.answers["DeleteObject"] = second_is_refused
        engine, result = self.go(CHANGES)
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertEqual(self.states(engine), {("lab-a", "CLEANUP_FAILED"), ("lab-b", "DELETE_INTENT")})
        self.source.answers.clear()
        self.assertEqual(self.engine(CHANGES).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_nothing_is_deleted_at_the_destination_while_it_receives_parts(self):
        def someone_removes_the_file(handler):
            for key in list(self.source.history[BUCKET]):
                self.target.uploads["copy"] = {"name": (BUCKET, key), "metadata": {}, "parts": {}, "tags": {}}
            self.source.history[BUCKET].clear()

        for empty in (False, True):
            with self.subTest(empty=empty):
                self.start()

                def meddle(handler, empty=empty):
                    someone_removes_the_file(handler)
                    if empty:
                        self.target.history[BUCKET].clear()

                self.target.answers["GetObject"] = (lambda handler: None) if empty else meddle
                self.target.answers["GetObjectTagging"] = meddle if empty else (lambda handler: None)
                engine, result = self.go(UPLOAD)
                self.assertEqual(result["cleanup_outcome"], "FAILED")
                self.assertNotIn("DeleteObject", self.target.operations())
                self.assertFalse({"DELETE_CONFIRMED", "NOT_CREATED"} & {
                    r["state"] for r in engine.registry.ordered_records() if r["resource_type"] == "replicated"})
                self.target.uploads.clear()
                self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0), ("UNKNOWN", []))  # the source's is missing
                self.assert_empty()

    def test_name_with_an_open_upload_is_not_used(self):
        def appears(handler):
            prefix = handler.query.get("prefix")
            self.source.uploads.setdefault("foreign", {"name": (BUCKET, prefix), "metadata": {}, "parts": {}, "tags": {}})

        self.source.answers["ListMultipartUploads"] = appears
        _, result = self.go(UPLOAD)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("ERROR", "NOT_REQUIRED"))
        self.assertFalse({"CreateMultipartUpload", "AbortMultipartUpload"} & set(self.source.operations()))


class _Silent:
    """Lets the stand-in do its work without sending the answer."""

    def __init__(self, handler):
        self.headers, self.query, self.command = handler.headers, handler.query, "HEAD"

    def __getattr__(self, name):
        return lambda *_: None


class WaitTests(unittest.TestCase):
    def test_asks_once_more_when_the_time_is_up(self):
        clock, answers = [0.0], []

        def look():
            answers.append(clock[0])
            return clock[0] >= 5

        with patch.object(replication.time, "monotonic", lambda: clock[0]), \
                patch.object(replication.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)):
            self.assertTrue(replication.wait_for(look, 5))
            self.assertEqual(answers[-1], 5)
            clock[0], count = 100.0, len(answers)
            self.assertFalse(replication.wait_for(lambda: answers.append(clock[0]), 300))
            self.assertEqual(answers[-1], 400)
            self.assertLess(len(answers) - count, 45)

    def watch(self, look, limit, stop_at=float("inf")):
        clock = [0.0]

        def checkpoint():
            if clock[0] >= stop_at:
                raise KeyError

        with patch.object(replication.time, "monotonic", lambda: clock[0]), \
                patch.object(replication.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)):
            try:
                return replication.watch(Mock(_checkpoint=checkpoint), lambda: look(clock[0]), limit), clock[0]
            except (ResponseLost, KeyError) as exc:
                return type(exc), clock[0]

    def test_long_wait_looks_until_the_end_but_seldom(self):
        looks = []
        self.assertEqual(self.watch(looks.append, replication.WATCH_SECONDS), (False, 86400))
        self.assertEqual(looks[-1], 86400)
        self.assertLess(len(looks), 1600)
        gaps = [b - a for a, b in zip(looks, looks[1:])]
        self.assertLessEqual(max(gap for gap, at in zip(gaps, looks) if at < 600), 10.01)
        self.assertLessEqual(max(gaps), 60.01)

    def test_long_wait_can_be_stopped_between_two_looks(self):
        self.assertEqual(self.watch(lambda now: None, 86400, stop_at=5000)[0], KeyError)
        for second in range(5000, 5060, 7):
            self.assertLessEqual(self.watch(lambda now: None, 86400, stop_at=second)[1], second + 1)

    def test_long_wait_ends_if_the_other_cluster_stays_away(self):
        def gone(now):
            if now > 7200:
                raise ResponseLost("no answer")

        why, when = self.watch(gone, 86400)
        self.assertIs(why, ResponseLost)
        self.assertTrue(7200 - 61 + 1800 <= when <= 7200 + 1900, when)  # counted from the last good look
        self.assertEqual(self.watch(lambda now: gone(now + 7201), 86400)[1] // 60, 30)  # also from the start, when it looks often

        def sometimes(now, good=[0.0]):
            if now < good[0] + 1500:
                raise ResponseLost("no answer")
            good[0] = now

        self.assertEqual(self.watch(sometimes, 7200, stop_at=7000)[0], KeyError)  # single answers in between are enough

    def test_long_wait_whose_last_look_fails_does_not_say_missing(self):
        def last(now):
            if now >= 100:
                raise ResponseLost("no answer")

        why, when = self.watch(last, 100)
        self.assertIs(why, ResponseLost)
        self.assertTrue(400 <= when <= 420, when)  # it tries again for five minutes

        def recovers(now):
            if 100 <= now < 300:
                raise ResponseLost("no answer")

        self.assertIs(self.watch(recovers, 100)[0], False)

    def test_kinds_of_errors_that_a_restart_can_bring(self):
        for kind in (ResponseLost, RequestTimeout, RequestNotSent, ServiceBusy, UnexpectedAnswer, PermissionDenied, ProductError, ResourceNotFound):
            def look(now, kind=kind):
                if 100 < now < 1000:
                    raise kind("synthetic")
                return now >= 1000

            with self.subTest(kind=kind.__name__):
                self.assertIs(self.watch(look, 86400)[0], True)

    def test_times_are_never_better_than_what_was_seen(self):
        clock, answers = [10.0], ["nothing", "one"]

        def look():
            clock[0] += 5  # a slow answer
            return answers.pop(0)

        change = replication._Change("", "a.txt", look, "nothing", "one")
        with patch.object(replication.time, "monotonic", lambda: clock[0]):
            change.arrived(0, False)
            change.arrived(0, False)
        self.assertEqual((change.missing_after, change.seen_after), (10.0, 20.0))

    def test_files_written_far_apart_keep_their_own_limits(self):
        clock, gave_up = [0.0], {}

        class File:
            def __init__(self, name, written):
                self.name, self.ids, self.written = name, {"one": name}, {"one": written}

            def took(self, what, started, done):
                gave_up[self.name] = (what, clock[0])

        files = [(File("early", -200.0), "one"), (File("late", 0.0), "one"), (File("copied", 0.0), "one")]
        with patch.object(replication.time, "monotonic", lambda: clock[0]), \
                patch.object(replication.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)), \
                patch.object(replication, "_versions", lambda run, name, destination: {"files": ["copied"] if clock[0] >= 50 else []}):
            seen = {}
            replication._wait_for_copies(None, files, seen)
        self.assertEqual({name: gave_up[name] for name in ("early", "late")}, {"early": ("CopyNotArrived", 100), "late": ("CopyNotArrived", 300)})
        self.assertEqual([file.name for (file, _), after in seen.items() if after is not None], ["copied"])
        self.assertTrue(50 <= seen[files[2]] <= 60)


class FourteenthReviewTests(UploadTestCase):
    """Defects that the third review of the replication code had found."""

    def purge_slowly(self, seconds, status):
        """The source goes on listing a permanently deleted version for a while, but no longer answers for it."""
        waiting = {}

        def delete(handler):
            version = handler.query.get("versionId")
            if not version:
                return None
            key = handler.path.partition("?")[0].strip("/").partition("/")[2]
            for entry in self.source.history[BUCKET].get(key, []):
                if entry["id"] == version:
                    waiting[version] = (time.monotonic() + seconds, key)
                    self.source.travel("delete", BUCKET, key, entry)
            return send(handler, 204, headers={"x-amz-version-id": version}) or "handled"

        def finish(handler=None):
            for version, (when, key) in list(waiting.items()):
                if time.monotonic() >= when:
                    versions = self.source.history[BUCKET][key]
                    versions[:] = [entry for entry in versions if entry["id"] != version]
                    self.source.show_current(BUCKET, key)
                    del waiting[version]

        def head(handler):
            finish()
            if handler.query.get("versionId") in waiting:
                return send(handler, status) or "handled"

        self.source.answers.update(DeleteObject=delete, ListObjectVersions=finish, HeadObject=head)

    def test_source_may_take_a_moment_for_its_own_permanent_delete(self):
        for scenario in TESTS:
            for status in (405, 404) if scenario == CHANGES else (405,):
                with self.subTest(scenario=scenario, status=status):
                    self.start()
                    self.purge_slowly(0.3, status)
                    with patch.object(replication, "COPY_LIMIT_SECONDS", 3):
                        _, result = self.go(scenario)
                    self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"),
                                     (result["reason"], result["cleanup_errors"]))
                    self.assert_empty()

    def test_source_that_never_finishes_its_permanent_delete_is_named(self):
        self.purge_slowly(3600, 405)
        _, result = self.go(CHANGES)
        self.assertEqual((result["observed_test_outcome"], self.failed(result)), ("FAIL", {"source_finishes_the_permanent_delete"}))
        self.assertNotEqual(result["cleanup_outcome"], "SUCCEEDED")

    def test_cleanup_does_not_succeed_while_the_source_lists_a_version(self):
        self.purge_slowly(3600, 405)
        engine, result = self.go(FILES)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "FAILED"))
        self.assertNotIn("DELETE_CONFIRMED", {state for _, state in self.states(engine)})

    def test_cleanup_waits_for_a_permanent_delete_that_is_still_travelling(self):
        """The source lists the version, but does not answer for it."""
        for status in (404, 405):
            with self.subTest(status):
                self.start()
                self.purge_slowly(1.0, status)
                with patch.object(replication, "COPY_LIMIT_SECONDS", 5):
                    engine = self.engine(CHANGES)
                    delete = engine._delete_version

                    def delete_and_cancel(name, version=None, delete=delete, engine=engine, **options):
                        answer = delete(name, version, **options)
                        engine.request_cancel()
                        return answer

                    with patch.object(engine, "_delete_version", delete_and_cancel):
                        result = engine.run()
                self.assertEqual((result["run_status"], result["cleanup_outcome"], result["cleanup_errors"]), ("CANCELLED", "SUCCEEDED", []))
                self.assert_empty()

    def test_cleanup_that_gets_no_clear_answer_after_its_first_look(self):
        for times, outcome in ((1, "SUCCEEDED"), (10 ** 6, "FAILED")):  # and not UNKNOWN, which would hide the reason
            with self.subTest(outcome):
                self.start()
                engine, real, asked = self.engine(CHANGES), replication._all_copied, []

                def copied(run, name, real=real, asked=asked, times=times):
                    asked.append(name)
                    if len(asked) <= times:
                        raise ResourceNotFound("not there")
                    return real(run, name)

                with patch.object(replication, "_all_copied", copied), patch.object(replication, "COPY_LIMIT_SECONDS", 1.5):
                    self.assertEqual(engine.run()["cleanup_outcome"], outcome)
                self.assertGreater(len(asked), 1)

    def test_first_delete_whose_answer_is_lost_is_ours(self):
        self.answer("DeleteObject", 1, self.stored_and_dropped("DeleteObject"))
        _, result = self.go(ONE_WAY)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "FAILED"))
        again = self.engine(ONE_WAY)
        self.assertEqual(again.reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assert_empty()

    def test_upload_that_someone_else_ended_after_a_refused_abort_is_missing(self):
        self.answer("UploadPart", 2, lambda handler: send(handler, 403, error("AccessDenied")) or "handled")
        self.source.answers["AbortMultipartUpload"] = (403, "AccessDenied", None)
        _, result = self.go(UPLOAD)
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.source.uploads.clear()
        again = self.engine(UPLOAD)
        self.assertEqual(again.reconcile_and_cleanup(0)[0], "UNKNOWN")
        self.assertIn(("lab-a", "MISSING"), self.states(again))

    def test_abort_that_worked_is_ours_even_if_the_look_after_it_is_refused(self):
        self.answer("UploadPart", 2, lambda handler: send(handler, 403, error("AccessDenied")) or "handled")

        def refused(handler):
            if "AbortMultipartUpload" in self.source.operations():
                return send(handler, 403, error("AccessDenied")) or "handled"

        self.source.answers["ListMultipartUploads"] = refused
        _, result = self.go(UPLOAD)
        self.assertEqual((result["cleanup_outcome"], self.open_uploads()), ("FAILED", []))
        self.source.answers.clear()
        self.assertEqual(self.engine(UPLOAD).reconcile_and_cleanup(0), ("SUCCEEDED", []))

    def test_second_of_two_aborts_is_refused(self):
        """The first one worked, so the note that an abort was sent must stay."""
        def another(handler):
            upload = next(iter(self.source.uploads.values()))
            self.source.uploads["another"] = {**upload, "parts": {}}
            return send(handler, 403, error("AccessDenied")) or "handled"

        self.answer("UploadPart", 2, another)
        self.answer("AbortMultipartUpload", 2, lambda handler: send(handler, 403, error("AccessDenied")) or "handled")
        engine, result = self.go(UPLOAD)
        self.assertEqual((result["cleanup_outcome"], len(self.open_uploads())), ("FAILED", 1))
        record = next(r for r in engine.registry.ordered_records() if r["resource_type"] == "upload")
        self.assertIn("abort_sent_utc", record)
        self.assertEqual(record["state"], "CLEANUP_FAILED")
