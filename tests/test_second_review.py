"""One test per defect found by the hostile review of d078ed0, plus checks that no test covered."""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aistor_validation import atomicio, engine as engine_module
from aistor_validation.engine import RunConflict
from aistor_validation.errors import AdapterError, ProductError, RequestTimeout, ResponseLost, RequestNotSent
from aistor_validation.evidence import sanitize
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.package import PackageError
from aistor_validation.s3_adapter import Credentials, ServiceBusy, UnexpectedAnswer
from tests.schema_check import errors
from tests.s3_stub import send
from tests.test_fake_execution import ROOT, RUN_ID, TemporaryDirectoryTestCase, fake, new_engine, read_json, states
from tests.test_s3_adapter import BUCKET, KEY, MARKER, AdapterTestCase, drop
from tests import test_s3_engine  # as a module, so that its tests are not collected twice


class AbsenceTests(AdapterTestCase):
    """H-1: only a 404 to HeadBucket may mean that a bucket is gone."""

    def test_tagging_answers_never_mean_absent(self):
        self.adapter.create_bucket(BUCKET)
        for status, code in ((404, ""), (404, "NoSuchKey"), (404, "NoSuchBucket"), (400, "NoSuchBucket"), (500, "NoSuchBucket")):
            with self.subTest(status=status, code=code):
                self.stub.answers["GetBucketTagging"] = (status, code, None)
                kind = UnexpectedAnswer if status == 404 and code != "NoSuchKey" else ProductError
                self.fails(kind, self.adapter.inspect_resource, "bucket", BUCKET)

    def test_not_found_needs_status_404_and_the_right_code(self):
        for status, code in ((400, "NoSuchKey"), (500, "NoSuchKey"), (410, "NotFound"), (500, "NoSuchBucket")):
            with self.subTest(status=status, code=code):
                self.stub.answers["GetObject"] = (status, code, None)
                self.fails(ProductError, self.adapter.get_object, BUCKET, KEY)
        self.stub.answers["DeleteBucket"] = (404, "NoSuchKey", None)
        self.fails(ProductError, self.adapter.delete_bucket, BUCKET)


class AbsenceInRunTests(test_s3_engine.EngineTests):
    def test_ignored_delete_with_odd_tagging_is_not_a_clean_pass(self):
        def ignore(handler):
            send(handler, 204)
            return "handled"

        def odd(handler):
            if "DeleteBucket" not in self.stub.operations():
                return None
            send(handler, 404)
            return "handled"

        self.stub.answers.update(DeleteBucket=ignore, GetBucketTagging=odd)
        engine, result = self.run_and_check()
        self.assertEqual(len(self.stub.buckets), 1)
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("FAILED", "CLEANUP_FAILED"))

    def test_refused_create_that_was_applied_is_cleaned(self):
        """Final review, 1: an error answer does not prove that nothing was created."""
        for status, code in ((403, "AccessDenied"), (500, "AccessDenied"), (404, "NoSuchBucket"), (500, "BucketNotEmpty")):
            with self.subTest(status=status, code=code), tempfile.TemporaryDirectory() as directory:
                self.dir = Path(directory)

                def create_then_refuse(handler):
                    self.stub.buckets[handler.path.strip("/").partition("?")[0]] = {"avf-ownership-marker": engine.registry.marker}
                    send(handler, status, f"<Error><Code>{code}</Code></Error>".encode())
                    return "handled"

                self.stub.answers["CreateBucket"] = create_then_refuse
                engine = self.engine()
                result = engine.run()
                self.assertEqual((self.stub.buckets, result["cleanup_outcome"]), ({}, "SUCCEEDED"))
                self.assertEqual(states(engine)["bucket"], "DELETE_CONFIRMED")

    def test_refused_create_that_was_applied_without_a_tag_is_listed(self):
        def create_then_refuse(handler):
            self.stub.buckets[handler.path.strip("/").partition("?")[0]] = {}
            send(handler, 403, b"<Error><Code>AccessDenied</Code></Error>")
            return "handled"

        self.stub.answers["CreateBucket"] = create_then_refuse
        engine, result = self.run_and_check()
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("UNKNOWN", "STATE_UNKNOWN"))
        self.assertEqual(len(self.stub.buckets), 1)

    def test_refused_create_is_settled_only_by_a_look(self):
        self.stub.answers["CreateBucket"] = (403, "AccessDenied", None)
        engine, result = self.run_and_check()
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("NOT_REQUIRED", "NOT_CREATED"))
        self.assertIn("HeadBucket", self.stub.operations()[self.stub.operations().index("CreateBucket"):])

    def test_refused_create_that_cannot_be_checked_stays_unknown(self):
        def refuse(handler):
            if "CreateBucket" not in self.stub.operations():
                return None
            send(handler, 403)
            return "handled"

        self.stub.answers.update(CreateBucket=(403, "AccessDenied", None), HeadBucket=refuse)
        engine, result = self.run_and_check()
        self.assertEqual((result["reason"], states(engine)["bucket"]), ("authorization_failure", "STATE_UNKNOWN"))
        self.assertNotEqual(result["cleanup_outcome"], "NOT_REQUIRED")

    def test_create_that_was_never_sent_needs_no_look(self):
        adapter = self.adapter()

        def not_sent(*args, **kwargs):
            self.stub.answers["HeadBucket"] = (403, "AccessDenied", None)
            raise RequestNotSent("no connection")

        with patch.object(adapter, "create_bucket", not_sent):
            engine = self.engine(adapter)
            result = engine.run()
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("NOT_REQUIRED", "NOT_CREATED"))

    def test_server_fault_is_never_a_refusal(self):
        for code in ("AccessDenied", "NoSuchBucket", "BucketAlreadyExists", "BucketNotEmpty"):
            with self.subTest(code=code):
                self.stub.answers["CreateBucket"] = (500, code, None)
                with self.assertRaises(ProductError) as caught:
                    self.adapter().create_bucket("avf-fault")
                self.assertTrue(caught.exception.may_have_applied)

    def test_access_key_name_is_not_a_secret(self):
        """Final review, 7: a user called avf-runner must not block a run called runner-1."""
        credentials = Credentials("avf-runner", "synthetic-secret-value")
        engine = self.engine(self.adapter(credentials=credentials), run_id="runner-1", known_secrets=credentials.secret_values())
        self.assertEqual(engine.run()["observed_test_outcome"], "PASS")

    def test_reconcile_checks_the_target_first(self):
        """M-1"""
        self.stub.answers["DeleteBucket"] = (503, "SlowDown", None)
        engine, _ = self.run_and_check()
        self.stub.answers.clear()
        self.stub.info_headers = {"x-avf-test-stand-in": None}
        self.stub.requests.clear()
        before = {p.name: p.read_bytes() for p in engine.output_dir.iterdir()}
        with self.assertRaises(RunConflict):
            self.engine().reconcile_and_cleanup()
        self.assertEqual(self.stub.operations(), ["ServerInfo"])
        self.assertEqual({p.name: p.read_bytes() for p in engine.output_dir.iterdir()}, before)

    def test_failed_request_is_not_given_an_earlier_answer(self):
        """M-4"""
        self.stub.answers["GetBucketTagging"] = drop
        self.run_and_check()
        lost = [e for e in self.check_files()["evidence"] if e.get("error_code") == "ResponseLost"]
        self.assertTrue(lost)
        for record in lost:
            self.assertNotIn("http_status", record)
            self.assertNotIn("request_id", record)

    def test_locally_refused_request_has_no_answer(self):
        engine = self.engine()
        engine.adapter.last_answer = {"http_status": 200, "request_id": "older"}
        engine.evidence.path = None
        with self.assertRaises(AdapterError):
            engine._call("DeleteBucket", "customer", lambda: engine.adapter.delete_bucket("customer"))
        self.assertNotIn("request_id", engine.evidence.records[-1])


# Inherited tests must not run a second time here.
for name in [n for n in dir(test_s3_engine.EngineTests) if n.startswith("test_") and n not in vars(AbsenceInRunTests)]:
    setattr(AbsenceInRunTests, name, None)


class AnswerTests(AdapterTestCase):
    def raw(self, status, body, headers=None):
        def answer(handler):
            send(handler, status, body, headers)
            return "handled"

        return answer

    def test_malformed_answers_become_adapter_errors(self):
        """L-1"""
        for body in (b"", b"<html>x</html>", b"<Tagging/>", b"<Tagging><TagSet><Tag><Key>avf-ownership-marker</Key></Tag></TagSet></Tagging>"):
            with self.subTest(body=body):
                self.adapter.create_bucket(BUCKET)
                self.stub.answers["GetBucketTagging"] = self.raw(200, body)
                self.fails(UnexpectedAnswer, self.adapter.inspect_resource, "bucket", BUCKET)
                self.stub.buckets.clear()
        self.stub.answers["HeadObject"] = self.raw(200, b"", {"Last-Modified": "nonsense"})
        self.fails(UnexpectedAnswer, self.adapter.head_object, BUCKET, KEY)

        def stalled_error(handler):
            handler.send_response(503)
            handler.send_header("x-amz-request-id", "stub")
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.flush()
            time.sleep(1)
            return drop(handler)

        self.stub.answers["GetObject"] = stalled_error
        with self.assertRaises((RequestTimeout, ResponseLost)):
            self.adapter.get_object(BUCKET, KEY)

    def test_temporary_faults_are_not_product_failures(self):
        """L-2"""
        for status, code in ((400, "RequestTimeout"), (408, ""), (409, "OperationAborted"), (502, ""), (504, "GatewayTimeout")):
            with self.subTest(status=status, code=code):
                self.stub.answers["PutObject"] = (status, code, None)
                self.fails(ServiceBusy, self.adapter.put_object, BUCKET, KEY, b"x", {}, applied=True)

    def test_unusual_success_is_not_accepted(self):
        """L-4"""
        calls = {
            "CreateBucket": lambda: self.adapter.create_bucket(BUCKET),
            "PutObject": lambda: self.adapter.put_object(BUCKET, KEY, b"x", {}),
            "DeleteObject": lambda: self.adapter.delete_object(BUCKET, KEY),
            "DeleteBucket": lambda: self.adapter.delete_bucket(BUCKET),
        }
        for operation, call in calls.items():
            for status in (200, 202, 206):
                if status == 200 and operation == "CreateBucket":
                    continue
                with self.subTest(operation=operation, status=status):
                    self.stub.answers[operation] = self.raw(status, b"<html>x</html>")
                    self.fails(UnexpectedAnswer, call, applied=True)

    def test_odd_request_id_is_not_recorded(self):
        for value, kept in (("abc-1", True), ("has space", False), ("x" * 129, False)):
            self.stub.answers["HeadBucket"] = (404, "", {"x-amz-request-id": value})
            self.adapter.inspect_resource("bucket", BUCKET)
            self.assertEqual("request_id" in self.adapter.last_answer, kept, value)

    def test_client_settings(self):
        config = self.adapter._client.meta.config
        self.assertEqual((config.connect_timeout, config.read_timeout), (0.5, 0.5))
        self.adapter.create_bucket(BUCKET)
        self.adapter.put_object(BUCKET, KEY, b"x", {})
        headers = {name.lower() for name in self.stub.requests[-1][1]}
        self.assertFalse({name for name in headers if "checksum" in name or name == "x-amz-trailer"})


class AmbientTests(AdapterTestCase):
    """M-3"""

    def test_home_directory_cannot_replace_the_s3_model(self):
        with tempfile.TemporaryDirectory() as home:
            for version in ("2006-03-01", "2099-01-01"):  # boto3 prefers the newest version it finds
                target = Path(home) / ".aws/models/s3" / version
                target.mkdir(parents=True)
                (target / "service-2.json").write_text('{"broken": true}', encoding="utf-8")
            with patch.dict(os.environ, {"HOME": home}), \
                    patch("botocore.loaders.Loader.CUSTOMER_DATA_PATH", str(Path(home) / ".aws/models")):
                adapter = self.build()
            adapter.create_bucket(BUCKET)
        self.assertEqual(self.stub.operations(), ["CreateBucket"])

    def test_dangerous_variables_are_refused(self):
        for name in ("BOTOCORE_EXPERIMENTAL__PLUGINS", "SSLKEYLOGFILE", "AWS_LAMBDA_FUNCTION_NAME", "BOTO_EXPERIMENTAL__ADD_PROXY_HOST_HEADER"):
            with self.subTest(name=name), patch.dict(os.environ, {name: os.devnull}), self.assertRaisesRegex(ValueError, name):
                self.build()

    def test_environment_does_not_reach_the_user_agent(self):
        with patch.dict(os.environ, {"AWS_EXECUTION_ENV": "leaky-host-detail"}):
            self.build().create_bucket(BUCKET)
        self.assertNotIn("leaky", json.dumps(self.stub.requests[0][1]))


class RedactionTests(unittest.TestCase):
    def test_hostile_text_is_fast(self):
        """M-2"""
        for unit in ("secret", "a", "a.", "token ", "token=", 'token="', "\\", " ", "token\\", "x://", "x://h?a=", "-----BEGIN ",
                     "<token", "&lt;token", "--token", "token=a ", "token=,", "token=[", "authorization", "%3d", "://"):
            text = (unit * 8000)[:8000]
            for sample in (text, "token" + text, "token=" + text, "https://h/?" + text):
                started = time.monotonic()
                clean = sanitize(sample)
                self.assertLess(time.monotonic() - started, 1.0, (unit, sample[:12]))
                self.assertEqual(sanitize(clean), clean, unit)

    def test_very_long_text_is_not_stored(self):
        for text in ("x" * 10000, "password=" + "x" * 9991):  # judged by its length before redaction
            self.assertEqual(sanitize(text), "[OMITTED: 10000 characters]")

    def test_more_credential_shapes(self):
        """L-7"""
        for text in (
            "<SecretAccessKey><![CDATA[hunter2]]></SecretAccessKey>",
            "&lt;SecretAccessKey&gt;hunter2&lt;/SecretAccessKey&gt;",
            "X-Amz-Signature%3Dhunter2",
            '{"password":["hunter2", "hunter2"]}',
            '{"password":{"v":"hunter2"}}',
            "--secret-key hunter2",
            "tool --password hunter2 --verbose",
        ):
            with self.subTest(text=text):
                clean = sanitize(text)
                self.assertNotIn("hunter2", clean)
                self.assertEqual(sanitize(clean), clean)


class RecoveryTests(TemporaryDirectoryTestCase):
    def test_retention_starts_when_the_run_stopped(self):
        """M-5"""
        adapter = fake(interrupt_after={"PutObject"})
        with patch.object(engine_module, "utc_now", return_value="2026-12-01T00:00:00.000Z"):
            engine = new_engine(self.dir, adapter)
            with self.assertRaises(SimulatedInterruption):
                engine.run()
        adapter.faults.product_error.add("DeleteBucket")
        for _ in range(2):  # a second reconcile must not move it either
            new_engine(self.dir, adapter).reconcile_and_cleanup(0)
            self.assertEqual(read_json(engine.output_dir / "run.json")["run"]["ended_at_utc"], "2026-12-01T00:00:00.000Z")

    def test_retention_start_survives_a_crash_during_reconcile(self):
        adapter = fake(interrupt_after={"PutObject"})
        with patch.object(engine_module, "utc_now", return_value="2026-12-01T00:00:00.000Z"):
            engine = new_engine(self.dir, adapter)
            with self.assertRaises(SimulatedInterruption):
                engine.run()
        with patch("aistor_validation.engine.write_reports", side_effect=SimulatedInterruption):
            with self.assertRaises(SimulatedInterruption):
                new_engine(self.dir, adapter).reconcile_and_cleanup(0)
        new_engine(self.dir, adapter).reconcile_and_cleanup(0)
        self.assertEqual(read_json(engine.output_dir / "run.json")["run"]["ended_at_utc"], "2026-12-01T00:00:00.000Z")

    def test_damaged_settled_run_is_reported(self):
        """L-6"""
        adapter = fake()
        engine = new_engine(self.dir, adapter)
        engine.run()
        (engine.output_dir / "registry.json").unlink()
        with self.assertRaises(PackageError):
            new_engine(self.dir, adapter).reconcile_and_cleanup()

    def test_new_run_directory_is_synced_before_the_first_create(self):
        """L-5"""
        adapter = fake()
        synced = []
        original = adapter.create_bucket

        def create(*arguments):
            self.assertIn(self.dir, synced)
            return original(*arguments)

        real = atomicio.fsync_directory
        with patch.object(engine_module, "fsync_directory", lambda path: (synced.append(Path(path)), real(path))), \
                patch.object(adapter, "create_bucket", create):
            self.assertEqual(new_engine(self.dir, adapter).run()["observed_test_outcome"], "PASS")


class OperatorRecordTests(unittest.TestCase):
    """L-9: the records an operator writes have an exact, checkable form."""

    def test_examples_match_and_mistakes_do_not(self):
        schema = read_json(ROOT / "schemas/high-risk-confirmation-v1.schema.json")
        example = read_json(ROOT / "examples/high-risk-confirmation.json")
        self.assertEqual(errors(example, schema), [])
        for field in example:
            self.assertTrue(errors({k: v for k, v in example.items() if k != field}, schema), field)
        self.assertTrue(errors({**example, "extra": 1}, schema))


if __name__ == "__main__":
    unittest.main()
