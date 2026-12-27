"""Buckets that keep versions, against the local stand-in. Nothing here is evidence about AIStor."""

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from aistor_validation.errors import AdapterError, BucketVersioned, RequestNotSent
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.registry import OwnershipViolation
from aistor_validation.reporting import _command
from aistor_validation.s3_adapter import UnexpectedAnswer
from aistor_validation.scenarios import DATA_CHECKS, SCENARIOS, _Versions
from tests.s3_stub import error, send
from tests.test_fake_execution import states
from tests.test_s3_adapter import drop
from tests.test_s3_engine import EngineTests


VERSIONS = ("S3-VSN-001", "S3-VSN-002", "S3-VSN-003")


def names(scenario):
    return {check.name for check in SCENARIOS[scenario].checks}


class VersionTestCase(EngineTests):
    """Reuses the helpers of EngineTests, not its tests."""

    def core(self, scenario, adapter=None):
        engine = self.engine(adapter, scenario_id=scenario)
        return engine, engine.run()

    def fresh(self, **answers):
        """Forget the last run. ``answers`` are for the stand-in."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.stub.requests.clear()
        for store in (self.stub.buckets, self.stub.objects, self.stub.history, self.stub.delete_markers):
            store.clear()
        self.stub.answers = answers

    def assert_nothing_left(self):
        self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.history), ({}, {}, {}))

    def file(self):
        """The versions of the only file on the stand-in."""
        return next(iter(next(iter(self.stub.history.values())).values()))


for _name in [name for name in dir(EngineTests) if name.startswith("test_")]:
    setattr(VersionTestCase, _name, None)


class ScenarioTests(VersionTestCase):
    def test_each_passes_and_leaves_nothing(self):
        for scenario in VERSIONS:
            with self.subTest(scenario):
                self.fresh()
                _, result = self.core(scenario)
                report = self.check_files()
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"),
                                 [a for a in result["assertions"] if not a["passed"]] or result["reason"])
                self.assertTrue(report["clean_pass"])
                self.assert_nothing_left()
                used = {e["operation"] for e in report["evidence"]}
                self.assertEqual(used - {"Assertion", "InspectBucket", "InspectVersions", "ReadUserPolicy", "GetBucketPolicy"},
                                 set(SCENARIOS[scenario].operations))
                self.assertTrue(SCENARIOS[scenario].aws_reference)
                self.assertFalse(SCENARIOS[scenario].on_real_cluster)  # needs a review and the owner's approval
                self.assertEqual({r["resource_type"] for r in report["resource_registry"]}, {"bucket", "versions"})
                for record in report["evidence"]:
                    if record["operation"] != "Assertion":
                        self.assertTrue(record["operation"] == "ReadUserPolicy" or _command(record), record["operation"])

    def test_every_check_can_fail(self):
        stub = self.stub

        def always(body, status=200, headers=None):
            return lambda handler: send(handler, status, body, headers) or "handled"

        def overwrite(handler):
            """Versioning is reported, but only the last content is kept, always under the same ID."""
            bucket, key = handler.path.partition("?")[0].strip("/").split("/", 1)
            stub.history[bucket].pop(key, None)
            stub.add_version(bucket, key, handler.body, {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta")})
            stub.history[bucket][key][0]["id"] = "same"
            return send(handler, 200, headers={"ETag": '"x"', "x-amz-version-id": "same"}) or "handled"

        def oldest_first(handler):
            xml = "".join(f"<Version><Key>{k}</Key><VersionId>{v['id']}</VersionId><IsLatest>{str(i == 0).lower()}</IsLatest></Version>"
                          for versions in stub.history.values() for k, many in versions.items() for i, v in enumerate(many))
            return send(handler, 200, f"<R><IsTruncated>false</IsTruncated>{xml}</R>".encode()) or "handled"

        def twice(handler):
            key = next(iter(stub.objects))[1]
            return send(handler, 200, f"<R><Contents><Key>{key}</Key></Contents><Contents><Key>{key}</Key></Contents></R>".encode()) or "handled"

        def lose_the_older(handler):
            """The delete also changes a version, and answers without a word about a marker."""
            if "versionId" not in handler.query:
                bucket, key = handler.path.strip("/").split("/", 1)
                self.file()[0]["body"] = b"changed"
                stub.add_version(bucket, key)
                return send(handler, 204) or "handled"

        def no_marker_header(handler):
            if "versionId" not in handler.query:
                return send(handler, 404, error("NoSuchKey")) or "handled"

        def reads_the_hidden(handler):
            if "versionId" not in handler.query:
                return send(handler, 200, b"hidden", {"ETag": '"x"'}) or "handled"

        def shows_the_hidden(handler):
            return send(handler, 200, b"<R><Contents><Key>avf-x</Key></Contents></R>") or "handled"

        def readable_marker(handler):
            versions = self.file()
            if handler.query.get("versionId") == versions[-1]["id"] and versions[-1]["body"] is None:
                return send(handler, 200, b"", {"ETag": '"x"'}) or "handled"

        def marker_is_not_the_newest(handler):
            if not any(stub.history.values()):
                return None  # after the cleanup
            versions = self.file()
            xml = "".join(f"<{kind}><Key>{key}</Key><VersionId>{v['id']}</VersionId><IsLatest>{str(v is versions[0]).lower()}</IsLatest></{kind}>"
                          for v in versions for kind in ["Version" if v["body"] is not None else "DeleteMarker"]
                          for key in next(iter(stub.history.values())))
            return send(handler, 200, f"<R><IsTruncated>false</IsTruncated>{xml}</R>".encode()) or "handled"

        def marker_stays(handler):
            if "versionId" in handler.query and stub.operations().count("DeleteObject") == 2:
                return send(handler, 204) or "handled"

        def same_metadata(handler):
            if "versionId" in handler.query:
                versions = self.file()
                return send(handler, 200, b"", versions[0]["metadata"]) or "handled"

        def hides_instead(handler):
            """A permanent delete that only adds a marker, and damages the others."""
            if stub.operations().count("DeleteObject") == 1:
                bucket, key = handler.path.partition("?")[0].strip("/").split("/", 1)
                for version in self.file():
                    version["body"] = b"changed" if version["id"] != handler.query["versionId"] else version["body"]
                stub.add_version(bucket, key)
                return send(handler, 204) or "handled"

        def keeps_the_newest(handler):
            if stub.operations().count("DeleteObject") == 2:
                return send(handler, 204) or "handled"

        def wrong(handler):
            return send(handler, 200, b"WRONG", {"ETag": '"x"'}) or "handled"

        enabled = always(b"<R><Status>Enabled</Status></R>")
        one, two, three = VERSIONS
        seen = set()
        for number, (scenario, answers, expected) in enumerate((
            (one, {"GetBucketVersioning": enabled}, {"new_bucket_keeps_no_versions"}),
            (one, {"PutBucketVersioning": always(b"")}, {"versioning_can_be_enabled"}),
            (one, {"PutObject": overwrite}, {"each_write_gets_its_own_version", "every_version_is_listed", "versions_are_listed_newest_first"}),
            (one, {"GetObject": wrong}, {"current_version_is_the_newest"}),
            (one, {"ListObjectVersions": oldest_first}, {"versions_are_listed_newest_first", "newest_version_is_marked"}),
            (one, {"ListObjectsV2": twice}, {"normal_listing_shows_the_file_once"}),
            (two, {"DeleteObject": lose_the_older}, {"delete_answers_with_a_marker", "hidden_versions_keep_their_content"}),
            (two, {"GetObject": no_marker_header}, {"answer_mentions_the_marker", "removing_the_marker_brings_the_file_back"}),
            (two, {"GetObject": reads_the_hidden},
             {"hidden_file_is_not_found", "answer_mentions_the_marker", "removing_the_marker_brings_the_file_back"}),
            (two, {"ListObjectsV2": shows_the_hidden}, {"normal_listing_hides_the_file"}),
            (two, {"ListObjectVersions": marker_is_not_the_newest}, {"marker_is_listed_as_the_newest"}),
            (two, {"GetObject": readable_marker}, {"marker_cannot_be_read"}),
            (two, {"DeleteObject": marker_stays}, {"removing_the_marker_brings_the_file_back"}),
            (three, {"GetObject": wrong}, {"each_version_keeps_its_content", "deleted_version_is_gone", "permanent_delete_keeps_the_others",
                                           "previous_version_becomes_current"}),
            (three, {"HeadObject": same_metadata}, {"each_version_keeps_its_metadata"}),
            (three, {"DeleteObject": hides_instead},
             names(three) - {"each_version_keeps_its_content", "each_version_keeps_its_metadata"}),
            (three, {"DeleteObject": keeps_the_newest}, {"previous_version_becomes_current"}),
        )):
            with self.subTest(number, scenario=scenario):
                self.fresh(**answers)
                _, result = self.core(scenario)
                failed = {a["name"] for a in result["assertions"] if not a["passed"]}
                self.assertEqual((result["observed_test_outcome"], result["reason"], failed), ("FAIL", "assertion_failed", expected))
                self.assertFalse(self.check_files()["clean_pass"])
                self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
                self.assert_nothing_left()
                seen |= failed
        self.assertEqual(seen, set().union(*map(names, VERSIONS)))

    def test_lost_versions_are_a_data_failure(self):
        def lose(handler):
            if "versionId" in handler.query:
                return send(handler, 404, error("NoSuchVersion")) or "handled"

        for scenario, check in (("S3-VSN-002", "hidden_versions_keep_their_content"), ("S3-VSN-003", "each_version_keeps_its_content")):
            with self.subTest(scenario):
                self.fresh(GetObject=lose)
                _, result = self.core(scenario)
                failed = [a for a in result["assertions"] if a["name"] == check][0]
                self.assertIn("one: nothing (HTTP 404)", failed["observed"])
                self.assertIn(check, DATA_CHECKS)

    def test_writes_without_an_id_of_their_own_stop_the_test(self):
        for headers in ({}, {"x-amz-version-id": "same"}):
            for scenario in VERSIONS[1:]:
                with self.subTest(scenario, headers=headers):
                    def answer(handler):
                        bucket, key = handler.path.strip("/").split("/", 1)
                        meta = {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta")}
                        self.stub.add_version(bucket, key, handler.body, meta)
                        return send(handler, 200, headers={"ETag": '"x"', **headers}) or "handled"

                    self.fresh(PutObject=answer)
                    _, result = self.core(scenario)
                    self.assertEqual((result["reason"], result["cleanup_outcome"]), ("product_error", "SUCCEEDED"))
                    self.assertNotIn("DeleteObject", self.stub.operations()[:self.stub.operations().index("ListObjectVersions")])
                    self.assert_nothing_left()

    def write_with_id(self, handler, shown, stored=None):
        """Store a version, but answer with another ID or none."""
        bucket, key = handler.path.strip("/").split("/", 1)
        meta = {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta")}
        self.stub.add_version(bucket, key, handler.body, meta)
        if stored:
            self.file()[-1]["id"] = stored
        return send(handler, 200, headers={"ETag": '"x"', "x-amz-version-id": shown}) or "handled"

    def test_one_write_without_a_real_id_is_enough_to_fail(self):
        def first(shown, stored=None):
            return lambda handler: self.write_with_id(handler, shown, stored) if self.stub.operations().count("PutObject") == 1 else None

        self.fresh(PutObject=first(None))
        _, result = self.core("S3-VSN-003")
        self.assertEqual((result["reason"], result["assertions"], result["cleanup_outcome"]), ("product_error", [], "SUCCEEDED"))
        self.fresh(PutObject=first("null", "null"))  # what a bucket without versions would use
        _, result = self.core("S3-VSN-001")
        self.assertEqual({a["name"] for a in result["assertions"] if not a["passed"]}, {"each_write_gets_its_own_version"})
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
        self.assert_nothing_left()

    def test_two_delete_markers_stop_the_test(self):
        def add_two(handler):
            if "versionId" not in handler.query:
                self.stub.add_version(*handler.path.strip("/").split("/", 1))
                self.file()[-1]["id"] = "extra"

        self.fresh(DeleteObject=add_two)
        _, result = self.core("S3-VSN-002")
        self.assertEqual([a["name"] for a in result["assertions"] if not a["passed"]], ["marker_is_listed_as_the_newest"])
        self.assertNotIn("marker_cannot_be_read", [a["name"] for a in result["assertions"]])
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
        self.assert_nothing_left()

    def test_versioning_that_does_not_switch_on_stops_the_test(self):
        for scenario in VERSIONS:
            self.fresh(PutBucketVersioning=lambda handler: send(handler, 200) or "handled")
            _, result = self.core(scenario)
            self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("FAIL", "SUCCEEDED"))
            self.assertNotIn("PutObject", self.stub.operations())

    def test_missing_permission_is_not_a_fault_of_the_product(self):
        self.fresh(PutBucketVersioning=(403, "AccessDenied", None))
        _, result = self.core("S3-VSN-001")
        self.assertEqual((result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                         ("INCONCLUSIVE", "authorization_failure", "SUCCEEDED"))


class CleanupTests(VersionTestCase):
    def version_states(self, engine):
        return states(engine)["versions"]

    def test_lost_answers_are_cleaned_up(self):
        """Every change once without an answer, once after it took effect and once before."""
        def lost(operation, number, applied):
            def answer(handler):
                if self.stub.operations().count(operation) == number:
                    if applied:
                        bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
                        with patch("tests.s3_stub.send"):
                            getattr(self.stub, operation)(handler, bucket, key, handler.body)
                    return drop(handler)
            return answer

        for operation, number in (("PutBucketVersioning", 1), ("PutObject", 1), ("PutObject", 2), ("DeleteObject", 1), ("DeleteObject", 2)):
            for applied in (True, False):
                with self.subTest(operation, number=number, applied=applied):
                    self.fresh(**{operation: lost(operation, number, applied)})
                    _, result = self.core("S3-VSN-002")
                    self.check_files()
                    # A bucket whose own change got no answer counts as deleted only after the settle period.
                    late = operation == "PutBucketVersioning"
                    self.assertEqual((result["reason"], result["cleanup_outcome"]),
                                     ("connectivity_failure", "UNKNOWN" if late else "SUCCEEDED"))
                    self.assert_nothing_left()
                    if late:
                        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))

    def test_stopped_after_each_change_001(self):
        self.stop_after_each_change("S3-VSN-001")

    def test_stopped_after_each_change_002(self):
        self.stop_after_each_change("S3-VSN-002")

    def test_stopped_after_each_change_003(self):
        self.stop_after_each_change("S3-VSN-003")

    def stop_after_each_change(self, scenario):
        """The process dies right after a request took effect; reconcile must finish the job."""
        self.fresh()
        self.core(scenario)
        total = sum(self.stub.operations().count(operation) for operation in (
            "CreateBucket", "PutBucketTagging", "PutBucketVersioning", "PutObject", "DeleteObject", "DeleteBucket"))
        self.assertGreater(total, 8)
        for number in range(1, total + 1):
            with self.subTest(number):
                self.fresh()
                adapter, count = self.adapter(), [0]
                original = adapter._send

                def send_then_die(operation, *arguments, **options):
                    answer = original(operation, *arguments, **options)
                    if operation.startswith(("create_", "put_", "delete_")):
                        count[0] += 1
                        if count[0] == number:
                            raise SimulatedInterruption
                    return answer

                adapter._send = send_then_die
                with self.assertRaises(SimulatedInterruption):
                    self.core(scenario, adapter)
                outcome = self.engine().reconcile_and_cleanup()
                if number == 1:  # created but not yet marked: left for the operator, as ADR-0007 says
                    self.assertEqual(outcome, ("UNKNOWN", []))
                    continue
                if number == 3:  # versioning: the bucket's own change got no answer
                    self.assertEqual(outcome, ("UNKNOWN", []))
                    outcome = self.engine().reconcile_and_cleanup(0)
                self.assertEqual(outcome, ("SUCCEEDED", []))
                self.assert_nothing_left()

    def test_unanswered_write_keeps_the_delete_open_until_the_bucket_is_gone(self):
        """The write could still arrive after the versions were deleted."""
        self.fresh(PutObject=lambda handler: drop(handler) if self.stub.operations().count("PutObject") == 2 else None,
                   DeleteBucket=(403, "AccessDenied", None))
        engine, result = self.core("S3-VSN-003")
        self.assertEqual((result["cleanup_outcome"], self.version_states(engine)), ("FAILED", "DELETE_INTENT"))
        again = self.engine()
        again.reconcile_and_cleanup(0)  # waiting is not enough while the bucket is there
        self.assertEqual(self.version_states(again), "DELETE_INTENT")
        self.stub.answers.clear()
        self.assertEqual(self.engine().reconcile_and_cleanup(), ("SUCCEEDED", []))

    def test_foreign_version_is_never_deleted(self):
        """Someone else wrote a version of the same name: nothing of it may be touched, not even our own versions."""
        def add_foreign(handler):
            if self.stub.operations().count("PutObject") == 2:
                bucket, key = handler.path.strip("/").split("/", 1)
                self.stub.add_version(bucket, key, b"foreign", {"x-amz-meta-avf-ownership-marker": "other"})

        self.fresh(PutObject=add_foreign)
        engine, result = self.core("S3-VSN-003")
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertIn("OwnershipViolation", result["cleanup_errors"])
        self.assertNotIn("DeleteObject", self.stub.operations())
        self.assertNotIn("DeleteBucket", self.stub.operations())
        self.assertEqual(len(self.file()), 4)

    def test_bucket_with_a_version_left_is_not_deleted(self):
        """Even if the service would delete it with everything in it."""
        def add_other(handler):
            if self.stub.operations().count("PutObject") == 1:
                self.stub.add_version(handler.path.strip("/").split("/", 1)[0], "someone-elses.txt", b"kept", {})

        self.fresh(PutObject=add_other)
        engine, result = self.core("S3-VSN-001")
        self.assertEqual((result["cleanup_outcome"], result["cleanup_errors"]), ("FAILED", ["BucketNotEmpty"]))
        self.assertNotIn("DeleteBucket", self.stub.operations())
        self.assertEqual(self.version_states(engine), "DELETE_CONFIRMED")

    def test_marker_only_left_is_not_an_empty_bucket(self):
        def add_marker(handler):
            if self.stub.operations().count("PutObject") == 1:
                self.stub.add_version(handler.path.strip("/").split("/", 1)[0], "someone-elses.txt")

        self.fresh(PutObject=add_marker)
        _, result = self.core("S3-VSN-001")
        self.assertEqual(result["cleanup_errors"], ["BucketNotEmpty"])
        self.assertNotIn("DeleteBucket", self.stub.operations())

    def test_delete_that_does_nothing_is_noticed(self):
        self.fresh(DeleteObject=lambda handler: send(handler, 204) or "handled")
        engine, result = self.core("S3-VSN-001")
        self.assertEqual((result["cleanup_outcome"], self.version_states(engine)), ("FAILED", "CLEANUP_FAILED"))
        self.stub.answers.clear()
        self.assertEqual(self.engine().reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.assert_nothing_left()

    def test_incomplete_list_never_means_nothing_left(self):
        self.fresh(ListObjectVersions=lambda handler: send(handler, 200, b"<R><IsTruncated>true</IsTruncated></R>") or "handled")
        _, result = self.core("S3-VSN-001")
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertFalse({"DeleteObject", "DeleteBucket"} & set(self.stub.operations()))

    def test_cancelled_between_two_requests(self):
        self.fresh()
        engine = self.engine(scenario_id="S3-VSN-003")
        self.stub.answers["ListObjectVersions"] = lambda handler: engine.request_cancel()
        result = engine.run()
        self.assertEqual((result["run_status"], result["cleanup_outcome"]), ("CANCELLED", "SUCCEEDED"))
        self.assert_nothing_left()


class HelperTests(VersionTestCase):
    def started(self, **options):
        """Runs a test's own steps in place of the scenario's, and returns what they raised."""
        raised = []

        def steps(run):
            file = _Versions(run, "own")
            file.start("one", "two")
            try:
                options["act"](run, file)
            except Exception as exc:
                raised.append(exc)


        with patch.dict(SCENARIOS, {"S3-VSN-003": replace(SCENARIOS["S3-VSN-003"], steps=steps)}):
            _, result = self.core("S3-VSN-003")
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
        self.assert_nothing_left()
        return raised[0] if raised else None

    def test_only_a_listed_version_may_be_deleted_and_never_the_last(self):
        self.fresh()
        self.assertIsInstance(self.started(act=lambda run, file: run._delete_version(file.name, "other")), OwnershipViolation)
        self.fresh()

        def both(run, file):
            run._delete_version(file.name, file.ids["one"])
            run._delete_version(file.name, file.ids["two"])
        self.assertIsInstance(self.started(act=both), OwnershipViolation)
        self.fresh()
        self.assertIsNone(self.started(act=lambda run, file: run._delete_version(file.name, file.ids["one"])))

    def test_a_version_without_our_marker_stops_a_delete(self):
        for version in (None, "one"):
            with self.subTest(version):
                self.fresh()

                def act(run, file):
                    versions = self.file()
                    marker = versions[0]["metadata"].pop("x-amz-meta-avf-ownership-marker")
                    before = self.stub.operations().count("DeleteObject")
                    try:
                        run._delete_version(file.name, file.ids.get(version))
                    finally:
                        versions[0]["metadata"]["x-amz-meta-avf-ownership-marker"] = marker
                        self.assertEqual(self.stub.operations().count("DeleteObject"), before)
                self.assertIsInstance(self.started(act=act), OwnershipViolation)

    def test_adapter_refuses_unclear_input_and_answers(self):
        adapter = self.adapter()
        with self.assertRaises(RequestNotSent):
            adapter.delete_versions("avf-b/avf-k", ["v1", ""])
        for call in (lambda: adapter.enable_versioning("other"), lambda: adapter.put_version("other", "avf-k", b"", {}),
                     lambda: adapter.hide_object("avf-b", "other"), lambda: adapter.delete_versions("other/avf-k", ["v1"])):
            with self.assertRaises(AdapterError):
                call()
        self.assertEqual(self.stub.requests, [])
        with self.assertRaises(RequestNotSent):
            adapter.put_version("avf-b", "avf-k", b"x" * (7 * 1024 * 1024), {})
        for operation, answer, call in (
            ("GetBucketVersioning", b"<R><Status>Odd</Status></R>", lambda: adapter.versioning("avf-b")),
            ("ListObjectVersions", b"<R></R>", lambda: adapter.list_versions("avf-b")),
            ("ListObjectVersions", b"<R><IsTruncated>false</IsTruncated><Version><Key>avf-k</Key></Version></R>",
             lambda: adapter.list_versions("avf-b")),
        ):
            with self.subTest(operation, answer=answer):
                self.stub.answers = {operation: lambda handler: send(handler, 200, answer) or "handled"}
                self.assertRaises(UnexpectedAnswer, call)
        for status, code in ((403, "AccessDenied"), (500, "InternalError")):  # neither says that the version is gone
            self.stub.answers = {"GetObject": (status, code, None)}
            with self.assertRaises(AdapterError):
                adapter.read_version("avf-b", "avf-k", "v1")
        self.stub.answers = {"PutObject": lambda handler: send(handler, 200, headers={"x-amz-version-id": "v1"}) or "handled"}
        with self.assertRaises(UnexpectedAnswer):
            adapter.put_version("avf-b", "avf-k", b"", {})

    def test_another_name_with_the_same_start_is_left_alone(self):
        self.stub.history["avf-b"] = {}
        self.stub.add_version("avf-b", "avf-k", b"1", {})
        self.stub.requests.append(("x", {}))  # the stand-in numbers its versions by request
        self.stub.add_version("avf-b", "avf-k2", b"2", {})
        self.assertEqual(len(self.adapter().list_versions("avf-b", "avf-k")["files"]), 1)
        self.assertEqual(len(self.adapter().list_versions("avf-b")["files"]), 2)

    def test_other_tests_still_refuse_such_a_bucket(self):
        self.stub.buckets["avf-b"], self.stub.history["avf-b"] = {}, {}
        for call in (lambda: self.adapter().put_object("avf-b", "avf-k", b"1", {}), lambda: self.adapter().delete_object("avf-b", "avf-k")):
            with self.assertRaises(BucketVersioned):
                call()


del EngineTests, VersionTestCase  # so that this file does not repeat other tests


if __name__ == "__main__":
    unittest.main()
