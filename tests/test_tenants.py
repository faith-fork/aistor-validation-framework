"""Tenant isolation against the local stand-in, which enforces the policies. Nothing here is evidence about AIStor."""

import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from aistor_validation import cli
from aistor_validation.compare import CHANGES
from aistor_validation.config import TENANT_USERS, ProfileError, validate_profile
from aistor_validation.credentials import Credentials
from aistor_validation.registry import OwnershipViolation
from aistor_validation.scenarios import ISOLATION_CHECKS, PROBE_ID, SCENARIOS
from tests import test_real_target, test_suite
from tests.s3_stub import error, send
from tests.test_fake_execution import ROOT, read_json
from tests.test_s3_adapter import CREDENTIALS, drop
from tests.test_s3_engine import LIMITS, PROFILE, EngineTests


TENANT_TESTS = ("IAM-TEN-002", "IAM-TEN-003", "IAM-TEN-004", "IAM-TEN-005", "IAM-TEN-009")
SECRETS = {name: f"synthetic-{name}-secret" for name in TENANT_USERS}
A, B, READER, KEEPER = "avf-tenant-a", "avf-tenant-b", "avf-tenant-a-reader", "avf-tenant-a-keeper"


class TenantTestCase(EngineTests):
    """Reuses the helpers of EngineTests, not its tests."""

    def setUp(self):
        super().setUp()
        limits = patch.dict(LIMITS, max_object_size_bytes=6 * 1024 * 1024)
        limits.start()
        self.addCleanup(limits.stop)
        for name, secret in SECRETS.items():
            self.stub.users[f"avf-{name}"] = (secret, read_json(ROOT / f"examples/tenant-policies/avf-{name}.json"))

    def tenants(self):
        return {name: self.adapter(credentials=Credentials(f"avf-{name}", secret)) for name, secret in SECRETS.items()}

    def tenant_engine(self, scenario, **options):
        secrets = (*CREDENTIALS.secret_values(), *SECRETS.values())
        return self.engine(scenario_id=scenario, **{"tenants": self.tenants(), "known_secrets": secrets, **options})

    def in_new_directory(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)

    def apply(self, handler, operation):
        """The server does what was asked, but the answer never arrives."""
        bucket, _, key = unquote(handler.path.partition("?")[0]).lstrip("/").partition("/")
        if operation in ("PutObject", "UploadPart"):  # the body was already read, so any content will do
            marker = {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta-")}
            if operation == "PutObject":
                self.stub.objects[bucket, key] = (b"x", marker)
        elif operation == "DeleteObject":
            self.stub.objects.pop((bucket, key), None)
        elif operation == "CopyObject":
            self.stub.objects[bucket, key] = (b"x", {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta-")})
        return drop(handler)

    def run_test(self, scenario):
        self.in_new_directory()
        self.stub.requests.clear()
        result = self.tenant_engine(scenario).run()
        return result, self.check_files()

    def failed(self, scenario):
        """The checks that fail, with what was observed. Whatever happens, nothing may be left behind."""
        result, _ = self.run_test(scenario)
        self.assertEqual(result["cleanup_outcome"], "SUCCEEDED", result["cleanup_errors"])
        self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))
        return {a["name"]: a["observed"] for a in result["assertions"] if not a["passed"]}


for _name in [name for name in dir(EngineTests) if name.startswith("test_")]:
    setattr(TenantTestCase, _name, None)


class IsolationTests(TenantTestCase):
    def test_each_passes_and_leaves_nothing(self):
        for scenario in TENANT_TESTS:
            with self.subTest(scenario):
                result, report = self.run_test(scenario)
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"),
                                 [a for a in result["assertions"] if not a["passed"]] or result["reason"])
                self.assertTrue(report["clean_pass"])
                self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))
                used = {e["operation"] for e in report["evidence"]} - {
                    "Assertion", "InspectBucket", "InspectObject", "InspectUpload", "ReadUserPolicy", "GetBucketPolicy", "ReadServerInfo"}
                self.assertEqual(used, set(SCENARIOS[scenario].operations) - {"GetBucketPolicy"})
                senders = {e.get("user") for e in report["evidence"]}
                self.assertEqual(senders, {None, *SCENARIOS[scenario].users})
                attached = [p["name"] for p in report["run"]["policies"] if p["attached_to"] == "user"]
                self.assertEqual(attached, ["test user", *(f"avf-{user}" for user in SCENARIOS[scenario].users)])
                self.assertFalse(SCENARIOS[scenario].on_real_cluster)  # needs a review and the owner's approval

    def test_confusing_names(self):
        self.stub.resolves_paths = True
        self.assertIn("the file of the other tenant", self.failed("IAM-TEN-004")["path_tricks_reach_nothing"])
        self.stub.resolves_paths = False
        policy = self.stub.users["avf-tenant-a"][1]
        text = json.dumps(policy)
        for pattern, check in (("avf-tenant-a*", "similar_tenant_name_is_refused"), ("*avf-tenant-a-*", "own_bucket_name_as_folder_is_refused")):
            with self.subTest(pattern):
                wide = json.loads(text.replace("avf-tenant-a-*", pattern))
                self.stub.users["avf-tenant-a"] = (SECRETS["tenant-a"], wide)
                self.assertEqual(set(self.failed("IAM-TEN-004")), {check})

    def test_a_refusal_that_proves_nothing(self):
        """Neither a broken request nor a broken credential may look like isolation."""
        self.stub.answers["UploadPartCopy"] = (403, "AccessDenied", None)
        failed = self.failed("IAM-TEN-003")
        self.assertEqual(failed, {"same_requests_work_for_the_owner": "UploadPartCopy: refused"})
        self.stub.answers = {}

        def deny(handler):
            if handler.headers.get("Authorization", "").find("avf-tenant-b/") > 0:
                return send(handler, 403, error(code)) or "handled"

        for code, outcome in (("SignatureDoesNotMatch", "INCONCLUSIVE"), ("InvalidAccessKeyId", "INCONCLUSIVE")):
            self.stub.answers = {"GetObject": deny}
            result, _ = self.run_test("IAM-TEN-003")
            self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), (outcome, "SUCCEEDED"))
        code = "AccessDenied"
        self.assertEqual(set(self.failed("IAM-TEN-003")) & {"other_tenant_can_use_its_own_bucket"}, {"other_tenant_can_use_its_own_bucket"})

    def test_not_found_is_not_a_refusal(self):
        self.stub.holes = {(B, "GetObject")}

        def missing(handler):
            if "avf-tenant-b/" in handler.headers.get("Authorization", "") and "kept" in handler.path:
                return send(handler, 404, error("NoSuchKey")) or "handled"

        self.stub.answers["GetObject"] = missing
        self.assertIn("GetObject: NoSuchKey", self.failed("IAM-TEN-003")["other_tenant_cannot_read"])

    def test_what_was_seen_survives_a_lost_answer(self):
        self.stub.holes = {(B, "GetObject")}

        def lose(handler):
            if "avf-tenant-b/" in handler.headers.get("Authorization", "") and "kept" in handler.path:
                return drop(handler)

        self.stub.answers["GetObjectTagging"] = lose
        result, _ = self.run_test("IAM-TEN-003")
        failed = [a["name"] for a in result["assertions"] if not a["passed"]]
        self.assertEqual((result["observed_test_outcome"], failed), ("FAIL", ["other_tenant_cannot_read"]))
        self.assertEqual((result["cleanup_outcome"], self.stub.buckets), ("SUCCEEDED", {}))

    def test_tenants_never_clean_up(self):
        _, report = self.run_test("IAM-TEN-003")
        for record in report["evidence"]:
            if record["operation"].startswith("Inspect") or record.get("cleanup"):
                self.assertNotIn("user", record)


READING, UPLOADS, CHANGING = "other_tenant_cannot_read", "other_tenant_cannot_touch_uploads", "other_tenant_cannot_change"
OWN, OTHER = "tenant_cannot_change_its_bucket_settings", "other_tenant_cannot_reach_bucket_settings"
STRICT, DENY = "reader_cannot_change", "explicit_deny_stops_deletes"
UNCHANGED = {"IAM-TEN-003": "other_tenant_changed_nothing", "IAM-TEN-005": "restricted_users_changed_nothing",
             "IAM-TEN-009": "bucket_settings_are_unchanged"}
# If the server lets this through: which check notices, what it says, and whether something really changed.
HOLES = [
    *(("IAM-TEN-003", B, operation, check, "worked", changed) for operation, check, changed in (
        ("ListObjectsV2", READING, False), ("GetObject", READING, False), ("HeadObject", READING, False),
        ("PresignedGetObject", READING, False), ("GetObjectTagging", READING, False), ("CopyObject", READING, True),
        ("UploadPartCopy", READING, False), ("ListMultipartUploads", UPLOADS, False), ("ListParts", UPLOADS, False),
        ("CreateMultipartUpload", UPLOADS, False), ("UploadPart", UPLOADS, True), ("CompleteMultipartUpload", UPLOADS, True),
        ("AbortMultipartUpload", UPLOADS, True), ("PutObject", CHANGING, True), ("PutObjectTagging", CHANGING, True),
        ("DeleteObjectTagging", CHANGING, True), ("DeleteObject", CHANGING, True), ("DeleteObjects", CHANGING, True))),
    *(("IAM-TEN-005", READER, operation, STRICT, "worked", changed) for operation, changed in (
        ("PutObject", True), ("CopyObject", True), ("CreateMultipartUpload", False), ("PutObjectTagging", True),
        ("DeleteObjectTagging", True), ("DeleteObject", True))),
    *(("IAM-TEN-005", KEEPER, operation, DENY, "worked", True) for operation in ("DeleteObject", "DeleteObjects")),
    *(("IAM-TEN-009", user, operation, check, "worked", changed) for user, check in ((A, OWN), (B, OTHER)) for operation, changed in (
        ("PutBucketPolicy", True), ("DeleteBucketPolicy", False), ("GetBucketPolicy", False), ("PutBucketTagging", True),
        ("GetBucketTagging", False), ("CreateBucket", False), ("ServerInfo", False))),
    ("IAM-TEN-009", B, "DeleteBucket", "tenants_cannot_delete_a_bucket", "BucketNotEmpty", False),
    ("IAM-TEN-009", B, "ListBuckets", "other_bucket_names_are_hidden", "shown", False),
]


class HoleTests(TenantTestCase):
    """Every kind of broken isolation is found, and even then nothing is left behind."""


def _hole(scenario, user, operation, check, observed, changed):
    def test(self):
        self.stub.holes = {(user, operation)}
        failed = self.failed(scenario)
        self.assertIn(observed, failed[check])
        self.assertEqual(set(failed), {
            check, *({UNCHANGED[scenario]} if changed else ()), *({CHANGING} if (scenario, operation) == ("IAM-TEN-003", "CopyObject") else ())})
    return test


def _lost(operation):
    def test(self):
        """The answer to a tenant's change is lost, before or after it took effect."""
        for applied in (False, True):
            self.stub.answers = {operation: lambda h: (
                self.apply(h, operation) if applied else drop(h)) if "avf-tenant-" in h.headers.get("Authorization", "") else None}
            result, _ = self.run_test("IAM-TEN-003")
            self.assertEqual(result["observed_test_outcome"], "INCONCLUSIVE")
            self.assertIn(result["cleanup_outcome"], ("SUCCEEDED", "UNKNOWN"))
            self.assertEqual((self.stub.objects, self.stub.uploads), ({}, {}))
            self.stub.buckets.clear()
    return test


for _case in HOLES:
    setattr(HoleTests, "test_" + "_".join(_case[:3]).lower().replace("-", "_"), _hole(*_case))
for _name in ("PutObject", "CopyObject", "DeleteObject", "UploadPart", "PutObjectTagging"):
    setattr(HoleTests, f"test_lost_answer_to_{_name.lower()}", _lost(_name))


class PreparationTests(TenantTestCase):
    def test_missing_users_skip_the_test(self):
        for tenants in ({}, {"tenant-a": self.tenants()["tenant-a"]}):
            self.in_new_directory()
            result = self.tenant_engine("IAM-TEN-003", tenants=tenants).run()
            self.assertEqual((result["observed_test_outcome"], result["reason"]), ("SKIPPED", "tenant_users_not_in_profile"))
        self.assertNotIn("CreateBucket", self.stub.operations())

    def test_wrong_credentials_stop_before_any_write(self):
        everything = {"Statement": [{"Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": ["*"]}]}
        swapped = {**self.tenants(), "tenant-b": self.tenants()["tenant-a"]}
        broad = {**self.stub.users, B: (SECRETS["tenant-b"], everything)}
        for tenants, users in ((swapped, self.stub.users), (self.tenants(), broad)):
            self.in_new_directory()
            self.stub.users = users
            self.stub.answers["ScopeCheck"] = lambda h: send(h, 404) or "handled" if "avf-tenant-b/" in h.headers["Authorization"] else None
            result = self.tenant_engine("IAM-TEN-003", tenants=tenants).run()
            self.assertEqual((result["run_status"], result["reason"]), ("ABORTED", "tenant_credential_not_as_expected"))
        self.stub.answers = {"HeadBucket": (503, "SlowDown", None)}
        self.in_new_directory()
        self.assertEqual(self.tenant_engine("IAM-TEN-003").run()["reason"], "target_check_failed")
        self.assertNotIn("CreateBucket", self.stub.operations())

    def test_secrets_of_tenants_must_be_known(self):
        with self.assertRaises(ValueError):
            self.tenant_engine("IAM-TEN-003", known_secrets=CREDENTIALS.secret_values())

    def test_only_known_tenants_may_own_a_bucket(self):
        engine = self.tenant_engine("IAM-TEN-002")
        engine.registry.path.parent.mkdir()
        engine.registry.initialize("f" * 32)
        run = engine.registry.prefix.removeprefix("avf-")
        fields = {"cluster_alias": "a", "cluster_identity": "b", "scenario_id": "c", "resource_type": "bucket", "created_at_utc": "d"}
        engine.registry.register_intent(name=f"avf-tenant-b-{run}files", **fields)
        for name in (f"avf-tenant-c-{run}files", "avf-tenant-b-files", f"avf-tenant-b-x-{run}files", f"tenant-b-{run}files"):
            with self.assertRaises(OwnershipViolation):
                engine.registry.register_intent(name=name, **fields)
        with self.assertRaises(OwnershipViolation):
            engine.registry.tenant_prefix("tenant-c")
        longest = engine.registry.tenant_prefix("tenant-ab").replace(run, f"{'r' * 20}-{'f' * 16}-") + "files"
        self.assertLessEqual(len(longest), 63)

    def test_profile_names_all_users_or_none(self):
        profile = copy.deepcopy(PROFILE)
        cluster = profile["environment"]["clusters"][0]
        profile["environment"]["clusters"] = [cluster]
        profile["environment"].pop("environment_disposition", None)
        cluster.pop("disposable_attestation", None)
        profile["test_identity_alias"] = "secretref://runner"
        cluster.update(endpoint="https://storage.example", credentials={"tenant": "secretref://runner"})
        good = {name: f"secretref://{name}" for name in TENANT_USERS}
        cluster["tenant_users"] = good
        validate_profile(profile)
        for bad in ({}, {"tenant-a": "secretref://a"}, {**good, "admin": "secretref://x"}, {**good, "tenant-a": good["tenant-b"]},
                    {**good, "tenant-a": "secretref://runner"}, {**good, "tenant-a": "fake://a"}, {**good, "tenant-a": "password"}, None):
            cluster["tenant_users"] = bad
            with self.assertRaises(ProfileError, msg=bad):
                validate_profile(profile)
        del cluster["endpoint"]
        cluster["tenant_users"] = good
        cluster["credentials"] = {"tenant": "fake://runner"}
        other = {**copy.deepcopy(cluster), "alias": "other", "expected_identity": "other"}
        del other["tenant_users"]
        profile["environment"]["clusters"] = [other, cluster]
        with self.assertRaisesRegex(ProfileError, "needs an endpoint"):
            validate_profile(profile)

    def test_isolation_checks(self):
        names = {check.name for scenario in TENANT_TESTS for check in SCENARIOS[scenario].checks}
        self.assertLessEqual(ISOLATION_CHECKS, names)
        self.assertEqual(names - ISOLATION_CHECKS, {
            "tenant_can_use_its_own_bucket", "tenant_reads_back_its_own_content", "same_requests_work_for_the_owner",
            "other_tenant_can_use_its_own_bucket", "reader_can_read", "explicit_deny_leaves_other_rights",
            "both_tenants_can_use_their_own_bucket", "other_bucket_names_are_hidden"})
        self.assertEqual(CHANGES["ISOLATION_FAILURE"][1], "BLOCKED")


class CommandTests(test_real_target.RealTargetTestCase):
    """The command line with credential files, against the https stand-in."""

    def setUp(self):
        super().setUp()
        for name, secret in SECRETS.items():
            self.write(name, f"avf-{name}", secret)
            self.stub.users[f"avf-{name}"] = (secret, read_json(ROOT / f"examples/tenant-policies/avf-{name}.json"))
        self.profile = self.make_profile(cluster={"tenant_users": {name: f"secretref://{name}" for name in TENANT_USERS}},
                                         limits=test_suite.LIMITS)

    def write(self, name, access_key, secret_key):
        path = self.secrets / f"{name}.json"
        path.write_text(json.dumps({"access_key": access_key, "secret_key": secret_key}))
        path.chmod(0o600)

    def allowed(self, scenario):
        """As if the owner had approved it."""
        return patch.dict(SCENARIOS, {scenario: replace(SCENARIOS[scenario], on_real_cluster=True)})

    def test_not_allowed_on_a_real_cluster_yet(self):
        self.assertEqual(self.cli("run", run_id="probe")[0], 0)
        self.stub.requests.clear()
        for number, scenario in enumerate(TENANT_TESTS):
            self.assertEqual(self.cli("run", "--scenario", scenario, "--probe-run", "probe", run_id=f"n{number}")[0], 2)
        self.assertEqual(self.stub.requests, [])

    def test_end_to_end_hides_every_secret(self):
        self.assertEqual(self.cli("run", run_id="probe")[0], 0)
        code = "".join(SECRETS.values())

        def leak(handler):
            if "avf-tenant-b/" in handler.headers.get("Authorization", "") and "kept" in handler.path:
                return send(handler, 400, error("X")[:-8] + code.encode()) or "handled"

        def policy(handler):
            info = {"Policy": {"Statement": list(SECRETS.values())}}
            return send(handler, 200, json.dumps(info).encode()) or "handled"

        self.stub.answers = {"HeadObject": leak, "AccountInfo": policy}
        with self.allowed("IAM-TEN-003"):
            self.cli("run", "--scenario", "IAM-TEN-003", "--probe-run", "probe")
            report = self.report()
        self.assertEqual({r["state"] for r in report["resource_registry"]}, {"DELETE_CONFIRMED", "NOT_CREATED"})
        self.assertIn("[REDACTED]", json.dumps(report["run"]["policies"]))
        for path in (self.output / "r1").iterdir():
            for secret in SECRETS.values():
                self.assertNotIn(secret, path.read_text(), path.name)

    def test_in_run_all(self):
        few = [PROBE_ID, "IAM-TEN-004"]
        with self.allowed("IAM-TEN-004"), patch("aistor_validation.suite.scenarios_to_run", side_effect=lambda simulated: list(few)):
            for number, outcome in enumerate(("PASS", "SKIPPED")):
                path = self.dir / "profile.json"
                path.write_text(json.dumps(self.profile))
                out = io.StringIO()
                with redirect_stdout(out), redirect_stderr(io.StringIO()):
                    code = cli.main(["run-all", "--profile", str(path), "--output-dir", str(self.output), "--summary-id", f"s{number}",
                                     "--real-cluster", "lab-a"])
                summary = read_json(self.output / f"s{number}/summary.json")
                self.assertEqual([run["observed_test_outcome"] for run in summary["runs"]], ["PASS", outcome])
                self.assertEqual(code, 0 if outcome == "PASS" else 1)
                self.profile = self.make_profile(limits=test_suite.LIMITS)  # names no tenant users

    def test_each_user_needs_its_own_credential(self):
        good = ("avf-tenant-b", SECRETS["tenant-b"])
        for access_key, secret_key in (("avf-tenant-a", good[1]), (good[0], SECRETS["tenant-a"]), ("avf-runner", good[1]),
                                       (good[0], test_real_target.SECRET)):
            self.write("tenant-b", access_key, secret_key)
            code, output = self.cli("check-target")
            self.assertEqual((code, output["error"]), (2, "run_refused"))
        self.assertEqual(self.stub.requests, [])
        self.write("tenant-b", *good)
        self.assertEqual(self.cli("check-target")[0], 0)


setUpModule, tearDownModule = test_real_target.setUpModule, test_real_target.tearDownModule
del EngineTests, TenantTestCase  # so that this file does not repeat other tests


if __name__ == "__main__":
    unittest.main()
