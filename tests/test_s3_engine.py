"""The engine with the boto3 adapter, against the local stand-in. Nothing here is evidence about AIStor."""

import copy
import tempfile
import unittest
from pathlib import Path

from aistor_validation import cli
from aistor_validation.package import file_sha256, verify_package
from aistor_validation.s3_adapter import Credentials, S3Adapter
from tests.s3_stub import Stub, send
from tests.schema_check import errors
from tests.test_fake_execution import PROFILE, RUN_ID, RUN_V2, new_engine, read_json, states
from tests.test_s3_adapter import CREDENTIALS, drop


PROFILE = copy.deepcopy(PROFILE)
PROFILE["environment"]["limits"]["request_timeout_seconds"] = 1
LIMITS = PROFILE["environment"]["limits"]


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def adapter(self, **changes):
        return S3Adapter(**{
            "endpoint": self.stub.url, "credentials": CREDENTIALS, "cluster_identity": "fake-deployment-a",
            "request_timeout_seconds": LIMITS["request_timeout_seconds"],
            "max_object_size_bytes": LIMITS["max_object_size_bytes"], **changes,
        })

    def engine(self, adapter=None, **options):
        options.setdefault("known_secrets", CREDENTIALS.secret_values())
        return new_engine(self.dir, adapter or self.adapter(), profile=copy.deepcopy(PROFILE), **options)

    def run_and_check(self):
        """Run, then check what every outcome must satisfy."""
        engine = self.engine()
        result = engine.run()
        self.check_files()
        return engine, result

    def check_files(self):
        report = read_json(self.dir / RUN_ID / "run.json")
        self.assertEqual(errors(report, RUN_V2), [])
        self.assertEqual(report["run"]["execution_target"], "LOCAL_STAND_IN")
        self.assertIn("SIMULATION ONLY", report["notice"])
        verify_package(self.dir / RUN_ID, file_sha256(self.dir / RUN_ID / "manifest.json"))
        for path in (self.dir / RUN_ID).iterdir():
            self.assertNotIn("synthetic-", path.read_text(encoding="utf-8"), path.name)
        return report

    def test_clean_run(self):
        engine, result = self.run_and_check()
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"))
        self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))
        report = self.check_files()
        self.assertTrue(report["clean_pass"])
        self.assertEqual(report["scenarios"][0]["permission_preflight"], "NOT_RUN")
        answered = [e for e in report["evidence"] if e["status"] == "SUCCESS"]
        self.assertTrue(answered)
        for record in answered:
            self.assertEqual(record["request_id"], "stub-request")
            self.assertIn(record["http_status"], (200, 204, 404))

    def test_lost_create_reply_is_cleaned_by_marker(self):
        def create_then_drop(handler):
            bucket = handler.path.strip("/").partition("?")[0]
            self.stub.buckets[bucket] = {"avf-ownership-marker": engine.registry.marker}
            return drop(handler)

        self.stub.answers["CreateBucket"] = create_then_drop
        engine = self.engine()
        result = engine.run()
        self.check_files()
        self.assertEqual((result["reason"], result["cleanup_outcome"]), ("connectivity_failure", "SUCCEEDED"))
        self.assertEqual(self.stub.buckets, {})
        self.assertEqual(self.stub.operations().count("CreateBucket"), 1)

    def test_lost_create_reply_without_a_marker_stays_unknown(self):
        def create_then_drop(handler):
            self.stub.buckets[handler.path.strip("/").partition("?")[0]] = {}  # the tag was ignored
            return drop(handler)

        self.stub.answers["CreateBucket"] = create_then_drop
        engine, result = self.run_and_check()
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("UNKNOWN", "STATE_UNKNOWN"))
        self.assertEqual(len(self.stub.buckets), 1)
        self.assertNotIn("DeleteBucket", self.stub.operations())

    def test_ignored_create_tag_never_leads_to_a_delete(self):
        self.stub.store_create_tags = False
        _, result = self.run_and_check()
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertEqual(len(self.stub.buckets), 1)
        self.assertNotIn("DeleteBucket", self.stub.operations())

    def test_foreign_not_found_never_proves_deletion(self):
        def after_delete(handler):
            if "DeleteBucket" not in self.stub.operations():
                return None
            send(handler, 404, headers={"x-amz-request-id": None})  # a load balancer's own answer
            return "handled"

        self.stub.answers["HeadBucket"] = after_delete
        engine, result = self.run_and_check()
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("FAILED", "CLEANUP_FAILED"))
        self.stub.answers.clear()
        self.assertEqual(self.engine().reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.check_files()

    def test_service_answers_are_classified(self):
        for status, code, outcome, reason in (
            (403, "AccessDenied", "INCONCLUSIVE", "authorization_failure"),
            (503, "SlowDown", "INCONCLUSIVE", "connectivity_failure"),
            (500, "InternalError", "FAIL", "product_error"),
        ):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                self.dir = Path(directory)
                self.stub.answers["PutObject"] = (status, code, None)
                _, result = self.run_and_check()
                self.assertEqual((result["observed_test_outcome"], result["reason"]), (outcome, reason))
                failed = [e for e in self.check_files()["evidence"] if e.get("error_code") == code]
                self.assertEqual([e["http_status"] for e in failed], [status])

    def test_a_server_that_is_not_the_stand_in_gets_no_write(self):
        for header in (None, "no"):
            with self.subTest(header=header), tempfile.TemporaryDirectory() as directory:
                self.dir = Path(directory)
                self.stub.requests.clear()
                self.stub.answers["HeadBucket"] = (404, "", {"x-avf-test-stand-in": header})
                _, result = self.run_and_check()
                self.assertEqual((result["run_status"], result["reason"]), ("ABORTED", "target_check_failed"))
                self.assertEqual(self.stub.operations(), ["HeadBucket"])

    def test_real_targets_are_refused(self):
        for endpoint in ("https://storage.example:9000", "https://127.0.0.1:9000"):
            adapter = self.adapter(endpoint=endpoint)
            self.assertEqual(adapter.execution_target, "AISTOR")
            with self.subTest(endpoint=endpoint), self.assertRaisesRegex(ValueError, "real targets are refused"):
                self.engine(adapter)
        self.assertNotIn("S3Adapter", vars(cli))  # and no command can create one

    def test_unregistered_credentials_or_other_limits_are_refused(self):
        with self.assertRaisesRegex(ValueError, "redaction"):
            self.engine(known_secrets=())
        with self.assertRaisesRegex(ValueError, "redaction"):
            self.engine(self.adapter(credentials=Credentials("synthetic-key", "another-synthetic-secret")))
        for change in ({"request_timeout_seconds": 99}, {"max_object_size_bytes": 1}):
            with self.assertRaisesRegex(ValueError, "limits"):
                self.engine(self.adapter(**change))


if __name__ == "__main__":
    unittest.main()
