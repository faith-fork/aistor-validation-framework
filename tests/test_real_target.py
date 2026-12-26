"""The path to a real cluster, exercised against an https server on this machine. Not evidence about AIStor."""

import copy
import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from aistor_validation import cli, credentials, runner
from aistor_validation.config import ProfileError, profile_content_sha256, validate_profile
from aistor_validation.credentials import CredentialError, load_credentials
from aistor_validation.engine import PROBE_ID, RunConflict
from aistor_validation.errors import PermissionDenied, RequestNotSent, RequestTimeout
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.s3_adapter import CredentialNotLimited, S3Adapter, ServiceBusy, UnexpectedAnswer
from tests.s3_stub import Stub, send
from tests.schema_check import errors
from tests.test_fake_execution import PROFILE, ROOT, RUN_V2, new_engine, read_json


SECRET = "synthetic-secret-0123456789"
IDENTITY = "fake-deployment-a"
ALIAS = "lab-a"


def setUpModule():
    global CERTIFICATES, CERTIFICATE, OTHER_CA
    CERTIFICATES = tempfile.TemporaryDirectory()
    pairs = []
    for name in ("server", "other"):
        key, certificate = (f"{CERTIFICATES.name}/{name}.{kind}" for kind in ("key", "pem"))
        subprocess.run(
            ["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
             "-subj", f"/CN={name}", "-addext", "subjectAltName=IP:127.0.0.1", "-keyout", key, "-out", certificate],
            check=True, capture_output=True, stdin=subprocess.DEVNULL,
        )
        pairs.append((certificate, key))
    CERTIFICATE, OTHER_CA = pairs[0], pairs[1][0]


def tearDownModule():
    CERTIFICATES.cleanup()


class RealTargetTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.output = self.dir / "runs"
        self.secrets = self.dir / "secrets"
        self.secrets.mkdir(mode=0o700)
        self.write_secret({"access_key": "avf-runner", "secret_key": SECRET})
        for target, name, value in (
            (credentials, "SECRET_DIRECTORY", self.secrets),
            (runner, "HOST_LOCK_DIRECTORY", self.dir / "host-locks"),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.stub = Stub(CERTIFICATE)
        self.addCleanup(self.stub.close)
        self.profile = self.make_profile()

    def write_secret(self, document, mode=0o600):
        path = self.secrets / "lab-a.json"
        path.write_text(document if isinstance(document, str) else json.dumps(document))
        path.chmod(mode)

    def make_profile(self, *, cluster=None, attested=True, **environment):
        profile = copy.deepcopy(PROFILE)
        profile["test_identity_alias"] = "secretref://lab-a"
        profile["environment"].update(
            environment_disposition="DISPOSABLE", runner_id_sha256=runner.runner_id_sha256(),
            clusters=[{
                "alias": ALIAS, "expected_identity": IDENTITY, "endpoint": self.stub.url, "ca_bundle": CERTIFICATE[0],
                "credentials": {"tenant": "secretref://lab-a"}, **(cluster or {}),
            }],
        )
        profile["environment"].update(environment)
        profile["environment"] = {k: v for k, v in profile["environment"].items() if v is not None}
        if attested:
            target = profile["environment"]["clusters"][0]
            target["disposable_attestation"] = {
                "cluster_identity": target["expected_identity"], "attested_by": "tester",
                "attested_at_utc": "2026-01-01T00:00:00Z",
                "profile_revision": profile["environment"]["profile_revision"],
                "profile_content_sha256": profile_content_sha256(profile),
                "no_customer_data_or_preservation_workloads": True,
            }
        return profile

    def cli(self, command, *extra, real=ALIAS):
        path = self.dir / "profile.json"
        path.write_text(json.dumps(self.profile))
        arguments = [command, "--profile", path, *extra]
        if command != "check-target":
            arguments += ["--output-dir", self.output, "--run-id", "r1"]
        if command == "run" and "--scenario" not in extra:
            arguments += ["--scenario", PROBE_ID]
        if real:
            arguments += ["--real-cluster", real]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([str(a) for a in arguments])
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue())

    def report(self):
        directory = self.output / "r1"
        for path in directory.iterdir():
            self.assertNotIn(SECRET, path.read_text(), path.name)
        for name in ("run-state", "registry", "evidence"):
            if (directory / f"{name}.json").exists():
                schema = read_json(ROOT / f"schemas/{name}-v1.schema.json")
                self.assertEqual(errors(read_json(directory / f"{name}.json"), schema), [], name)
        report = read_json(directory / "run.json")
        self.assertEqual(errors(report, RUN_V2), [])
        return report

    def assert_nothing_written(self):
        self.assertFalse({"CreateBucket", "PutObject", "DeleteBucket", "DeleteObject"} & set(self.stub.operations()))


class ProbeTests(RealTargetTestCase):
    def test_probe_end_to_end(self):
        code, output = self.cli("run")
        self.assertEqual((code, output["execution_target"], output["reason"]), (0, "AISTOR", "scenario_assertions_passed"))
        self.assertEqual(self.stub.buckets, {})
        self.assertEqual(self.stub.operations()[:2], ["ServerInfo", "ScopeCheck"])
        report = self.report()
        self.assertTrue(report["clean_pass"])
        self.assertIsNone(report["notice"])
        cluster = report["clusters"][0]
        self.assertEqual(
            (cluster["observed_identity"], cluster["identity_verification"], cluster["aistor_version"], cluster["servers"]),
            (IDENTITY, "PASSED", "test-version", 1),
        )
        self.assertEqual({r["state"] for r in report["resource_registry"]}, {"DELETE_CONFIRMED"})
        self.assertEqual(len(report["resource_registry"]), 2)
        self.assertTrue((self.dir / "host-locks").is_dir())  # the host-wide lock, not one beside the output

    def test_probe_on_the_fake(self):
        engine = new_engine(self.dir, scenario_id=PROBE_ID)
        self.assertEqual(engine.run()["observed_test_outcome"], "PASS")
        self.assertEqual(engine.adapter.buckets, {})

    def test_ignored_tag_fails_and_the_bucket_is_listed(self):
        self.stub.store_create_tags = False
        code, output = self.cli("run")
        self.assertEqual((code, output["observed_test_outcome"], output["cleanup_outcome"]), (1, "FAIL", "FAILED"))
        left = [r["name"] for r in self.report()["resource_registry"] if r["state"] != "DELETE_CONFIRMED"]
        self.assertEqual(left, list(self.stub.buckets))  # never deleted without proof, never hidden
        self.assertNotIn("DeleteBucket", self.stub.operations())
        self.assertEqual(output["reason"], "ownership_rule_not_supported")
        results = {a["name"]: a["passed"] for a in self.report()["scenarios"][0]["assertions"]}
        self.assertEqual(results, {"tag_sent_with_create_is_stored": False, "repeated_create_conflicts": True})
        self.assertEqual(self.stub.operations().count("CreateBucket"), 2)

    def third_create(self, action):
        """Misbehave only for the second bucket's create."""
        def answer(handler):
            return action(handler) if self.stub.operations().count("CreateBucket") == 3 else None
        self.stub.answers["CreateBucket"] = answer

    def test_second_create_that_fails_is_not_blamed_on_the_product(self):
        def refuse(status, code):
            def reply(handler):
                send(handler, status, f"<Error><Code>{code}</Code></Error>".encode())
                return "handled"
            return reply

        def drop(handler):
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.close_connection = True
            return "handled"

        original = S3Adapter.create_bucket

        def not_sent(adapter, name, marker, **options):
            if options.get("lose_reply"):
                raise RequestNotSent("no connection")
            return original(adapter, name, marker)

        for name, action, reason, code in (
            ("busy", refuse(503, "SlowDown"), "connectivity_failure", "SlowDown"),
            ("refused", refuse(403, "AccessDenied"), "authorization_failure", "AccessDenied"),
            ("dropped", drop, "connectivity_failure", "ResponseLost"),
            ("not sent", None, "connectivity_failure", "RequestNotSent"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                self.output = Path(directory)
                self.stub.requests.clear()
                self.stub.answers.clear()
                if action:
                    self.third_create(action)
                with patch.object(S3Adapter, "create_bucket", original if action else not_sent):
                    _, output = self.cli("run")
                self.assertEqual((output["observed_test_outcome"], output["reason"]), ("INCONCLUSIVE", reason))
                codes = [e.get("error_code") for e in self.report()["evidence"] if e["operation"] == "CreateBucket"]
                self.assertIn(code, codes)
                self.assertNotIn("ReplyDiscarded", codes)
                self.assertEqual(self.stub.buckets, {})

    def test_really_lost_reply_still_proves_the_rule(self):
        def create_then_drop(handler):
            self.stub.buckets[handler.path.strip("/").partition("?")[0]] = {
                "avf-ownership-marker": read_json(self.output / "r1/registry.json")["ownership_marker"]}
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.close_connection = True
            return "handled"

        self.third_create(create_then_drop)
        self.assertEqual(self.cli("run")[0], 0)
        self.assertEqual(self.stub.buckets, {})

    def test_repeated_create_that_succeeds_fails_and_is_cleaned(self):
        self.stub.repeat_create_succeeds = True
        _, output = self.cli("run")
        self.assertEqual((output["observed_test_outcome"], output["cleanup_outcome"]), ("FAIL", "SUCCEEDED"))
        self.assertEqual(output["reason"], "ownership_rule_not_supported")
        self.assertEqual(self.stub.buckets, {})

    def test_lost_reply_is_hidden_from_the_evidence(self):
        self.cli("run")
        lost = [e for e in self.report()["evidence"] if e.get("error_code") == "ReplyDiscarded"]
        self.assertEqual(len(lost), 1)
        self.assertNotIn("http_status", lost[0])

    def test_interrupted_probe_is_reconciled(self):
        original = S3Adapter.create_bucket

        def die(adapter, name, marker, lose_reply=False):
            original(adapter, name, marker)
            if lose_reply:
                raise SimulatedInterruption

        with patch.object(S3Adapter, "create_bucket", die), self.assertRaises(SimulatedInterruption):
            self.cli("run")
        self.assertEqual(len(self.stub.buckets), 2)
        self.assertEqual(self.cli("reconcile", real=None)[0], 2)
        self.stub.deployment_id = "another-cluster"
        self.assertEqual(self.cli("reconcile")[1]["reason"], "the target is a different cluster; nothing was changed")
        self.assertEqual(len(self.stub.buckets), 2)
        self.stub.deployment_id = IDENTITY
        self.assertEqual(self.cli("reconcile")[0], 0)
        self.assertEqual(self.stub.buckets, {})
        self.report()


class RefusalTests(RealTargetTestCase):
    def test_gates_refuse_before_any_request(self):
        cases = {
            "not named": (self.profile, None, ()),
            "wrong name": (self.profile, "lab-b", ()),
            "must be preserved": (self.make_profile(environment_disposition="PRESERVATION_REQUIRED"), ALIAS, ()),
            "no host": (self.make_profile(runner_id_sha256=None), ALIAS, ()),
            "another host": (self.make_profile(runner_id_sha256="0" * 64), ALIAS, ()),
            "no attestation": (self.make_profile(attested=False), ALIAS, ()),
            "simulated identity": (self.profile, ALIAS, ("--simulated-identity", IDENTITY)),
            "other scenario": (self.profile, ALIAS, ("--scenario", "S3-OBJ-CRUD-FAKE-001")),
        }
        for name, (profile, real, extra) in cases.items():
            with self.subTest(name):
                self.profile = profile
                self.assertEqual(self.cli("run", *extra, real=real)[0], 2)
                if name not in ("simulated identity", "other scenario"):
                    self.assertEqual(self.cli("check-target", real=real)[0], 2)
        self.assertEqual(self.stub.requests, [])
        self.assertFalse(self.output.exists())

    def test_real_cluster_option_is_refused_for_a_simulation(self):
        self.profile = copy.deepcopy(PROFILE)
        self.assertEqual(self.cli("run", real="fake-cluster-a")[0], 2)
        self.assertEqual(self.cli("check-target", real=None)[0], 2)

    def test_unknown_target_or_scenario_is_refused(self):
        with self.assertRaises(ValueError):
            new_engine(self.dir, scenario_id="other")

    def test_wrong_cluster_or_broad_credential_gets_no_write(self):
        def found(handler):
            send(handler, 200)
            return "handled"

        for change, reason in (
            (lambda: setattr(self.stub, "deployment_id", "another-cluster"), "cluster_identity_mismatch"),
            (lambda: self.stub.answers.update(ScopeCheck=(404, "", None)), "credential_not_limited"),
            (lambda: self.stub.answers.update(ScopeCheck=found), "credential_not_limited"),
            (lambda: self.stub.answers.update(ServerInfo=(403, "AccessDenied", None)), "target_check_failed"),
        ):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                self.output = Path(directory)
                self.stub.deployment_id, self.stub.answers = IDENTITY, {}
                change()
                code, output = self.cli("run")
                self.assertEqual((code, output["run_status"], output["reason"]), (1, "ABORTED", reason))
                self.report()
        self.assert_nothing_written()

    def test_untrusted_certificate_gets_no_write(self):
        self.profile = self.make_profile(cluster={"ca_bundle": OTHER_CA})
        self.assertEqual(self.cli("run")[1]["reason"], "target_check_failed")
        self.assertEqual(self.stub.requests, [])
        self.profile = self.make_profile(cluster={"ca_bundle": "/nonexistent/ca.pem"})
        code, output = self.cli("check-target")
        self.assertEqual((code, output["reason"]), (2, "the certificate bundle cannot be read"))

    def test_check_target_only_reads(self):
        self.assertEqual(self.cli("check-target"), (0, {
            "identity_matches": True, "observed_cluster_identity": IDENTITY, "aistor_version": "test-version", "server_count": 1,
        }))
        self.assertEqual(self.stub.operations(), ["ServerInfo", "ScopeCheck"])
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["profile.json", "secrets"])
        self.stub.deployment_id = "another-cluster"
        self.stub.versions = ["one", "two"]
        code, output = self.cli("check-target")
        self.assertEqual((code, output["identity_matches"], output["aistor_version"]), (1, False, "MIXED"))
        self.stub.answers["ScopeCheck"] = (404, "", None)
        code, output = self.cli("check-target")
        self.assertEqual((code, output["reason"]), (2, "the target could not be confirmed: CredentialNotLimited"))


class ServerInfoTests(RealTargetTestCase):
    def setUp(self):
        super().setUp()
        self.adapter = S3Adapter(
            endpoint=self.stub.url, credentials=load_credentials("secretref://lab-a"), ca_bundle=CERTIFICATE[0],
            request_timeout_seconds=0.5, max_object_size_bytes=1024,
        )

    def test_request_is_signed_and_plain(self):
        self.adapter.check_target()
        headers = {k.lower(): v for k, v in self.stub.requests[0][1].items()}
        self.assertTrue(headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=avf-runner/"))
        self.assertEqual(headers["user-agent"], "aistor-validation")

    def test_proxy_settings_are_ignored(self):
        proxy = Stub()
        self.addCleanup(proxy.close)
        with patch.dict(os.environ, {"HTTPS_PROXY": proxy.url, "https_proxy": proxy.url, "NO_PROXY": "", "no_proxy": ""}):
            S3Adapter(
                endpoint=self.stub.url, credentials=load_credentials("secretref://lab-a"), ca_bundle=CERTIFICATE[0],
                request_timeout_seconds=0.5, max_object_size_bytes=1024,
            ).check_target()
        self.assertEqual(proxy.requests, [])

    def test_unusable_answers_identify_nothing(self):
        elsewhere = Stub(CERTIFICATE)
        self.addCleanup(elsewhere.close)

        def answer(status, body, **headers):
            def reply(handler):
                send(handler, status, body, headers)
                return "handled"
            return reply

        def trickle(handler):
            handler.send_response(200)
            handler.send_header("Content-Length", "1000")
            handler.end_headers()
            for _ in range(20):
                handler.wfile.write(b" ")
                handler.wfile.flush()
                __import__("time").sleep(0.1)
            return "handled"

        good = json.dumps({"deploymentID": IDENTITY}).encode()
        for name, reply, kind in (
            ("not JSON", answer(200, b"<html>"), UnexpectedAnswer),
            ("not an object", answer(200, b"[]"), UnexpectedAnswer),
            ("deeply nested", answer(200, b"[" * 100000), UnexpectedAnswer),
            ("no ID", answer(200, b"{}"), UnexpectedAnswer),
            ("odd ID", answer(200, b'{"deploymentID": "a b"}'), UnexpectedAnswer),
            ("error with an ID", answer(500, good), UnexpectedAnswer),
            ("redirect", answer(307, good, Location=f"{elsewhere.url}/minio/admin/v4/info"), UnexpectedAnswer),
            ("busy", answer(503, good), ServiceBusy),
            ("denied", answer(403, good), PermissionDenied),
            ("too slow", trickle, RequestTimeout),
        ):
            with self.subTest(name):
                self.adapter.cluster_identity = IDENTITY  # an earlier answer must not survive
                self.stub.answers["ServerInfo"] = reply
                with self.assertRaises(kind):
                    self.adapter.check_target()
                self.assertIsNone(self.adapter.cluster_identity)
        self.assertEqual(elsewhere.requests, [])
        self.assertNotIn("ScopeCheck", self.stub.operations())
        with patch("aistor_validation.s3_adapter.MAX_SERVER_INFO_BYTES", 10):
            self.stub.answers.clear()
            self.assertRaises(UnexpectedAnswer, self.adapter.check_target)

    def test_broad_credential_leaves_no_identity(self):
        self.stub.answers["ScopeCheck"] = (404, "", None)
        self.assertRaises(CredentialNotLimited, self.adapter.check_target)
        self.assertIsNone(self.adapter.cluster_identity)


class CredentialFileTests(RealTargetTestCase):
    def refused(self, reference="secretref://lab-a"):
        with self.assertRaises(CredentialError) as caught:
            load_credentials(reference)
        self.assertNotIn(SECRET, str(caught.exception))
        return str(caught.exception)

    def test_good_file(self):
        self.assertEqual(load_credentials("secretref://lab-a").secret_values(), (SECRET,))
        self.assertNotIn(SECRET, repr(load_credentials("secretref://lab-a")))

    def test_bad_references(self):
        (self.secrets / "a").mkdir()
        (self.secrets / "a/lab-a.json").write_text((self.secrets / "lab-a.json").read_text())
        (self.secrets / "a/lab-a.json").chmod(0o600)
        for reference in ("fake://lab-a", "secretref://missing", "secretref://a/lab-a", "secretref://../lab-a", "lab-a"):
            with self.subTest(reference):
                self.refused(reference)

    def test_file_or_directory_open_to_others(self):
        path = self.secrets / "lab-a.json"
        for mode in (0o640, 0o604, 0o620):
            path.chmod(mode)
            self.refused()
        path.chmod(0o600)
        self.secrets.chmod(0o750)
        self.refused()
        self.secrets.chmod(0o700)
        with patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.refused()

    def test_not_a_plain_file(self):
        path = self.secrets / "lab-a.json"
        path.rename(self.secrets / "real.json")
        path.symlink_to(self.secrets / "real.json")
        self.refused()
        path.unlink()
        with patch.object(credentials, "SECRET_DIRECTORY", self.dir / "link"):
            (self.dir / "link").symlink_to(self.secrets)
            self.write_secret({"access_key": "avf-runner", "secret_key": SECRET})
            self.refused()
            path.unlink()
        os.mkfifo(path, 0o600)
        self.assertIn("must be private", self.refused())
        path.unlink()
        path.mkdir(mode=0o700)
        self.refused()

    def test_bad_content(self):
        good = {"access_key": "avf-runner", "secret_key": SECRET}
        for document in ("", "[" * 4000, "[]", '"x"', "null", f"{SECRET}", {**good, "extra": 1}, {"access_key": "avf-runner"},
                         {**good, "secret_key": "short"}, {**good, "secret_key": f"{SECRET}\n"}, {**good, "secret_key": 5},
                         {**good, "access_key": ""}, json.dumps(good) + " " * 5000):
            with self.subTest(document=str(document)[:20]):
                self.write_secret(document)
                self.refused()


class ProfileTests(RealTargetTestCase):
    def refused(self, profile):
        with self.assertRaises(ProfileError) as caught:
            validate_profile(profile)
        return str(caught.exception)

    def test_bad_connections(self):
        for change in (
            {"endpoint": "http://storage.example"}, {"endpoint": "https://user:pw@storage.example"},
            {"endpoint": "https://storage.example/path"}, {"endpoint": "https://storage.example?x=1"},
            {"endpoint": "https://storage.example:99999"}, {"endpoint": "https://storage.example:x"}, {"endpoint": "https://"},
            {"endpoint": None}, {"endpoint": "https://storage.example\n"}, {"endpoint": "http://127.0.0.1.example"},
            {"ca_bundle": "relative.pem"}, {"ca_bundle": 5},
            {"credentials": {"tenant": "fake://x"}}, {"credentials": {"tenant": "secretref://a", "admin": "secretref://b"}},
        ):
            with self.subTest(change):
                self.assertNotIn("storage.example", self.refused(self.make_profile(cluster=change)))

    def test_one_cluster_with_an_endpoint_two_without(self):
        profile = self.make_profile()
        profile["environment"]["clusters"].append(copy.deepcopy(PROFILE["environment"]["clusters"][1]))
        self.assertIn("exactly one", self.refused(profile))
        profile = copy.deepcopy(PROFILE)
        profile["environment"]["clusters"][0]["ca_bundle"] = "/etc/ca.pem"
        self.assertIn("needs an endpoint", self.refused(profile))

    def test_simulated_identity_label_is_refused(self):
        profile = self.make_profile(attested=False, environment_disposition="PRESERVATION_REQUIRED")
        validate_profile(profile)
        profile["test_identity_alias"] = "fake://tenant-writer"
        self.assertIn("test_identity_alias", self.refused(profile))

    def test_attestation_covers_the_endpoint(self):
        profile = self.make_profile()
        validate_profile(profile)
        profile["environment"]["clusters"][0]["endpoint"] = "https://storage.example"
        self.assertIn("does not match", self.refused(profile))


if __name__ == "__main__":
    unittest.main()
