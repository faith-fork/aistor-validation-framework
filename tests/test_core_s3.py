"""The core S3 scenarios against the local stand-in. Nothing here is evidence about AIStor."""

import tempfile
import unittest
from pathlib import Path

from aistor_validation.engine import RunConflict
from aistor_validation.errors import PermissionDenied, ResponseLost, StorageFull
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.registry import OwnershipViolation
from aistor_validation.reporting import _parity, render_html
from aistor_validation.scenarios import OBJECT_ID, SCENARIOS
from tests.s3_stub import error, send
from tests.test_fake_execution import RUN_ID, new_engine
from tests.test_s3_engine import EngineTests


CORE = ("S3-OBJ-002", "S3-OBJ-004", "S3-OBJ-006", "S3-OBJ-008", "S3-OBJ-010")
CHANGES = {"create_bucket", "put_bucket_tagging", "put_object", "copy_object", "put_object_tagging",
           "delete_object_tagging", "delete_object", "delete_bucket"}


class CoreTestCase(EngineTests):
    """Reuses the helpers of EngineTests, not its tests."""

    def core(self, scenario, adapter=None):
        engine = self.engine(adapter, scenario_id=scenario)
        return engine, engine.run()

    def in_new_directory(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)


for _name in [name for name in dir(EngineTests) if name.startswith("test_")]:
    setattr(CoreTestCase, _name, None)


class ScenarioTests(CoreTestCase):
    def test_each_scenario_passes_and_leaves_nothing(self):
        for scenario in CORE:
            with self.subTest(scenario):
                self.in_new_directory()
                _, result = self.core(scenario)
                report = self.check_files()
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"))
                self.assertTrue(report["clean_pass"])
                self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))
                used = {e["operation"] for e in report["evidence"]} - {
                    "Assertion", "InspectBucket", "InspectObject", "ReadUserPolicy", "GetBucketPolicy"}
                self.assertEqual(used, set(SCENARIOS[scenario].operations))
                self.assertIsNotNone(SCENARIOS[scenario].aws_reference)

    def test_every_check_can_fail(self):
        """Each kind of wrong answer fails exactly the checks that are about it."""
        stub = self.stub

        def keep_first(handler):
            if stub.operations().count("PutObject") == 2:
                send(handler, 200, headers={"ETag": '"stub"'})
                return "handled"

        def listing(xml):
            def answer(handler):
                send(handler, 200, f"<ListBucketResult>{xml}</ListBucketResult>".encode())
                return "handled"
            return answer

        def acknowledge(status, body=b""):
            def answer(handler):
                send(handler, status, body)
                return "handled"
            return answer

        def wrong_copy(handler):
            name = tuple(handler.path.partition("?")[0].strip("/").split("/", 1))
            source = next(k for k in stub.objects if k[1].endswith("source.txt"))
            marker = stub.objects[source][1]["x-amz-meta-avf-ownership-marker"]
            stub.objects[name] = (b"other", {"x-amz-meta-avf-ownership-marker": marker, "x-amz-meta-color": "red"})
            stub.objects[source] = (b"changed", {"x-amz-meta-avf-ownership-marker": marker})
            send(handler, 200, b"<CopyObjectResult><ETag>x</ETag></CopyObjectResult>")
            return "handled"

        def ignore_conditions(handler):
            for header in ("Range", "If-Match", "If-None-Match"):
                del handler.headers[header]

        def refuse_conditions(handler):
            if any(handler.headers.get(header) for header in ("If-Match", "If-None-Match")):
                send(handler, 412, error("PreconditionFailed"))
                return "handled"

        def names(scenario):
            return {check.name for check in SCENARIOS[scenario].checks}

        one_page = "<IsTruncated>true</IsTruncated><NextContinuationToken>same</NextContinuationToken>" + "".join(
            f"<Contents><Key>x{number}</Key></Contents>" for number in range(3))
        cases = (
            ("S3-OBJ-002", {"PutObject": keep_first}, names("S3-OBJ-002") - {"overwrite_lists_object_once"}),
            ("S3-OBJ-002", {"ListObjectsV2": listing("")}, {"overwrite_lists_object_once"}),
            ("S3-OBJ-006", {"ListObjectsV2": listing(one_page), "ListObjects": listing(one_page)}, names("S3-OBJ-006")),
            ("S3-OBJ-004", {"CopyObject": wrong_copy}, names("S3-OBJ-004")),
            ("S3-OBJ-008", {"GetObject": ignore_conditions},
             {"range_returns_only_those_bytes", "range_is_reported", "if_match_other_is_refused", "if_none_match_same_is_not_modified"}),
            ("S3-OBJ-008", {"GetObject": refuse_conditions},
             {"if_match_same_returns_object", "if_none_match_same_is_not_modified", "if_none_match_other_returns_object"}),
            ("S3-OBJ-010", {"PutObjectTagging": acknowledge(200)}, {"object_tags_are_stored", "object_tags_are_replaced_as_a_set"}),
            ("S3-OBJ-010", {"DeleteObjectTagging": acknowledge(204)}, {"object_tags_are_removed"}),
        )
        seen = set()
        for number, (scenario, answers, expected) in enumerate(cases):
            with self.subTest(number, scenario=scenario):
                self.in_new_directory()
                self.stub.requests.clear()
                self.stub.answers = answers
                _, result = self.core(scenario)
                self.assertEqual((result["observed_test_outcome"], result["reason"]), ("FAIL", "assertion_failed"))
                self.assertFalse(self.check_files()["clean_pass"])
                failed = {a["name"] for a in result["assertions"] if not a["passed"]}
                self.assertEqual(failed, expected)
                seen |= failed
        self.assertEqual(seen, set().union(*(names(scenario) for scenario in CORE)))

    def test_only_reviewed_scenarios_may_use_a_real_cluster(self):
        self.assertEqual({n for n, s in SCENARIOS.items() if s.on_real_cluster}, {"S3-BKT-PROBE-002", OBJECT_ID})
        with self.assertRaises(RunConflict):
            new_engine(self.dir, scenario_id="S3-OBJ-002").run()  # nor in the in-process fake
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_parity_needs_a_real_cluster_and_a_source(self):
        def parity(**changes):
            state = {"scenario_id": "S3-OBJ-002", "execution_target": "AISTOR", "observed_test_outcome": "PASS",
                     "reason": "scenario_assertions_passed", **changes}
            return _parity(state)["aws_parity"]

        self.assertEqual(parity(), "SAME")
        self.assertEqual(parity(observed_test_outcome="FAIL", reason="assertion_failed"), "DIFFERENT")
        self.assertEqual(parity(observed_test_outcome="FAIL", reason="product_error"), "UNKNOWN")
        self.assertEqual(parity(observed_test_outcome="INCONCLUSIVE", reason="storage_full"), "UNKNOWN")
        self.assertEqual(parity(execution_target="LOCAL_STAND_IN"), "UNKNOWN")
        self.assertEqual(parity(scenario_id=OBJECT_ID), "UNKNOWN")


class ChangeTests(CoreTestCase):
    def test_only_a_confirmed_resource_of_this_run_may_be_changed(self):
        engine, _ = self.core("S3-OBJ-002")  # finished, so its object is already deleted
        name = next(r["name"] for r in engine.registry.ordered_records() if r["resource_type"] == "object")
        for target in (name, "avf-other-bucket/avf-object"):
            with self.subTest(target), self.assertRaises(OwnershipViolation):
                engine._change("object", target, "PutObject", lambda: self.fail("the request was sent"))


class FaultTests(CoreTestCase):
    """One fault at every changing request, then recovery."""

    def sweep(self, scenario):
        foreign = {("someone-elses-bucket", "file"): (b"keep", {})}

        def attempt(fault, at):
            self.in_new_directory()
            self.stub.buckets, self.stub.objects = {"someone-elses-bucket": {}}, dict(foreign)
            adapter, calls = self.adapter(), []
            original = adapter._send

            def send_with_fault(operation, *arguments, **parameters):
                if operation in CHANGES:
                    calls.append(operation)
                    if len(calls) == at:
                        if fault in (PermissionDenied, StorageFull):
                            raise fault("injected")
                        original(operation, *arguments, **parameters)
                        raise fault("injected")
                return original(operation, *arguments, **parameters)

            adapter._send = send_with_fault
            engine = self.engine(adapter, scenario_id=scenario)
            try:
                result = engine.run()
            except SimulatedInterruption:
                result = None
            return engine, result, calls

        _, result, calls = attempt(None, 0)
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
        for at, operation in enumerate(calls, start=1):
            for fault in (ResponseLost, PermissionDenied, StorageFull, SimulatedInterruption):
                with self.subTest(at=at, operation=operation, fault=fault.__name__):
                    _, result, _ = attempt(fault, at)
                    left = set(self.stub.buckets) - {"someone-elses-bucket"}
                    if result is None:
                        self.assertIs(fault, SimulatedInterruption)
                    elif self.check_files()["clean_pass"]:
                        self.assertEqual(left, set())
                    engine = self.engine()
                    engine.reconcile_and_cleanup(0)
                    self.check_files()
                    open_records = {r["name"] for r in engine.registry.ordered_records()
                                    if r["state"] not in ("DELETE_CONFIRMED", "NOT_CREATED")}
                    left = set(self.stub.buckets) - {"someone-elses-bucket"}
                    left |= {"/".join(name) for name in self.stub.objects if name not in foreign}
                    self.assertLessEqual(left, open_records)
                    if operation not in ("create_bucket", "put_bucket_tagging"):  # those leave an unmarked bucket
                        self.assertEqual(left, set())
                    self.assertEqual({n: o for n, o in self.stub.objects.items() if n in foreign}, foreign)

    def test_overwrite(self):
        self.sweep("S3-OBJ-002")

    def test_copy(self):
        self.sweep("S3-OBJ-004")

    def test_list(self):
        self.sweep("S3-OBJ-006")

    def test_read(self):
        self.sweep("S3-OBJ-008")

    def test_tags(self):
        self.sweep("S3-OBJ-010")


class PolicyTests(CoreTestCase):
    POLICY = {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": ["arn:aws:s3:::avf-<b>*"]}]}

    def policies(self):
        _, result = self.core("S3-OBJ-010")
        report = self.check_files()
        self.assertTrue(report["clean_pass"], result["reason"])  # reading a policy never changes the outcome
        page = (self.dir / RUN_ID / "report.html").read_text()
        self.assertEqual(page, render_html(report))
        user, bucket = report["run"]["policies"]
        self.assertEqual((user["attached_to"], bucket["attached_to"]), ("user", "bucket"))
        self.assertNotIn("someone-elses-bucket", (self.dir / RUN_ID / "run.json").read_text())
        return user, bucket, page

    def test_policies_are_recorded_and_shown(self):
        self.stub.user_policy = self.stub.bucket_policy = self.POLICY
        user, bucket, page = self.policies()
        for policy in (user, bucket):
            self.assertEqual((policy["status"], policy["document"]), ("ATTACHED", self.POLICY))
        self.assertIn("Test user: policy in force", page)
        self.assertIn("avf-&lt;b&gt;*", page)
        self.assertNotIn("<b>", page)

    def test_no_bucket_policy(self):
        _, bucket, page = self.policies()
        self.assertEqual((bucket["status"], bucket["document"]), ("NONE", None))
        self.assertIn("no policy is attached", page)

    def test_unreadable_policies_do_not_change_the_outcome(self):
        for name, account, answer, codes in (
            ("denied", (403, "AccessDenied", None), (403, "AccessDenied", None), ("AccessDenied", "AccessDenied")),
            ("unknown request", (404, "XMinioAdmin", None), (400, "Other", None), ("UnexpectedAnswer", "Other")),
        ):
            with self.subTest(name):
                self.in_new_directory()
                self.stub.answers = {"AccountInfo": account, "GetBucketPolicy": answer}
                user, bucket, page = self.policies()
                self.assertEqual((user["status"], bucket["status"]), ("NOT_READABLE", "NOT_READABLE"))
                self.assertEqual((user["detail"], bucket["detail"]), codes)
                self.assertIn("could not be read", page)

    def test_nonsense_policies_are_not_recorded(self):
        for policy in ("text", [1], "[" * 100_000, {"Sid": "x" * 30_000}, None):
            with self.subTest(str(policy)[:10]):
                self.in_new_directory()
                self.stub.user_policy = policy
                user, _, _ = self.policies()
                self.assertEqual((user["status"], user["document"]), ("NOT_READABLE", None))


del EngineTests, CoreTestCase


if __name__ == "__main__":
    unittest.main()
