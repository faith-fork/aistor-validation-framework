"""The boto3 adapter against a local stand-in. Nothing here is evidence about AIStor."""

import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aistor_validation.errors import (
    AdapterError,
    BucketNotEmpty,
    BucketVersioned,
    StorageFull,
    PermissionDenied,
    ProductError,
    RequestNotSent,
    RequestTimeout,
    ResourceAlreadyExists,
    ResourceNotFound,
    ResponseLost,
)
from aistor_validation.evidence import sanitize
from aistor_validation.s3_adapter import Credentials, S3Adapter, ServiceBusy, UnexpectedAnswer
from aistor_validation.scenarios import SCENARIOS
from tests.s3_stub import Stub, error, send


BUCKET = "avf-test-bucket"
KEY = "avf-test-object"
MARKER = "a" * 32
CREDENTIALS = Credentials("synthetic-access", "synthetic-secret-value", "synthetic-session")


def drop(handler):
    """Close the connection without answering."""
    handler.connection.shutdown(socket.SHUT_RDWR)
    handler.close_connection = True
    return "handled"


class AdapterTestCase(unittest.TestCase):
    def setUp(self):
        self.stub = Stub()
        self.addCleanup(self.stub.close)
        self.adapter = self.build()

    def build(self, **changes):
        options = {
            "endpoint": self.stub.url, "credentials": CREDENTIALS,
            "request_timeout_seconds": 0.5, "max_object_size_bytes": 1024, **changes,
        }
        return S3Adapter(**options)

    def fails(self, kind, action, *arguments, applied=None):
        with self.assertRaises(kind) as caught:
            action(*arguments)
        self.assertIs(type(caught.exception), kind)
        if applied is not None:
            self.assertEqual(caught.exception.may_have_applied, applied)
        return caught.exception


class OperationTests(AdapterTestCase):
    def test_full_cycle(self):
        adapter = self.adapter
        adapter.create_bucket(BUCKET)
        self.assertEqual(adapter.inspect_resource("bucket", BUCKET), {"exists": True, "ownership_marker": None})
        adapter.tag_bucket(BUCKET, MARKER)
        self.assertEqual(adapter.inspect_resource("bucket", BUCKET), {"exists": True, "ownership_marker": MARKER})
        metadata = {"avf-ownership-marker": MARKER, "test-run-id": "r"}
        adapter.put_object(BUCKET, KEY, b"payload", metadata)
        self.assertEqual(adapter.get_object(BUCKET, KEY), b"payload")
        self.assertEqual(adapter.head_object(BUCKET, KEY), {"content_length": 7, "metadata": metadata})
        self.assertEqual(adapter.inspect_resource("object", f"{BUCKET}/{KEY}")["ownership_marker"], MARKER)
        self.fails(BucketNotEmpty, adapter.delete_bucket, BUCKET, applied=False)
        adapter.delete_resource("object", f"{BUCKET}/{KEY}")
        adapter.delete_resource("bucket", BUCKET)
        absent = {"exists": False, "ownership_marker": None}
        self.assertEqual(adapter.inspect_resource("object", f"{BUCKET}/{KEY}"), absent)
        self.assertEqual(adapter.inspect_resource("bucket", BUCKET), absent)

    def test_each_object_answer_with_a_version_is_refused(self):
        self.adapter.create_bucket(BUCKET)
        self.stub.versioned = True
        self.fails(BucketVersioned, self.adapter.put_object, BUCKET, KEY, b"x", {}, applied=True)
        self.fails(BucketVersioned, self.adapter.head_object, BUCKET, KEY)
        self.fails(BucketVersioned, self.adapter.delete_object, BUCKET, KEY, applied=True)
        self.fails(BucketVersioned, self.adapter.inspect_resource, "object", f"{BUCKET}/{KEY}")

    def test_new_requests_refuse_names_that_are_not_ours(self):
        adapter = self.adapter
        for action, arguments in (
            (adapter.delete_objects, (BUCKET, [KEY, "other"])),
            (adapter.delete_objects, ("other", [KEY])),
            (adapter.use_link, ("GET", BUCKET, "other", "")),
            (adapter.use_link, ("PUT", "other", KEY, "")),
            (adapter.presign, ("GET", BUCKET, "other", 1)),
            (adapter.copy_part, (BUCKET, "other", KEY, "id", 1, 0, 1)),
            (adapter.copy_part, (BUCKET, KEY, "other", "id", 1, 0, 1)),
        ):
            with self.subTest(action.__name__, arguments=arguments):
                self.fails(AdapterError, action, *arguments, applied=False)
        self.assertEqual(self.stub.requests, [])

    def test_links_respect_the_limits(self):
        self.fails(RequestNotSent, self.adapter.use_link, "PUT", BUCKET, KEY, "", b"x" * 1025, applied=False)
        self.assertEqual(self.stub.requests, [])
        self.stub.answers["PresignedGetObject"] = lambda handler: send(handler, 200, b"x" * 1025) or "handled"
        with self.assertRaises(AdapterError):
            self.adapter.use_link("GET", BUCKET, KEY, "")
        for status in (408, 429, 502, 503, 504):
            self.stub.answers["PresignedGetObject"] = (status, "SlowDown", None)
            with self.subTest(status), self.assertRaises(AdapterError) as caught:
                self.adapter.use_link("GET", BUCKET, KEY, "")
            self.assertEqual(caught.exception.category, "connectivity")

    def test_unclear_answers_to_a_copied_part_and_a_multi_delete(self):
        self.stub.answers["UploadPartCopy"] = lambda handler: send(handler, 200, b"<R></R>") or "handled"
        self.fails(UnexpectedAnswer, self.adapter.copy_part, BUCKET, KEY, KEY, "id", 1, 0, 1)
        body = f"<R><Error><Key>{KEY}</Key><Code>not a code: secret text</Code></Error></R>".encode()
        self.stub.answers["DeleteObjects"] = lambda handler: send(handler, 200, body) or "handled"
        self.assertEqual(self.adapter.delete_objects(BUCKET, [KEY]), {"deleted": [], "errors": {KEY: "unknown"}})

    def test_only_failed_conditions_are_answers_to_a_read(self):
        for status, code, kind in ((403, "AccessDenied", PermissionDenied), (404, "NoSuchKey", ResourceNotFound),
                                   (416, "InvalidRange", ProductError)):
            self.stub.answers["GetObject"] = (status, code, None)
            self.fails(kind, self.adapter.read_object, BUCKET, KEY)
        self.stub.answers["GetObject"] = (412, "PreconditionFailed", {"x-amz-request-id": None})  # not from S3
        self.fails(UnexpectedAnswer, self.adapter.read_object, BUCKET, KEY)

    def test_new_changes_stay_within_the_frameworks_names(self):
        adapter = self.adapter
        for call in (
            lambda: adapter.copy_object(BUCKET, "other", KEY, None),
            lambda: adapter.copy_object(BUCKET, KEY, "other", None),
            lambda: adapter.copy_object("other", KEY, KEY, None),
            lambda: adapter.put_object_tags(BUCKET, "other", {}),
            lambda: adapter.put_object_tags("other", KEY, {}),
            lambda: adapter.delete_object_tags(BUCKET, "other"),
            lambda: adapter.delete_object_tags("other", KEY),
            *(call for bucket, key in ((BUCKET, "other"), ("other", KEY)) for call in (
                lambda bucket=bucket, key=key: adapter.create_upload(bucket, key, {}),
                lambda bucket=bucket, key=key: adapter.upload_part(bucket, key, "id", 1, b""),
                lambda bucket=bucket, key=key: adapter.complete_upload(bucket, key, "id", []),
                lambda bucket=bucket, key=key: adapter.abort_upload(bucket, key, "id"),
            )),
            lambda: adapter.upload_part(BUCKET, KEY, "id", 1, b"x" * (adapter.max_object_size_bytes + 1)),
        ):
            with self.assertRaises(AdapterError) as caught:
                call()
            self.assertFalse(caught.exception.sent)
        self.assertEqual(self.stub.requests, [])

    def test_new_changes_refuse_versions_and_unconfirmed_copies(self):
        with patch.object(self.adapter, "_send", return_value={"VersionId": "v", "CopyObjectResult": {"ETag": "x"}}):
            self.fails(BucketVersioned, self.adapter.copy_object, BUCKET, KEY, KEY, None, applied=True)
            self.fails(BucketVersioned, self.adapter.put_object_tags, BUCKET, KEY, {}, applied=True)
            self.fails(BucketVersioned, self.adapter.delete_object_tags, BUCKET, KEY, applied=True)
        with patch.object(self.adapter, "_send", return_value={}):
            self.fails(UnexpectedAnswer, self.adapter.copy_object, BUCKET, KEY, KEY, None, applied=True)

    def test_only_a_clear_no_counts_as_refused(self):
        def inside_success(handler):
            send(handler, 200, error(code))
            return "handled"

        for status, code, refused in ((400, "InvalidPart", True), (404, "NoSuchUpload", True), (500, "InvalidPart", False),
                                      (503, "SlowDown", False), (403, "AccessDenied", False), (200, "InvalidPart", True),
                                      (200, "InternalError", False)):
            with self.subTest(status=status, code=code):
                self.stub.answers["CompleteMultipartUpload"] = inside_success if status == 200 else (status, code, None)
                with self.assertRaises(AdapterError) as caught:
                    self.adapter.complete_upload(BUCKET, KEY, "id", [])
                self.assertEqual((caught.exception.refused, caught.exception.code), (refused, code))

    def test_abort_needs_its_own_success_status(self):
        self.stub.answers["AbortMultipartUpload"] = lambda handler: send(handler, 200) or "handled"
        self.fails(UnexpectedAnswer, self.adapter.abort_upload, BUCKET, KEY, "id", applied=True)

    def test_upload_answers_that_prove_nothing(self):
        adapter = self.adapter
        with patch.object(adapter, "_send", return_value={}):
            self.fails(UnexpectedAnswer, adapter.create_upload, BUCKET, KEY, {}, applied=True)
            self.fails(UnexpectedAnswer, adapter.upload_part, BUCKET, KEY, "id", 1, b"x", applied=True)
            self.fails(UnexpectedAnswer, adapter.complete_upload, BUCKET, KEY, "id", [], applied=True)
        with patch.object(adapter, "_send", return_value={"ETag": "x", "VersionId": "v"}):
            self.fails(BucketVersioned, adapter.complete_upload, BUCKET, KEY, "id", [], applied=True)
        for answer in ({}, {"IsTruncated": True}, {"Uploads": [{}]}, {"Parts": [{}]}):
            with patch.object(adapter, "_send", return_value=answer):
                if "Parts" not in answer:
                    self.fails(UnexpectedAnswer, adapter.list_uploads, BUCKET, KEY)
                if "Uploads" not in answer:
                    self.fails(UnexpectedAnswer, adapter.list_parts, BUCKET, KEY, "id")
        uploads = {"IsTruncated": False, "Uploads": [{"Key": KEY, "UploadId": "ours"}, {"Key": KEY + "x", "UploadId": "other"}]}
        with patch.object(adapter, "_send", return_value=uploads):
            self.assertEqual(adapter.list_uploads(BUCKET, KEY), ["ours"])

    def test_error_inside_a_successful_copy_answer(self):
        def answer(code):
            def reply(handler):
                send(handler, 200, error(code))
                return "handled"
            return reply

        for code, kind in (("AccessDenied", PermissionDenied), ("InternalError", ProductError)):
            self.stub.answers["CopyObject"] = answer(code)
            self.fails(kind, self.adapter.copy_object, BUCKET, KEY, KEY, None, applied=True)
            self.assertEqual(self.adapter.last_answer["http_status"], 200)
        for code, kind in (("XMinioStorageFull", StorageFull), ("SlowDown", ServiceBusy)):
            self.stub.answers["CopyObject"] = answer(code)
            self.fails(kind, self.adapter.copy_object, BUCKET, KEY, KEY, None, applied=True)
        for body in (b"<html>ok</html", b"  <?xml version='1.0'?><CopyObjectResult/>"):  # not an error, but unreadable
            self.stub.answers["CopyObject"] = lambda handler, body=body: send(handler, 200, body) or "handled"
            self.fails(UnexpectedAnswer, self.adapter.copy_object, BUCKET, KEY, KEY, None, applied=True)
        self.stub.answers["CopyObject"] = (500, "AccessDenied", None)  # a real server fault
        self.fails(ProductError, self.adapter.copy_object, BUCKET, KEY, KEY, None, applied=True)
        self.assertEqual(self.adapter.last_answer["http_status"], 500)

    def test_listing_answers(self):
        with patch.object(self.adapter, "_send", return_value={"NextMarker": "n", "Contents": [{"Key": "a"}]}):
            self.assertEqual(self.adapter.list_objects(BUCKET, version=1)["next"], "n")
        for answer in ({"Contents": [{}]}, {"Contents": [1]}, {"CommonPrefixes": [{}]}):
            with patch.object(self.adapter, "_send", return_value=answer):
                self.fails(UnexpectedAnswer, self.adapter.list_objects, BUCKET)

    def test_read_needs_an_etag_and_respects_the_size_limit(self):
        def reply(body, headers):
            def answer(handler):
                send(handler, 200, body, headers)
                return "handled"
            return answer

        self.stub.answers["GetObject"] = reply(b"x", {})
        self.fails(UnexpectedAnswer, self.adapter.read_object, BUCKET, KEY)
        self.stub.answers["GetObject"] = reply(b"x" * (self.adapter.max_object_size_bytes + 1), {"ETag": '"x"'})
        with self.assertRaises(AdapterError):
            self.adapter.read_object(BUCKET, KEY)

    def test_delete_marker_alone_means_versioned(self):
        with patch.object(self.adapter, "_send", return_value={"DeleteMarker": True}):
            self.fails(BucketVersioned, self.adapter.delete_object, BUCKET, KEY, applied=True)

    def test_labels_that_differ_only_in_case_are_refused(self):
        with patch.object(self.adapter, "_send", return_value={"Metadata": {"Avf-Ownership-Marker": "a", "avf-ownership-marker": "b"}}):
            self.fails(UnexpectedAnswer, self.adapter.head_object, BUCKET, KEY)

    def test_ignored_tag_is_visible(self):
        self.stub.store_tags = False
        self.adapter.create_bucket(BUCKET)
        self.adapter.tag_bucket(BUCKET, MARKER)
        self.assertEqual(self.adapter.inspect_resource("bucket", BUCKET), {"exists": True, "ownership_marker": None})

    def test_names_outside_the_framework_are_never_changed(self):
        for action, arguments in (
            (self.adapter.create_bucket, ("customer",)),
            (self.adapter.tag_bucket, ("customer", MARKER)),
            (self.adapter.delete_bucket, ("customer",)),
            (self.adapter.delete_resource, ("bucket", "customer")),
            (self.adapter.put_object, ("customer", KEY, b"", {})),
            (self.adapter.put_object, (BUCKET, "customer", b"", {})),
            (self.adapter.delete_object, (BUCKET, "customer")),
            (self.adapter.delete_resource, ("object", f"customer/{KEY}")),
        ):
            with self.subTest(action=action.__name__, arguments=arguments):
                self.fails(AdapterError, action, *arguments, applied=False)
        self.assertEqual(self.stub.requests, [])

    def test_size_limit_applies_both_ways(self):
        self.fails(RequestNotSent, self.adapter.put_object, BUCKET, KEY, b"x" * 1025, {}, applied=False)
        self.assertEqual(self.stub.requests, [])
        self.stub.objects[(BUCKET, KEY)] = (b"x" * 1025, {})
        self.fails(UnexpectedAnswer, self.adapter.get_object, BUCKET, KEY)


class ErrorTests(AdapterTestCase):
    def test_service_errors(self):
        for status, code, kind, applied in (
            (409, "BucketAlreadyExists", ResourceAlreadyExists, False),
            (409, "BucketAlreadyOwnedByYou", ResourceAlreadyExists, False),
            (403, "AccessDenied", PermissionDenied, False),
            (403, "SomethingNew", PermissionDenied, False),
            (400, "ExpiredToken", PermissionDenied, False),
            (503, "SlowDown", ServiceBusy, True),
            (500, "InternalError", ProductError, True),
            (507, "XMinioStorageFull", StorageFull, True),
            (507, "SomethingElse", StorageFull, True),
            (501, "NotImplemented", ProductError, True),
        ):
            with self.subTest(code=code):
                self.stub.answers["CreateBucket"] = (status, code, None)
                error = self.fails(kind, self.adapter.create_bucket, BUCKET, applied=applied)
                self.assertEqual(error.code, code)

    def test_server_text_is_not_trusted(self):
        self.stub.answers["CreateBucket"] = (500, "synthetic-secret-value http://x/?a=b", None)
        error = self.fails(ProductError, self.adapter.create_bucket, BUCKET)
        self.assertEqual((error.code, str(error)), ("ProductError", "the service returned an error"))
        self.assertIsNone(error.__cause__)

    def test_only_s3_can_say_a_resource_is_absent(self):
        no_id = {"x-amz-request-id": None}
        for operation, target in (("HeadBucket", ("bucket", BUCKET)), ("HeadObject", ("object", f"{BUCKET}/{KEY}"))):
            for answer, kind in (
                ((404, "", no_id), UnexpectedAnswer),  # a load balancer's own 404
                ((200, "", no_id), UnexpectedAnswer),
                ((403, "", None), PermissionDenied),
                ((500, "", None), ProductError),
                ((503, "", None), ServiceBusy),
            ):
                with self.subTest(operation=operation, answer=answer):
                    self.stub.answers[operation] = answer
                    self.fails(kind, self.adapter.inspect_resource, *target)

    def test_unreadable_marker_is_an_error_not_a_missing_marker(self):
        self.adapter.create_bucket(BUCKET)
        for status, code, kind in ((403, "AccessDenied", PermissionDenied), (500, "InternalError", ProductError)):
            with self.subTest(code=code):
                self.stub.answers["GetBucketTagging"] = (status, code, None)
                self.fails(kind, self.adapter.inspect_resource, "bucket", BUCKET)

    def test_delete_accepted_by_something_else_is_not_success(self):
        self.stub.answers["DeleteBucket"] = (204, "", {"x-amz-request-id": None})
        self.fails(UnexpectedAnswer, self.adapter.delete_bucket, BUCKET)


class ConnectionTests(AdapterTestCase):
    def test_no_connection_means_not_applied(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))  # bound but not listening
            adapter = self.build(endpoint=f"http://127.0.0.1:{unused.getsockname()[1]}")
            self.fails(RequestNotSent, adapter.create_bucket, BUCKET, applied=False)

    def test_lost_and_late_answers_are_uncertain_and_sent_once(self):
        def late(handler):
            time.sleep(1)
            return drop(handler)

        for label, answer, kind in (("lost", drop, ResponseLost), ("late", late, RequestTimeout)):
            with self.subTest(label=label):
                self.stub.requests.clear()
                self.stub.answers["CreateBucket"] = answer
                self.fails(kind, self.adapter.create_bucket, BUCKET, applied=True)
                self.assertEqual(self.stub.operations(), ["CreateBucket"])

    def test_errors_and_redirects_are_never_resent(self):
        elsewhere = Stub()
        self.addCleanup(elsewhere.close)
        no_region = {"Location": f"{elsewhere.url}/{BUCKET}"}  # boto3 would ask HeadBucket for the region
        location = {**no_region, "x-amz-bucket-region": "eu-west-1"}
        calls = {
            "CreateBucket": lambda: self.adapter.create_bucket(BUCKET),
            "HeadBucket": lambda: self.adapter.inspect_resource("bucket", BUCKET),
            "PutObject": lambda: self.adapter.put_object(BUCKET, KEY, b"x", {}),
            "DeleteObject": lambda: self.adapter.delete_object(BUCKET, KEY),
        }
        for operation, call in calls.items():
            for status, code, headers in (
                (500, "InternalError", None), (503, "SlowDown", None), (429, "TooManyRequests", None),
                (400, "RequestTimeout", None), (301, "PermanentRedirect", location), (302, "", location),
                (307, "TemporaryRedirect", location), (400, "AuthorizationHeaderMalformed", location),
                (400, "IllegalLocationConstraintException", location), (301, "PermanentRedirect", no_region),
            ):
                with self.subTest(operation=operation, status=status, code=code):
                    self.stub.requests.clear()
                    self.stub.answers[operation] = (status, code, headers)
                    with self.assertRaises(AdapterError) as caught:
                        call()
                    self.assertEqual(type(caught.exception) is UnexpectedAnswer, status < 400)
                    self.assertEqual(self.stub.operations(), [operation])
        self.assertEqual(elsewhere.requests, [])

    def test_partial_and_slow_bodies_are_not_accepted(self):
        def partial(handler):
            handler.send_response(200)
            handler.send_header("x-amz-request-id", "stub")
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b"short")
            handler.wfile.flush()
            return drop(handler)

        def stalled(handler):
            handler.send_response(200)
            handler.send_header("x-amz-request-id", "stub")
            handler.send_header("Content-Length", "100")
            handler.end_headers()
            handler.wfile.write(b"short")
            handler.wfile.flush()
            time.sleep(1)
            return drop(handler)

        def trickle(handler):  # never silent long enough for a socket timeout
            handler.send_response(200)
            handler.send_header("x-amz-request-id", "stub")
            handler.send_header("Content-Length", "20")
            handler.end_headers()
            for _ in range(20):
                handler.wfile.write(b"x")
                handler.wfile.flush()
                time.sleep(0.1)
            return "handled"

        for label, answer, kind in (
            ("partial", partial, ResponseLost), ("stalled", stalled, ResponseLost), ("trickle", trickle, RequestTimeout),
        ):
            with self.subTest(label=label):
                self.stub.answers["GetObject"] = answer
                started = time.monotonic()
                self.fails(kind, self.adapter.get_object, BUCKET, KEY)
                self.assertLess(time.monotonic() - started, 1.2)


class ConfigurationTests(AdapterTestCase):
    def test_environment_and_home_files_are_ignored(self):
        trap = Stub()
        self.addCleanup(trap.close)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / ".aws" / "config"
            config.parent.mkdir()
            config.write_text(f"[default]\naws_access_key_id = wrong\naws_secret_access_key = wrong\n"
                              f"endpoint_url = {trap.url}\nmax_attempts = 9\nca_bundle = /missing\n"
                              "s3 =\n    use_accelerate_endpoint = true\n    payload_signing_enabled = false\n", encoding="utf-8")
            (config.parent / "credentials").write_text(config.read_text(encoding="utf-8"), encoding="utf-8")
            hostile = {
                "HOME": directory,
                "AWS_CONFIG_FILE": str(config), "AWS_SHARED_CREDENTIALS_FILE": str(config), "AWS_PROFILE": "missing",
                "AWS_ACCESS_KEY_ID": "wrong", "AWS_SECRET_ACCESS_KEY": "wrong", "AWS_SESSION_TOKEN": "wrong",
                "AWS_ENDPOINT_URL": trap.url, "AWS_ENDPOINT_URL_S3": trap.url, "AWS_MAX_ATTEMPTS": "9",
                "AWS_USE_FIPS_ENDPOINT": "true", "AWS_USE_DUALSTACK_ENDPOINT": "true", "AWS_CSM_ENABLED": "true",
                "HTTP_PROXY": trap.url, "http_proxy": trap.url, "ALL_PROXY": trap.url, "AWS_REGION": "wrong-1",
            }
            with patch.dict(os.environ, hostile):
                adapter = self.build()
                adapter.create_bucket(BUCKET)
                self.stub.answers["HeadBucket"] = (500, "InternalError", None)
                self.fails(ProductError, adapter.inspect_resource, "bucket", BUCKET)
        self.assertEqual(self.stub.operations(), ["CreateBucket", "HeadBucket"])
        self.assertEqual(trap.requests, [])
        headers = self.stub.requests[0][1]
        self.assertIn("Credential=synthetic-access/", headers["Authorization"])
        self.assertIn("/us-east-1/s3/", headers["Authorization"])
        self.assertEqual(headers["X-Amz-Security-Token"], "synthetic-session")

    def test_draft_policy_grants_exactly_what_the_adapter_needs(self):
        path = Path(__file__).resolve().parents[1] / "examples/runner-policy.json"
        statements = json.loads(path.read_text(encoding="utf-8"))["Statement"]
        allowed = {action for s in statements if s["Effect"] == "Allow" for action in s["Action"]}
        self.assertEqual(allowed, S3Adapter.REQUIRED_PERMISSIONS.union(*(s.permissions for s in SCENARIOS.values())) | {"admin:ServerInfo"})
        for statement in statements:
            if statement["Effect"] == "Allow":
                self.assertTrue(all(r.startswith("arn:aws:s3:::avf-") for r in statement.get("Resource", [])))

    def test_unsafe_endpoints_are_refused(self):
        for endpoint in ("http://storage.example", "http://10.0.0.1:9000", "https://user:pass@storage.example",
                         "https://storage.example/path", "https://storage.example?x=1", "storage.example", "ftp://127.0.0.1", ""):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                self.build(endpoint=endpoint)
        self.build(endpoint="https://storage.example:9000")

    def test_untrusted_certificate_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            key, certificate = Path(directory) / "key.pem", Path(directory) / "cert.pem"
            subprocess.run(
                [shutil.which("openssl") or "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                 "-subj", "/CN=stub", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", str(key), "-out", str(certificate)],
                check=True, capture_output=True,
            )
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificate, key)
            self.stub.server.socket = context.wrap_socket(self.stub.server.socket, server_side=True)
            endpoint = self.stub.url.replace("http:", "https:")
            self.fails(ResponseLost, self.build(endpoint=endpoint).create_bucket, BUCKET)
            self.assertEqual(self.stub.requests, [])
            self.build(endpoint=endpoint, ca_bundle=str(certificate)).create_bucket(BUCKET)
            self.assertEqual(self.stub.operations(), ["CreateBucket"])

    def test_credentials_do_not_appear_in_text(self):
        for text in (repr(CREDENTIALS), str(CREDENTIALS), repr(self.adapter)):
            self.assertNotIn("synthetic-", text)
        cleaned = sanitize({"m": " ".join(CREDENTIALS.secret_values())}, CREDENTIALS.secret_values())
        self.assertNotIn("synthetic", cleaned["m"])


if __name__ == "__main__":
    unittest.main()
