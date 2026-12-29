"""The core S3 scenarios against the local stand-in. Nothing here is evidence about AIStor."""

import json
import tempfile
import unittest
from dataclasses import replace
from hashlib import md5
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote, unquote

from aistor_validation import scenarios
from aistor_validation.atomicio import content_sha256
from aistor_validation.engine import RunCancelled, RunConflict
from aistor_validation.errors import PermissionDenied, ResponseLost, StorageFull
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.package import PackageError, _load
from aistor_validation.registry import OwnershipViolation
from aistor_validation.reporting import _command, _parity, _policies, render_html
from aistor_validation.scenarios import DATA_CHECKS, OBJECT_ID, SCENARIOS
from tests.s3_stub import error, send, sent_metadata
from tests.test_fake_execution import RUN_ID, new_engine
from tests.test_s3_adapter import drop
from tests.test_s3_engine import LIMITS, EngineTests


CORE = ("S3-OBJ-002", "S3-OBJ-004", "S3-OBJ-006", "S3-OBJ-008", "S3-OBJ-010")
MULTIPART = ("S3-MPU-001", "S3-MPU-002", "S3-MPU-003", "S3-MPU-005")
EDGE = ("S3-OBJ-005", "S3-OBJ-007", "S3-OBJ-009", "S3-OBJ-011", "S3-OBJ-012", "S3-MPU-004", "S3-MPU-006")
VERSIONS = ("S3-VSN-001", "S3-VSN-002", "S3-VSN-003")
TENANT = ("IAM-TEN-002", "IAM-TEN-003", "IAM-TEN-004", "IAM-TEN-005", "IAM-TEN-009")
CHANGES = {"delete_objects", "upload_part_copy", "presigned_put", "create_multipart_upload", "upload_part", "complete_multipart_upload", "abort_multipart_upload", "create_bucket", "put_bucket_tagging", "put_object", "copy_object", "put_object_tagging",
           "delete_object_tagging", "delete_object", "delete_bucket"}


class CoreTestCase(EngineTests):
    """Reuses the helpers of EngineTests, not its tests."""

    def setUp(self):
        super().setUp()
        limits = patch.dict(LIMITS, max_object_size_bytes=6 * 1024 * 1024)
        limits.start()
        self.addCleanup(limits.stop)
        wait = patch.object(scenarios, "LINK_WAIT", 2.1)  # the stand-in uses the same clock
        wait.start()
        self.addCleanup(wait.stop)

    def small_parts(self):
        """Same steps with parts of 2 kB instead of 5 MiB."""
        size = patch.object(scenarios, "PART_SIZE", 2000)
        size.start()
        self.addCleanup(size.stop)
        self.stub.smallest_part = 2000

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
        for scenario in CORE + MULTIPART + EDGE:  # with parts of the real size
            with self.subTest(scenario):
                self.in_new_directory()
                _, result = self.core(scenario)
                report = self.check_files()
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"))
                self.assertTrue(report["clean_pass"])
                self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))
                used = {e["operation"] for e in report["evidence"]} - {
                    "Assertion", "InspectBucket", "InspectObject", "InspectUpload", "ReadUserPolicy", "GetBucketPolicy"}
                self.assertEqual(used, set(SCENARIOS[scenario].operations))
                self.assertEqual(SCENARIOS[scenario].aws_reference is None, scenario == "S3-OBJ-012")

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

        def complete_wrongly(handler):
            bucket, key = handler.path.partition("?")[0].strip("/").split("/", 1)
            marker = next(iter(stub.uploads.values()))["metadata"]["x-amz-meta-avf-ownership-marker"]
            stub.objects[(bucket, key)] = (b"other", {"x-amz-meta-avf-ownership-marker": marker})
            send(handler, 200, b"<R><ETag>x</ETag></R>")
            return "handled"

        def pretend_to_abort(handler):
            if stub.operations().count("AbortMultipartUpload") == 1:
                bucket = handler.path.strip("/").partition("/")[0]
                stub.objects[(bucket, "surprise")] = (b"", {})
                send(handler, 204)
                return "handled"

        def ignore_replacement(handler):
            if stub.operations().count("UploadPart") == 3:
                stub.smallest_part = 0  # or the old, small part is refused at the end
                send(handler, 200, headers={"ETag": f'"{md5(b"old " + scenarios.SMALL_PART).hexdigest()}"'})
                return "handled"

        def names(scenario):
            return {check.name for check in SCENARIOS[scenario].checks}

        def always_wrong(handler):
            send(handler, 200, b"WRONG", {"ETag": '"x"'})
            return "handled"

        one_page = "<IsTruncated>true</IsTruncated><NextContinuationToken>same</NextContinuationToken>" + "".join(
            f"<Contents><Key>x{number}</Key></Contents>" for number in range(3))
        cases = (
            ("S3-OBJ-002", {"PutObject": keep_first}, names("S3-OBJ-002") - {"overwrite_lists_object_once"}),
            ("S3-OBJ-002", {"ListObjectsV2": listing("")}, {"overwrite_lists_object_once"}),
            ("S3-OBJ-006", {"ListObjectsV2": listing(one_page), "ListObjects": listing(one_page)}, names("S3-OBJ-006")),
            ("S3-OBJ-004", {"CopyObject": wrong_copy}, names("S3-OBJ-004")),
            ("S3-OBJ-008", {"GetObject": ignore_conditions},
             {"range_returns_only_those_bytes", "range_is_reported", "if_match_other_is_refused", "if_none_match_same_is_not_modified"}),
            ("S3-OBJ-008", {"GetObject": always_wrong},
             names("S3-OBJ-008") - {"if_match_same_returns_object", "if_none_match_other_returns_object"}),
            ("S3-OBJ-008", {"GetObject": refuse_conditions},
             {"if_match_same_returns_object", "if_none_match_same_is_not_modified", "if_none_match_other_returns_object"}),
            ("S3-OBJ-010", {"PutObjectTagging": acknowledge(200)}, {"object_tags_are_stored", "object_tags_are_replaced_as_a_set"}),
            ("S3-OBJ-010", {"DeleteObjectTagging": acknowledge(204)}, {"object_tags_are_removed"}),
        )
        self.small_parts()
        no_uploads = listing("<IsTruncated>false</IsTruncated>")
        cases += (
            ("S3-MPU-001", {"CompleteMultipartUpload": complete_wrongly}, names("S3-MPU-001")),
            ("S3-MPU-002", {"AbortMultipartUpload": pretend_to_abort}, names("S3-MPU-002") - {"unfinished_upload_is_listed"}),
            ("S3-MPU-002", {"ListMultipartUploads": no_uploads}, {"unfinished_upload_is_listed"}),
            ("S3-MPU-003", {"UploadPart": ignore_replacement}, names("S3-MPU-003")),
            ("S3-MPU-005", {"CompleteMultipartUpload": complete_wrongly}, names("S3-MPU-005")),
        )
        cases += self.edge_cases(names, complete_wrongly, no_uploads)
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
        self.assertEqual(seen, set().union(*(names(scenario) for scenario in CORE + MULTIPART + EDGE)))

    def edge_cases(self, names, complete_wrongly, no_uploads):
        stub = self.stub

        def name_of(handler):
            return tuple(unquote(handler.path.partition("?")[0]).lstrip("/").split("/", 1))

        def delete_the_wrong_one(handler):
            kept = next(name for name in stub.objects if name[1].endswith("kept.txt"))
            stub.objects[kept] = (b"changed", stub.objects[kept][1])
            send(handler, 200, b"<R><Error><Key>avf-x</Key><Code>AccessDenied</Code></Error></R>")
            return "handled"

        def wrong_content(handler):
            send(handler, 200, b"WRONG", {"ETag": '"x"'})
            return "handled"

        def pad_empty_files(handler):
            if name_of(handler)[1].endswith("empty-file"):
                stub.objects[name_of(handler)] = (b"x", sent_metadata(handler))
                send(handler, 200, headers={"ETag": '"x"'})
                return "handled"

        def without(*headers):
            def answer(handler):
                for header in headers:
                    del handler.headers[header]
            return answer

        def store_although_refused(handler):
            if handler.headers.get("If-None-Match") and name_of(handler) in stub.objects:
                stub.objects[name_of(handler)] = (b"stored", sent_metadata(handler))
                send(handler, 412, error("PreconditionFailed"))
                return "handled"

        def refuse_if(header):
            def answer(handler):
                if handler.headers.get(header):
                    send(handler, 412, error("PreconditionFailed"))
                    return "handled"
            return answer

        def accept_any_link(handler):
            getattr(stub, "GetObject" if handler.command == "GET" else "PutObject")(handler, *name_of(handler), b"by link")
            return "handled"

        def complete_and_damage(handler):
            source = next(name for name in stub.objects if name[1].endswith("source.bin"))
            stub.objects[source] = (b"changed", stub.objects[source][1])
            return complete_wrongly(handler)

        def exact_name_only(handler):  # as MinIO documents it for AIStor
            if not any(upload["name"][1] == handler.query.get("prefix") for upload in stub.uploads.values()):
                return no_uploads(handler)

        links = {"PresignedGetObject": accept_any_link, "PresignedPutObject": accept_any_link}
        return (
            ("S3-OBJ-005", {"DeleteObjects": delete_the_wrong_one}, names("S3-OBJ-005")),
            ("S3-OBJ-007", {"PutObject": self.refuse_double_slash, "HeadObject": self.refuse_double_slash}, {"unusual_names_are_accepted"}),
            ("S3-OBJ-007", {"GetObject": wrong_content}, {"unusual_names_keep_their_content"}),
            ("S3-OBJ-007", {"ListObjectsV2": no_uploads}, {"unusual_names_are_listed_unchanged"}),
            ("S3-OBJ-007", {"PutObject": pad_empty_files}, {"empty_file_is_kept"}),
            ("S3-OBJ-009", {"PutObject": without("If-Match", "If-None-Match")},
             {"write_if_absent_is_refused_if_present", "write_with_old_etag_is_refused"}),
            ("S3-OBJ-009", {"PutObject": store_although_refused}, {"conditional_writes_keep_the_right_content"}),
            ("S3-OBJ-009", {"PutObject": refuse_if("If-None-Match")}, {"write_if_absent_works"}),
            ("S3-OBJ-009", {"PutObject": refuse_if("If-Match")}, {"write_with_current_etag_works"}),
            ("S3-OBJ-011", {"PutObject": without("x-amz-checksum-sha256", "Content-MD5")}, names("S3-OBJ-011")),
            ("S3-OBJ-012", links, {"read_without_a_link_is_refused", "link_does_not_open_another_file", "link_for_reading_cannot_write",
                                   "expired_link_is_refused", "link_upload_stores_the_content"}),
            ("S3-OBJ-012", {"PresignedGetObject": wrong_content},
             {"read_without_a_link_is_refused", "link_does_not_open_another_file", "expired_link_is_refused", "linked_file_is_intact"}),
            ("S3-OBJ-012", {"PresignedGetObject": (403, "AccessDenied", None)}, {"link_opens_the_file", "link_for_reading_cannot_write"}),
            ("S3-MPU-004", {"CompleteMultipartUpload": complete_and_damage}, names("S3-MPU-004")),
            ("S3-MPU-006", {"ListMultipartUploads": no_uploads}, names("S3-MPU-006")),
            ("S3-MPU-006", {"ListMultipartUploads": exact_name_only}, names("S3-MPU-006") - {"uploads_are_found_by_full_name"}),
        )

    @staticmethod
    def refuse_double_slash(handler):
        if "//" in handler.path:
            send(handler, 400, error("XMinioInvalidObjectName"))
            return "handled"

    def test_refused_name_does_not_stop_the_others_or_the_cleanup(self):
        self.stub.answers = {name: self.refuse_double_slash for name in ("PutObject", "HeadObject")}
        _, result = self.core("S3-OBJ-007")
        self.assertEqual((result["reason"], result["cleanup_outcome"], self.stub.buckets), ("assertion_failed", "SUCCEEDED", {}))
        failed = next(a for a in result["assertions"] if not a["passed"])
        self.assertEqual(failed["observed"], "folder//file.txt: XMinioInvalidObjectName")
        self.assertFalse(failed["name"] in DATA_CHECKS)

    # -- wrong data must be recorded even if a later request fails

    def broken_checks(self, scenario, **answers):
        self.in_new_directory()
        self.stub.requests.clear()
        self.stub.answers = answers
        _, result = self.core(scenario)
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("FAIL", "assertion_failed"))
        self.assertEqual((result["cleanup_outcome"], self.stub.buckets), ("SUCCEEDED", {}))
        return {a["name"] for a in result["assertions"] if not a["passed"]}

    def test_wrong_data_is_kept_if_a_later_request_fails(self):
        def on_call(number, action, operation="GetObject", then=(503, "SlowDown", None)):
            def answer(handler):
                count = self.stub.operations().count(operation)
                if count == number:
                    return action(handler)
                if count > number:
                    send(handler, then[0], error(then[1]))
                    return "handled"
            return answer

        def wrong(handler):
            send(handler, 200, b"WRONG", {"ETag": '"x"'})
            return "handled"

        for scenario, number, check in (("S3-OBJ-007", 1, "unusual_names_keep_their_content"),
                                        ("S3-OBJ-009", 2, "conditional_writes_keep_the_right_content"),
                                        ("S3-OBJ-008", 2, "partial_reads_return_the_content")):
            with self.subTest(scenario):
                self.assertEqual(self.broken_checks(scenario, GetObject=on_call(number, wrong)), {check})
                self.assertIn(check, DATA_CHECKS)

    def test_whole_file_that_never_comes_is_not_called_seen(self):
        def part(handler):
            send(handler, 206, scenarios.PAYLOAD[5:15], {"ETag": '"x"', "Content-Range": f"bytes 5-14/{len(scenarios.PAYLOAD)}"})
            return "handled"

        self.assertIn("partial_reads_return_the_content", self.broken_checks("S3-OBJ-008", GetObject=part))

    # -- links

    def test_link_that_does_not_open_leads_to_a_look_at_the_file(self):
        gone = {"PresignedGetObject": (404, "NoSuchKey", None), "GetObject": (404, "NoSuchKey", None)}
        self.assertIn("stored_object_is_found", self.broken_checks("S3-OBJ-012", **gone))
        refused = {"PresignedGetObject": (403, "AccessDenied", None)}
        self.assertNotIn("linked_file_is_intact", self.broken_checks("S3-OBJ-012", **refused))
        self.assertIn("GetObject", self.stub.operations())

    def test_link_for_reading_is_refused_only_because_it_would_write(self):
        def any_method(handler):
            """Refuses headers that the link does not name, but not another kind of request."""
            query = dict(part.partition("=")[::2] for part in handler.path.partition("?")[2].split("&"))
            named = unquote(query["X-Amz-SignedHeaders"]).split(";")
            sent = [name.lower() for name in handler.headers if name.lower().startswith("x-amz-meta-")]
            if "uploaded" in handler.path or not set(sent) <= set(named):
                return None
            self.stub.PutObject(handler, *unquote(handler.path.partition("?")[0]).lstrip("/").split("/", 1), b"by link")
            return "handled"

        self.assertEqual(self.broken_checks("S3-OBJ-012", PresignedPutObject=any_method), {"link_for_reading_cannot_write"})

    def test_upload_link_without_a_confirmation_is_not_lost_data(self):
        def unconfirmed(handler):
            if "uploaded" in handler.path:
                send(handler, 200)
                return "handled"

        self.stub.answers = {"PresignedPutObject": unconfirmed}
        _, result = self.core("S3-OBJ-012")
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("INCONCLUSIVE", "connectivity_failure"))
        self.assertEqual([a["name"] for a in result["assertions"] if not a["passed"]], [])

    def test_accepted_wrong_writes_are_cleaned_up(self):
        def accept(handler):
            for header in ("x-amz-checksum-sha256", "Content-MD5"):
                del handler.headers[header]

        self.assertIn("damaged_upload_is_refused", self.broken_checks("S3-OBJ-011", PutObject=accept))
        self.assertEqual(self.stub.objects, {})

    # -- listings

    def test_listings_that_never_end_or_ignore_the_page_size(self):
        def rewrite(old, new):
            """The stand-in's own answer with one change."""
            def answer(handler):
                bucket, _, _ = handler.path.partition("?")[0].strip("/").partition("/")
                body = []
                with patch("tests.s3_stub.send", lambda h, status, content=b"", headers=None: body.append((status, content))):
                    getattr(self.stub, self.stub.operations()[-1])(handler, bucket, "", b"")
                send(handler, body[0][0], body[0][1].replace(old, new))
                return "handled"
            return answer

        more, last = b"<IsTruncated>true</IsTruncated>", b"<IsTruncated>false</IsTruncated>"
        self.assertEqual(self.broken_checks("S3-OBJ-007", ListObjectsV2=rewrite(last, more)), {"unusual_names_are_listed_unchanged"})

        def by_page(handler):
            if "max-uploads" in handler.query:
                del handler.query["max-uploads"]
        self.assertEqual(self.broken_checks("S3-MPU-006", ListMultipartUploads=by_page), {"uploads_are_listed_in_pages"})

        def endless_uploads(handler):
            if handler.query.get("prefix", "").endswith(".bin"):
                return None  # what cleanup asks
            return rewrite(last, more)(handler)
        self.assertLessEqual({"uploads_are_found_by_start_of_name", "uploads_of_a_bucket_are_listed"},
                             self.broken_checks("S3-MPU-006", ListMultipartUploads=endless_uploads))

        def reverse(handler):
            listed = sorted((n[1] for n in self.stub.objects), reverse=True)
            xml = "".join(f"<Contents><Key>{quote(name)}</Key></Contents>" for name in listed)
            send(handler, 200, f"<R><EncodingType>url</EncodingType><IsTruncated>false</IsTruncated><KeyCount>{len(listed)}</KeyCount>{xml}</R>".encode())
            return "handled"
        self.assertEqual(self.broken_checks("S3-OBJ-007", ListObjectsV2=reverse), {"unusual_names_are_listed_unchanged"})

    # -- a refused question proves nothing about a bucket or an upload

    def test_bucket_or_upload_is_never_called_absent_by_a_refusal(self):
        def create_then_refuse(operation):
            def answer(handler):
                bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
                with patch("tests.s3_stub.send"):
                    getattr(self.stub, operation)(handler, bucket, key, b"")
                send(handler, 400, error("InvalidRequest"))
                return "handled"
            return answer

        def refuse_after_the_create(handler):
            if "CreateMultipartUpload" in self.stub.operations():
                send(handler, 400, error("InvalidRequest"))
                return "handled"

        for scenario, answers in (
            ("S3-OBJ-005", {"CreateBucket": create_then_refuse("CreateBucket"), "HeadBucket": (400, "InvalidRequest", None)}),
            ("S3-MPU-002", {"CreateMultipartUpload": create_then_refuse("CreateMultipartUpload"),
                            "ListMultipartUploads": refuse_after_the_create}),
        ):
            with self.subTest(scenario):
                self.in_new_directory()
                self.stub.requests.clear()
                self.stub.answers = answers
                _, result = self.core(scenario)
                self.assertNotIn(result["cleanup_outcome"], ("SUCCEEDED", "NOT_REQUIRED"))
                self.assertIn("STATE_UNKNOWN", [r["state"] for r in self.check_files()["resource_registry"]])
                self.stub.buckets.clear(), self.stub.uploads.clear()

    def test_object_wrongly_called_absent_keeps_its_bucket(self):
        def store_then_refuse(handler):
            if "//" in handler.path:
                self.stub.objects[tuple(unquote(handler.path).lstrip("/").split("/", 1))] = (b"", sent_metadata(handler))
            return self.refuse_double_slash(handler)

        self.stub.answers = {"PutObject": store_then_refuse, "HeadObject": self.refuse_double_slash}
        _, result = self.core("S3-OBJ-007")
        self.assertNotEqual(result["cleanup_outcome"], "SUCCEEDED")
        self.assertEqual(len(self.stub.buckets), 1)

    def test_object_that_cannot_be_checked_stays_unknown(self):
        """Only a refusal of the name itself says that the object is absent, not a missing permission or a fault."""
        for status, code in ((403, "AccessDenied"), (500, "InternalError")):
            def cannot_check(handler):
                if "//" in handler.path:
                    send(handler, status, error(code))
                    return "handled"

            with self.subTest(code):
                self.in_new_directory()
                self.stub.answers = {"PutObject": self.refuse_double_slash, "HeadObject": cannot_check,
                                     "DeleteBucket": (409, "BucketNotEmpty", None)}
                _, result = self.core("S3-OBJ-007")
                self.assertNotEqual(result["cleanup_outcome"], "SUCCEEDED")
                record = next(r for r in self.check_files()["resource_registry"] if "//" in r["name"])
                self.assertNotEqual(record["state"], "NOT_CREATED")
                self.stub.buckets.clear()

    def test_cancel_stops_before_deleting_several(self):
        engine, reached = self.engine(scenario_id="S3-OBJ-005"), []

        def steps(run):
            bucket, key = f"{run.registry.prefix}b", f"{run.registry.prefix}mine"
            run._create_bucket(bucket)
            scenarios._put(run, bucket, key, b"x", scenarios._labels(run))
            with patch.object(run, "_checkpoint", side_effect=RunCancelled):
                with self.assertRaises(RunCancelled):
                    run._delete_objects(bucket, [key])
            reached.append(key)

        with patch.object(engine, "scenario", replace(engine.scenario, steps=steps)):
            engine.run()
        self.assertEqual(len(reached), 1)
        self.assertNotIn("DeleteObjects", self.stub.operations())

    def test_command_for_a_listing_of_the_whole_bucket(self):
        record = {"operation": "ListMultipartUploads", "resource_reference": "avf-b"}
        self.assertEqual(_command(record), "aws s3api list-multipart-uploads --bucket avf-b")
        record["resource_reference"] = "avf-b/avf-k"
        self.assertTrue(_command(record).endswith("--prefix avf-k"))

    def test_known_difference_in_listing_uploads_is_cleaned_up(self):
        def exact(handler):
            if not any(upload["name"][1] == handler.query.get("prefix") for upload in self.stub.uploads.values()):
                send(handler, 200, b"<R><IsTruncated>false</IsTruncated></R>")
                return "handled"

        self.stub.answers = {"ListMultipartUploads": exact}
        _, result = self.core("S3-MPU-006")
        self.assertEqual((result["reason"], result["cleanup_outcome"]), ("assertion_failed", "SUCCEEDED"))
        self.assertEqual((self.stub.uploads, self.stub.buckets), ({}, {}))

    def test_links_are_not_recorded(self):
        self.core("S3-OBJ-012")
        sent = [headers for operation, headers in self.stub.requests if operation.startswith("Presigned")]
        self.assertEqual(len(sent), 7)
        self.assertFalse(any("Authorization" in headers for headers in sent))
        for path in (self.dir / RUN_ID).iterdir():
            self.assertNotRegex(path.read_text(), r"X-Amz-|[0-9a-f]{64}[^\"]*Expires", path.name)

    def test_link_answers_that_prove_nothing(self):
        for answer, reason in (((503, "SlowDown", None), "connectivity_failure"), ((500, "InternalError", None), "product_error"),
                               ((403, None, {"x-amz-request-id": None}), "connectivity_failure"),
                               ((302, None, {"Location": "https://example.invalid/"}), "connectivity_failure"),
                               ((200, None, {"x-amz-version-id": "v1"}), None)):
            with self.subTest(answer):
                self.in_new_directory()
                self.stub.answers = {"PresignedGetObject": answer}
                _, result = self.core("S3-OBJ-012")
                self.assertNotEqual(result["observed_test_outcome"], "PASS")
                self.assertEqual(result["assertions"], [])
                if reason:
                    self.assertEqual(result["reason"], reason)

    def test_refused_upload_link(self):
        for answer, reason in (((403, "AccessDenied", None), "authorization_failure"), ((400, "InvalidRequest", None), "product_error")):
            with self.subTest(reason):
                self.in_new_directory()
                self.stub.answers = {"PresignedPutObject": lambda handler, answer=answer: (
                    send(handler, answer[0], error(answer[1])) or "handled" if "uploaded" in handler.path else None)}
                _, result = self.core("S3-OBJ-012")
                self.assertEqual((result["reason"], result["cleanup_outcome"], self.stub.buckets), (reason, "SUCCEEDED", {}))
                record = next(r for r in self.check_files()["resource_registry"] if r["name"].endswith("uploaded.txt"))
                self.assertEqual(record["state"], "NOT_CREATED")

    def test_delete_of_several_needs_ownership(self):
        engine = self.engine(scenario_id="S3-OBJ-005")
        problems = []

        def steps(run):
            bucket, prefix = f"{run.registry.prefix}b", run.registry.prefix
            run._create_bucket(bucket)
            for key in ("mine", "taken"):
                scenarios._put(run, bucket, prefix + key, b"x", scenarios._labels(run))
            self.stub.objects[(bucket, f"{prefix}foreign")] = (b"keep", {})
            self.stub.objects[(bucket, f"{prefix}taken")] = (b"keep", {})
            for keys, missing in ((["foreign"], "none"), (["taken"], "none"), (["mine", "taken"], "none"), (["mine"], "foreign")):
                with self.assertRaises(OwnershipViolation):
                    run._delete_objects(bucket, [prefix + key for key in keys], prefix + missing)
                problems.append(keys)
            with self.assertRaises(OwnershipViolation):
                run._delete_objects(bucket, [f"{prefix}mine"], "avf-someone-else")
            bucket_id = run._owned_in_state("bucket", bucket, "CREATE_CONFIRMED")
            run.registry.set_state(bucket_id, "DELETE_INTENT")
            with self.assertRaises(OwnershipViolation):
                run._delete_objects(bucket, [f"{prefix}mine"], f"{prefix}none")
            problems.append("bucket")

        with patch.object(engine, "scenario", replace(engine.scenario, steps=steps)):
            engine.run()
        self.assertEqual(len(problems), 5)
        self.assertNotIn("DeleteObjects", self.stub.operations())

    def test_delete_of_several_in_a_versioned_bucket(self):
        def hide(handler):
            send(handler, 200, b"<R><Deleted><Key>avf-x</Key><DeleteMarker>true</DeleteMarker></Deleted></R>")
            self.stub.objects.clear()
            return "handled"

        self.stub.answers = {"DeleteObjects": hide}
        _, result = self.core("S3-OBJ-005")
        states = [r["state"] for r in self.check_files()["resource_registry"] if r["name"].endswith(("first.txt", "second.txt"))]
        self.assertNotIn("DELETE_CONFIRMED", states)

    def test_only_reviewed_scenarios_may_use_a_real_cluster(self):
        self.assertEqual({n for n, s in SCENARIOS.items() if s.on_real_cluster}, {"S3-BKT-PROBE-002", OBJECT_ID, *CORE, *MULTIPART, *EDGE, *TENANT, *VERSIONS,
                          "IAM-TEN-008", "IAM-TEN-010", "IAM-TEN-011", "IAM-TEN-006", "IAM-TEN-007", "IAM-TEN-012",
                          "REPL-BKT-001", "REPL-BKT-003", "REPL-BKT-006", "REPL-BKT-009", "REPL-BKT-010", "REPL-BKT-011", "REPL-BKT-012"})
        with self.assertRaises(RunConflict):
            new_engine(self.dir, scenario_id="S3-OBJ-002").run()  # nor in the in-process fake
        self.assertEqual(list(self.dir.iterdir()), [])

    def test_parity_needs_a_real_cluster_and_a_source(self):
        def parity(**changes):
            state = {"scenario_id": "S3-OBJ-002", "execution_target": "AISTOR", "observed_test_outcome": "PASS",
                     "reason": "scenario_assertions_passed", "run_status": "COMPLETED",
                     "evidence_status": "COMPLETE", **changes}
            return _parity(state)["aws_parity"]

        self.assertEqual(parity(), "SAME")
        self.assertEqual(parity(observed_test_outcome="FAIL", reason="assertion_failed"), "DIFFERENT")
        self.assertEqual(parity(observed_test_outcome="FAIL", reason="product_error"), "UNKNOWN")
        self.assertEqual(parity(observed_test_outcome="INCONCLUSIVE", reason="storage_full"), "UNKNOWN")
        self.assertEqual(parity(execution_target="LOCAL_STAND_IN"), "UNKNOWN")
        self.assertEqual(parity(scenario_id=OBJECT_ID), "UNKNOWN")
        self.assertEqual(parity(evidence_status="INCOMPLETE"), "UNKNOWN")
        self.assertEqual(parity(run_status="INTERRUPTED"), "UNKNOWN")

    def failed_checks(self, scenario, answers):
        self.stub.answers = answers
        _, result = self.core(scenario)
        self.check_files()
        return result, {a["name"] for a in result["assertions"] if not a["passed"]}

    def test_conditional_read_with_wrong_content_fails(self):
        def wrong(handler):
            if any(handler.headers.get(header) for header in ("If-Match", "If-None-Match")):
                send(handler, 200, b"WRONG", {"ETag": '"x"'})
                return "handled"

        _, failed = self.failed_checks("S3-OBJ-008", {"GetObject": wrong})
        self.assertIn("partial_reads_return_the_content", failed)
        self.assertTrue(failed & DATA_CHECKS)

    def test_difference_that_is_not_wrong_data(self):
        def ignore_range(handler):
            del handler.headers["Range"]

        def refuse_match(handler):
            if handler.headers.get("If-Match"):
                send(handler, 412, error("PreconditionFailed"))
                return "handled"

        for answer in (ignore_range, refuse_match):
            self.in_new_directory()
            _, failed = self.failed_checks("S3-OBJ-008", {"GetObject": answer})
            self.assertTrue(failed)
            self.assertFalse(failed & DATA_CHECKS)

    def test_stored_file_that_is_gone_is_lost_data(self):
        for scenario in ("S3-OBJ-002", "S3-OBJ-004", "S3-OBJ-008", "S3-MPU-001", "S3-MPU-003"):
            with self.subTest(scenario):
                self.in_new_directory()
                self.small_parts()
                result, failed = self.failed_checks(scenario, {"GetObject": (404, "NoSuchKey", None)})
                self.assertEqual((failed, result["reason"]), ({"stored_object_is_found"}, "assertion_failed"))

    def test_listing_that_is_split_or_miscounted(self):
        original = self.stub.listing

        def split(handler, bucket, after, version):  # allowed: a page may hold fewer keys than asked
            handler.query["max-keys"] = "1"
            original(handler, bucket, after, version)

        self.stub.listing = split
        self.assertEqual(self.failed_checks("S3-OBJ-006", {})[1], set())
        self.in_new_directory()

        def miscount(handler):
            keys = "".join(f"<Contents><Key>{key}</Key></Contents>" for _, key in sorted(self.stub.objects))
            send(handler, 200, f"<ListBucketResult><KeyCount>9</KeyCount>{keys}</ListBucketResult>".encode())
            return "handled"

        failed = self.failed_checks("S3-OBJ-006", {"ListObjectsV2": miscount})[1]
        self.assertIn("list_v2_reports_the_count", failed)
        self.assertNotIn("list_v2_is_complete_and_ordered", failed)

    def test_failed_check_is_not_hidden_by_a_later_error(self):
        def wrong(handler):
            send(handler, 200, b"WRONG", {"ETag": '"x"'})
            return "handled"

        def busy(handler):
            if self.stub.operations().count("HeadObject") == 1:
                send(handler, 503, error("SlowDown"))
                return "handled"

        result, _ = self.failed_checks("S3-OBJ-002", {"GetObject": wrong, "HeadObject": busy})
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("FAIL", "assertion_failed"))


class ChangeTests(CoreTestCase):
    def test_only_a_confirmed_resource_of_this_run_may_be_changed(self):
        engine, _ = self.core("S3-OBJ-002")  # finished, so its object is already deleted
        name = next(r["name"] for r in engine.registry.ordered_records() if r["resource_type"] == "object")
        for target in (name, "avf-other-bucket/avf-object"):
            with self.subTest(target), self.assertRaises(OwnershipViolation):
                engine._change("object", target, "PutObject", lambda: self.fail("the request was sent"))


    def test_unanswered_overwrite_that_lands_late_is_still_removed(self):
        late = []

        def lose(handler):
            if self.stub.operations().count("PutObject") == 2:
                late.append(tuple(handler.path.partition("?")[0].strip("/").split("/", 1)))
                return drop(handler)

        def land(handler):
            if late:
                self.stub.objects[late.pop()] = (b"late", {"x-amz-meta-avf-ownership-marker": engine.registry.marker})

        self.stub.answers = {"PutObject": lose, "DeleteBucket": land}
        engine = self.engine(scenario_id="S3-OBJ-002")
        result = engine.run()
        self.assertEqual((result["cleanup_outcome"], result["cleanup_errors"]), ("FAILED", ["BucketNotEmpty"]))
        states = {r["resource_type"]: r["state"] for r in self.check_files()["resource_registry"]}
        self.assertEqual(states["object"], "DELETE_INTENT")  # not called deleted
        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))
        states = {r["state"] for r in self.check_files()["resource_registry"]}
        self.assertEqual(states, {"DELETE_CONFIRMED"})

    def test_registry_of_an_earlier_version_is_read(self):
        engine, _ = self.core("S3-OBJ-002")
        path = self.dir / RUN_ID / "registry.json"
        document = json.loads(path.read_text())
        document.pop("content_sha256")
        document["resources"][1]["seen_unmarked_at_utc"] = "2026-12-26T00:00:00Z"  # renamed since
        path.write_text(json.dumps({**document, "content_sha256": content_sha256(document)}))
        engine.registry.load(engine.registry.marker)
        record = engine.registry.ordered_records()[1]
        self.assertEqual(record["seen_at_utc"], "2026-12-26T00:00:00Z")
        self.assertNotIn("seen_unmarked_at_utc", record)

    def test_nested_package_file_is_refused(self):
        path = self.dir / "manifest.json"
        path.write_text("[" * 200_000)
        with self.assertRaises(PackageError):
            _load(path, "manifest")

    def test_deleted_object_stays_open_while_its_bucket_is_unclear(self):
        def lose(handler):
            if self.stub.operations().count("PutObject") == 2:
                return drop(handler)

        def vanish(handler):
            if "DeleteObject" in self.stub.operations():
                self.stub.buckets.clear()

        self.stub.answers = {"PutObject": lose, "HeadBucket": vanish}
        _, result = self.core("S3-OBJ-002")
        self.assertEqual(result["cleanup_outcome"], "UNKNOWN")

    def test_cancelled_run_changes_nothing_more(self):
        engine = self.engine(scenario_id="S3-OBJ-002")
        original = engine._create

        def create(*arguments, **fields):
            created = original(*arguments, **fields)
            if arguments[0] == "object":
                engine.request_cancel()
            return created

        engine._create = create
        self.assertEqual(engine.run()["run_status"], "CANCELLED")
        self.assertEqual(self.stub.operations().count("PutObject"), 1)

    def test_cancel_during_a_policy_read(self):
        def cancel(handler):
            engine.request_cancel()

        for operation in ("ServerInfo", "PutBucketTagging"):  # just before each of the two reads
            with self.subTest(operation):
                self.in_new_directory()
                self.stub.answers = {operation: cancel}
                engine = self.engine(scenario_id="S3-OBJ-002")
                result = engine.run()
                self.assertEqual((result["run_status"], result.get("policies", [])[1:]), ("CANCELLED", []))

    def test_object_hidden_during_cleanup_is_remembered(self):
        def hide(handler):
            if "DeleteObject" not in self.stub.operations():
                return None  # the delete itself does not say that it only hid the object
            send(handler, 404, error("NoSuchKey"), {"x-amz-delete-marker": "true"})
            return "handled"

        self.stub.answers = {"HeadObject": hide}
        _, result = self.core("S3-OBJ-008")
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.stub.answers = {}
        self.stub.objects.clear()
        self.engine().reconcile_and_cleanup(0)
        objects = {r["state"] for r in self.check_files()["resource_registry"] if r["resource_type"] == "object"}
        self.assertEqual(objects, {"MISSING"})


class FaultTests(CoreTestCase):
    """One fault at every changing request, then recovery."""

    def sweep(self, scenario, faults=(ResponseLost, PermissionDenied, StorageFull, SimulatedInterruption)):
        self.small_parts()
        for name, value in (("NAMES", scenarios.NAMES[-3:]), ("LINK_WAIT", 0)):  # to keep this quick
            patcher = patch.object(scenarios, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        foreign = {("someone-elses-bucket", "file"): (b"keep", {})}

        def attempt(fault, at):
            self.in_new_directory()
            self.stub.buckets, self.stub.objects = {"someone-elses-bucket": {}}, dict(foreign)
            self.stub.uploads = {}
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

            original_link = adapter.use_link

            def link_with_fault(method, *arguments, **parameters):
                if method == "PUT":
                    calls.append("presigned_put")
                    if len(calls) == at:
                        if fault not in (PermissionDenied, StorageFull):
                            original_link(method, *arguments, **parameters)
                        raise fault("injected")
                return original_link(method, *arguments, **parameters)

            adapter._send, adapter.use_link = send_with_fault, link_with_fault
            engine = self.engine(adapter, scenario_id=scenario)
            try:
                result = engine.run()
            except SimulatedInterruption:
                result = None
            return engine, result, calls

        _, result, calls = attempt(None, 0)
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
        for at, operation in enumerate(calls, start=1):
            for fault in faults:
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
                    left |= {"/".join(upload["name"]) for upload in self.stub.uploads.values()}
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

    def test_delete_many(self):
        self.sweep("S3-OBJ-005")

    def test_names(self):
        self.sweep("S3-OBJ-007")

    def test_conditional_writes(self):
        self.sweep("S3-OBJ-009")

    def test_checksums(self):
        self.sweep("S3-OBJ-011")

    def test_links(self):
        self.sweep("S3-OBJ-012")

    def test_multipart_copy(self):
        self.sweep("S3-MPU-004")

    def test_upload_listing(self):
        self.sweep("S3-MPU-006")

    def test_multipart(self):
        self.sweep("S3-MPU-001")

    def test_multipart_abort(self):
        self.sweep("S3-MPU-002")

    def test_multipart_replace(self):
        self.sweep("S3-MPU-003")

    def test_multipart_refused_with_lost_replies(self):
        self.sweep("S3-MPU-005", (ResponseLost,))

    def test_multipart_refused_with_denials(self):
        self.sweep("S3-MPU-005", (PermissionDenied,))

    def test_multipart_refused_with_full_storage(self):
        self.sweep("S3-MPU-005", (StorageFull,))

    def test_multipart_refused_with_interruptions(self):
        self.sweep("S3-MPU-005", (SimulatedInterruption,))


class UploadTests(CoreTestCase):
    """What could leave an unfinished upload behind, where no object listing shows it."""

    def setUp(self):
        super().setUp()
        self.small_parts()

    def states(self):
        return {r["resource_type"]: r["state"] for r in self.check_files()["resource_registry"]}

    def test_upload_whose_id_was_lost_is_found_and_aborted(self):
        def start_then_drop(handler):
            bucket, key = handler.path.partition("?")[0].strip("/").split("/", 1)
            self.stub.uploads["lost"] = {"name": (bucket, key), "metadata": {}, "parts": {}}
            return drop(handler)

        self.stub.answers = {"CreateMultipartUpload": start_then_drop}
        _, result = self.core("S3-MPU-001")
        self.assertEqual((result["reason"], result["cleanup_outcome"]), ("connectivity_failure", "SUCCEEDED"))
        self.assertEqual((self.stub.uploads, self.stub.buckets), ({}, {}))

    def hide_uploads(self, after):
        """Uploads are no longer listed once this operation was sent."""
        def answer(handler):
            if after in self.stub.operations():
                send(handler, 200, b"<R><IsTruncated>false</IsTruncated></R>")
                return "handled"
        return answer

    def test_refused_uploads_that_are_not_listed_are_not_called_deleted(self):
        self.stub.answers = {"ListMultipartUploads": self.hide_uploads("ListObjectsV2")}
        _, result = self.core("S3-MPU-005")
        self.assertEqual((result["cleanup_outcome"], self.states()["upload"]), ("UNKNOWN", "MISSING"))
        self.assertNotIn("DeleteBucket", self.stub.operations())  # or nobody could find them any more
        self.assertFalse(self.check_files()["clean_pass"])
        self.stub.answers = {}
        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertEqual((self.stub.uploads, self.stub.buckets), ({}, {}))

    def test_cleanup_aborts_every_upload_it_has_seen(self):
        def start_twice(handler):
            bucket, key = handler.path.partition("?")[0].strip("/").split("/", 1)
            self.stub.uploads["extra"] = {"name": (bucket, key), "metadata": {}, "parts": {}}

        self.stub.answers = {"CreateMultipartUpload": start_twice, "UploadPart": (403, "AccessDenied", None)}
        _, result = self.core("S3-MPU-001")
        self.assertEqual((result["cleanup_outcome"], self.stub.uploads), ("SUCCEEDED", {}))
        operations = self.stub.operations()
        self.assertEqual(operations.count("AbortMultipartUpload"), 2)
        self.assertEqual(operations.count("ListMultipartUploads"), 3)  # before, seen, gone: none in between

    def test_bucket_waits_for_an_upload_that_may_still_appear(self):
        for blocks in (False, True):
            with self.subTest(uploads_block_delete=blocks):
                self.in_new_directory()
                self.stub.uploads_block_delete = blocks
                names = []

                def lose(handler):
                    names.append(tuple(handler.path.partition("?")[0].strip("/").split("/", 1)))
                    return drop(handler)

                self.stub.answers = {"CreateMultipartUpload": lose}
                _, result = self.core("S3-MPU-001")
                self.assertEqual((result["cleanup_outcome"], self.states()["upload"]), ("UNKNOWN", "STATE_UNKNOWN"))
                self.stub.uploads["late"] = {"name": names[0], "metadata": {}, "parts": {}}
                self.assertEqual(self.engine().reconcile_and_cleanup(), ("SUCCEEDED", []))
                self.assertEqual((self.stub.uploads, self.stub.buckets), ({}, {}))

    def test_unanswered_part_keeps_the_upload_open_for_the_settle_period(self):
        for scenario, wanted in (("S3-MPU-001", 1), ("S3-MPU-002", 2)):  # the second is sent after the abort
            with self.subTest(scenario):
                self.in_new_directory()
                self.stub.requests.clear()
                self.stub.answers = {"UploadPart": lambda handler, wanted=wanted: (
                    drop(handler) if self.stub.operations().count("UploadPart") == wanted else None)}
                _, result = self.core(scenario)
                self.assertEqual((result["cleanup_outcome"], self.states()["upload"]), ("UNKNOWN", "DELETE_INTENT"))
                self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
                self.assertEqual((self.stub.uploads, self.stub.buckets), ({}, {}))

    def test_server_faults_are_not_differences(self):
        def inside_success(handler):
            send(handler, 200, error("XMinioStorageFull"))
            return "handled"

        for answer, reason in (((500, "InternalError", None), "product_error"), ((403, "AccessDenied", None), "authorization_failure"),
                               (inside_success, "storage_full")):
            with self.subTest(reason):
                self.in_new_directory()
                self.stub.answers = {"CompleteMultipartUpload": answer}
                _, result = self.core("S3-MPU-005")
                self.assertEqual((result["reason"], result["assertions"]), (reason, []))

    def test_abort_without_an_answer_after_a_lost_completion(self):
        """The upload is gone because this run aborted it, so its bucket can go too."""
        def aborted_then_drop(handler):
            self.stub.uploads.clear()
            return drop(handler)

        self.stub.answers = {"CompleteMultipartUpload": drop, "AbortMultipartUpload": aborted_then_drop}
        _, result = self.core("S3-MPU-001")
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.stub.answers = {}
        self.assertEqual(self.engine().reconcile_and_cleanup(3600)[0], "UNKNOWN")  # the completion could still arrive
        self.assertNotIn("DeleteBucket", self.stub.operations())
        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertEqual((self.states()["upload"], self.stub.buckets), ("DELETE_CONFIRMED", {}))

    def test_unanswered_completion_is_not_called_deleted(self):
        for scenario, answer in (("S3-MPU-001", (500, "InternalError", None)), ("S3-MPU-003", drop)):
            with self.subTest(scenario):
                self.in_new_directory()
                self.stub.requests.clear()
                self.stub.answers = {"CompleteMultipartUpload": answer,
                                     "ListMultipartUploads": self.hide_uploads("CompleteMultipartUpload")}
                _, result = self.core(scenario)
                self.assertEqual((result["cleanup_outcome"], self.states()["upload"]), ("UNKNOWN", "DELETE_INTENT"))
                self.assertEqual(self.engine().reconcile_and_cleanup(0)[0], "UNKNOWN")  # waiting proves nothing
                self.assertEqual(self.states()["upload"], "MISSING")
                self.assertNotIn("DeleteBucket", self.stub.operations())
                self.stub.answers = {}
                self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
                self.assertEqual((self.stub.uploads, self.stub.buckets), ({}, {}))

    def test_completion_that_worked_without_an_answer_is_cleaned_up(self):
        def complete_then_drop(handler):
            bucket, key = handler.path.partition("?")[0].strip("/").split("/", 1)
            upload = self.stub.uploads.pop(handler.query["uploadId"])
            self.stub.objects[(bucket, key)] = (b"done", upload["metadata"])
            return drop(handler)

        self.stub.answers = {"CompleteMultipartUpload": complete_then_drop}
        _, result = self.core("S3-MPU-001")
        self.assertEqual((result["cleanup_outcome"], self.states()["upload"]), ("SUCCEEDED", "DELETE_CONFIRMED"))
        self.assertEqual((self.stub.uploads, self.stub.objects, self.stub.buckets), ({}, {}, {}))

    def test_answered_completion_no_longer_counts_as_unanswered(self):
        for answer in (None, (400, "InvalidPart", None)):
            with self.subTest(answer):
                self.in_new_directory()
                self.stub.answers = {"CompleteMultipartUpload": answer} if answer else {}
                self.core("S3-MPU-001")
                records = json.loads((self.dir / RUN_ID / "run.json").read_text())["resource_registry"]
                self.assertFalse([r for r in records if "completion_unanswered_utc" in r])

    def test_only_a_confirmed_upload_can_be_completed(self):
        engine, _ = self.core("S3-MPU-001")
        name = next(r["name"] for r in engine.registry.ordered_records() if r["resource_type"] == "upload")
        for target in (name, "avf-other/avf-other"):
            with self.assertRaises(OwnershipViolation):
                engine._complete_upload(target, lambda: self.fail("the request was sent"))

    def test_small_object_limit_stops_the_large_scenarios(self):
        with patch.dict(LIMITS, max_object_size_bytes=1024 * 1024):
            for scenario in ("S3-MPU-001", "S3-MPU-003", "S3-MPU-005"):
                with self.subTest(scenario):
                    self.in_new_directory()
                    _, result = self.core(scenario)
                    self.assertEqual(result["observed_test_outcome"], "SKIPPED")
        self.assertNotIn("CreateBucket", self.stub.operations())

    def test_nothing_starts_if_uploads_cannot_be_listed(self):
        self.stub.answers = {"ListMultipartUploads": (403, "AccessDenied", None)}
        _, result = self.core("S3-MPU-001")
        self.assertEqual((result["reason"], result["cleanup_outcome"]), ("authorization_failure", "SUCCEEDED"))
        self.assertNotIn("CreateMultipartUpload", self.stub.operations())

    def test_abort_that_does_nothing_is_noticed(self):
        def pretend(handler):
            send(handler, 204)
            return "handled"

        self.stub.answers = {"AbortMultipartUpload": pretend}
        _, result = self.core("S3-MPU-002")
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertEqual(self.states()["upload"], "CLEANUP_FAILED")
        self.stub.answers = {}
        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertEqual(self.stub.uploads, {})

    def test_upload_in_a_bucket_that_is_no_longer_ours_is_left(self):
        def take_over(handler):
            self.stub.buckets = {name: {} for name in self.stub.buckets}
            return drop(handler)

        self.stub.answers = {"UploadPart": take_over}
        _, result = self.core("S3-MPU-001")
        self.assertEqual(result["cleanup_outcome"], "FAILED")
        self.assertNotIn("AbortMultipartUpload", self.stub.operations())
        self.assertEqual(len(self.stub.uploads), 1)

    def test_completion_that_lands_late_is_still_removed(self):
        late = []

        def lose(handler):
            late.append(tuple(handler.path.partition("?")[0].strip("/").split("/", 1)))
            return drop(handler)

        def land(handler):
            if late:
                self.stub.objects[late.pop()] = (b"late", {"x-amz-meta-avf-ownership-marker": engine.registry.marker})

        self.stub.answers = {"CompleteMultipartUpload": lose, "DeleteBucket": land}
        engine = self.engine(scenario_id="S3-MPU-001")
        self.assertEqual(engine.run()["cleanup_errors"], ["BucketNotEmpty"])
        self.assertEqual(self.engine().reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))

    def test_upload_ids_are_not_recorded(self):
        self.core("S3-MPU-003")
        for path in (self.dir / RUN_ID).iterdir():
            self.assertNotRegex(path.read_text(), r"upload-\d", path.name)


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

    def test_report_escapes_names(self):
        report = {"attached_to": "bucket", "name": "<i>", "status": "NONE", "detail": None, "document": None}
        self.assertIn("&lt;i&gt;", _policies([report]))
        command = _command({"operation": "GetObject", "resource_reference": "b/x; y"})
        self.assertIn("'x; y'", command)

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
        deep = json.loads("[" * 30 + "]" * 30)
        for policy in ("text", [1], "[" * 100_000, {"Sid": "x" * 30_000}, {"a": deep}, {"a": float("nan")}, None):
            with self.subTest(str(policy)[:10]):
                self.in_new_directory()
                self.stub.user_policy = self.stub.bucket_policy = policy or "null"
                for read in self.policies()[:2]:
                    self.assertEqual((read["status"], read["document"]), ("NOT_READABLE", None))


del EngineTests, CoreTestCase


if __name__ == "__main__":
    unittest.main()
