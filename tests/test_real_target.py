"""The path to a real cluster, exercised against an https server on this machine. Not evidence about AIStor."""

import copy
import fcntl
import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from aistor_validation import atomicio, cli, credentials, runner
from aistor_validation.config import TENANT_USERS, ProfileError, profile_content_sha256, validate_profile
from aistor_validation.credentials import CredentialError, load_credentials
from aistor_validation.engine import RunConflict
from aistor_validation.package import file_sha256, write_manifest
from aistor_validation.errors import PermissionDenied, RequestTimeout
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.scenarios import OBJECT_ID, PROBE_ID, SCENARIOS
from aistor_validation.s3_adapter import CredentialNotLimited, S3Adapter, ServiceBusy, UnexpectedAnswer
from tests.s3_stub import Stub, send
from tests.schema_check import errors
from tests.test_fake_execution import PROFILE, ROOT, RUN_V2, fake, new_engine, read_json


SECRET = "synthetic-secret-0123456789"
IDENTITY = "fake-deployment-a"
ALIAS = "lab-a"
TENANT_SECRETS = {name: f"synthetic-{name}-secret" for name in TENANT_USERS}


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
        self.stub.secret_key = SECRET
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

    def write_tenant(self, name, access_key, secret_key):
        path = self.secrets / f"{name}.json"
        path.write_text(json.dumps({"access_key": access_key, "secret_key": secret_key}))
        path.chmod(0o600)

    def add_tenants(self, **environment):
        """The four tenant users, on the stand-in, in credential files and in the profile."""
        for name, secret in TENANT_SECRETS.items():
            self.write_tenant(name, f"avf-{name}", secret)
            self.stub.users[f"avf-{name}"] = (secret, read_json(ROOT / f"examples/tenant-policies/avf-{name}.json"))
        self.profile = self.make_profile(
            cluster={"tenant_users": {name: f"secretref://{name}" for name in TENANT_USERS}}, **environment)

    def cli(self, command, *extra, real=ALIAS, run_id="r1"):
        path = self.dir / "profile.json"
        path.write_text(json.dumps(self.profile))
        arguments = [command, "--profile", path, *extra]
        if command != "check-target":
            arguments += ["--output-dir", self.output, "--run-id", run_id]
        if command == "run" and "--scenario" not in extra:
            arguments += ["--scenario", PROBE_ID]
        if real:
            arguments += ["--real-cluster", real]
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main([str(a) for a in arguments])
        self.assertNotIn(SECRET, out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue())

    def report(self, run_id="r1"):
        directory = self.output / run_id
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
        self.assertEqual(len(report["resource_registry"]), 1)
        self.assertTrue((self.dir / "host-locks").is_dir())  # the host-wide lock, not one beside the output

    def test_probe_on_the_fake(self):
        engine = new_engine(self.dir, scenario_id=PROBE_ID)
        self.assertEqual(engine.run()["observed_test_outcome"], "PASS")
        self.assertEqual(engine.adapter.buckets, {})

    def test_ignored_tag_fails_and_the_bucket_is_listed(self):
        self.stub.store_tags = False
        code, output = self.cli("run")
        self.assertEqual((code, output["observed_test_outcome"], output["cleanup_outcome"]), (1, "FAIL", "FAILED"))
        left = [r["name"] for r in self.report()["resource_registry"] if r["state"] != "DELETE_CONFIRMED"]
        self.assertEqual(left, list(self.stub.buckets))  # never deleted without proof, never hidden
        self.assertNotIn("DeleteBucket", self.stub.operations())
        self.assertEqual(output["reason"], "ownership_rule_not_supported")
        results = {a["name"]: a["passed"] for a in self.report()["scenarios"][0]["assertions"]}
        self.assertEqual(results, {"tag_set_after_create_is_stored": False, "repeated_create_conflicts": True})
        self.assertEqual(self.stub.operations().count("CreateBucket"), 2)

    def test_a_repeated_create_that_succeeds_fails_the_probe(self):
        self.stub.repeat_create_succeeds = True  # so a success answer would not prove ownership (ADR-0007)
        code, output = self.cli("run")
        self.assertEqual(
            (code, output["observed_test_outcome"], output["reason"]), (1, "FAIL", "ownership_rule_not_supported")
        )
        self.assertFalse(self.report()["clean_pass"])

    def test_other_failures_do_not_question_the_ownership_rule(self):
        def ignore(handler):
            send(handler, 204)
            return "handled"

        self.stub.answers["DeleteBucket"] = ignore
        _, output = self.cli("run")
        self.assertEqual((output["observed_test_outcome"], output["reason"]), ("FAIL", "assertion_failed"))

    def test_failed_step_is_not_blamed_on_the_product(self):
        def refuse(status, code):
            def reply(handler):
                send(handler, status, f"<Error><Code>{code}</Code></Error>".encode())
                return "handled"
            return reply

        def drop(handler):
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.close_connection = True
            return "handled"

        for operation, left in (("PutBucketTagging", 1), ("second CreateBucket", 0)):
            for action, reason in (
                (refuse(503, "SlowDown"), "connectivity_failure"),
                (refuse(403, "AccessDenied"), "authorization_failure"),
                (drop, "connectivity_failure"),
            ):
                with self.subTest(operation, reason=reason), tempfile.TemporaryDirectory() as directory:
                    self.output = Path(directory)
                    self.stub.requests.clear()
                    self.stub.buckets.clear()
                    repeated = lambda handler: action(handler) if self.stub.operations().count("CreateBucket") == 2 else None
                    self.stub.answers = {"CreateBucket": repeated} if left == 0 else {operation: action}
                    _, output = self.cli("run")
                    self.assertEqual((output["observed_test_outcome"], output["reason"]), ("INCONCLUSIVE", reason))
                    listed = [r["name"] for r in self.report()["resource_registry"] if r["state"] != "DELETE_CONFIRMED"]
                    self.assertEqual((len(self.stub.buckets), listed), (left, list(self.stub.buckets)))

    def test_interrupted_probe_is_reconciled(self):
        original = S3Adapter.tag_bucket

        def die(adapter, name, marker):
            original(adapter, name, marker)
            raise SimulatedInterruption

        with patch.object(S3Adapter, "tag_bucket", die), self.assertRaises(SimulatedInterruption):
            self.cli("run")
        self.assertEqual(len(self.stub.buckets), 1)
        self.assertEqual(self.cli("reconcile", real=None)[0], 2)
        self.stub.deployment_id = "another-cluster"
        self.assertEqual(self.cli("reconcile")[1]["reason"], "the target is a different cluster; nothing was changed")
        self.assertEqual(len(self.stub.buckets), 1)
        self.stub.deployment_id = IDENTITY
        self.assertEqual(self.cli("reconcile")[0], 0)
        self.assertEqual(self.stub.buckets, {})
        self.report()

    def test_retired_probe_run_can_still_be_reconciled(self):
        self.stub.store_tags = False
        self.cli("run")
        path = self.output / "r1/run-state.json"
        state = read_json(path)
        del state["content_sha256"]
        state["scenario_id"] = "S3-BKT-PROBE-001"
        atomicio.atomic_write_json(path, {**state, "content_sha256": atomicio.content_sha256(state)})
        self.stub.buckets.clear()  # removed by hand
        self.assertEqual(self.cli("reconcile")[1]["cleanup_outcome"], "UNKNOWN")
        self.assertEqual(self.report()["scenarios"][0]["title"], "Bucket ownership probe")


class ObjectTests(RealTargetTestCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.cli("run", run_id="probe")[0], 0)
        self.stub.requests.clear()

    def objects(self, *extra, probe="probe", run_id="r1"):
        return self.cli("run", "--scenario", OBJECT_ID, *(("--probe-run", probe) if probe else ()), *extra, run_id=run_id)

    def test_small_object_end_to_end(self):
        code, output = self.objects()
        self.assertEqual((code, output["execution_target"], output["observed_test_outcome"]), (0, "AISTOR", "PASS"))
        self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))
        report = self.report()
        self.assertTrue(report["clean_pass"])
        self.assertEqual({r["state"] for r in report["resource_registry"]}, {"DELETE_CONFIRMED"})
        self.assertEqual(sorted(r["resource_type"] for r in report["resource_registry"]), ["bucket", "object"])

    def test_core_scenarios_end_to_end(self):
        for number in (2, 4, 6, 8, 10):
            scenario = f"S3-OBJ-{number:03}"
            with self.subTest(scenario):
                code, _ = self.cli("run", "--scenario", scenario, "--probe-run", "probe", run_id=scenario)
                report = self.report(scenario)
                self.assertEqual((code, report["clean_pass"], report["scenarios"][0]["aws_parity"]), (0, True, "SAME"))
                self.assertEqual(errors(report, RUN_V2), [])

    def test_multipart_scenario_end_to_end(self):
        code, _ = self.cli("run", "--scenario", "S3-MPU-002", "--probe-run", "probe")
        report = self.report()
        self.assertEqual((code, report["clean_pass"], report["scenarios"][0]["aws_parity"]), (0, True, "SAME"))
        self.assertEqual(self.stub.uploads, {})

    def test_unreviewed_scenario_is_refused_even_with_a_passing_probe(self):
        self.stub.requests.clear()
        for number, scenario in enumerate(("S3-OBJ-002", "S3-VSN-001", "IAM-TEN-003")):
            unreviewed = replace(SCENARIOS[scenario], on_real_cluster=False)
            with self.subTest(scenario), patch.dict(SCENARIOS, {scenario: unreviewed}):
                code, _ = self.cli("run", "--scenario", scenario, "--probe-run", "probe", run_id=f"no-{number}")
                self.assertEqual((code, self.stub.requests), (2, []))

    def test_probe_run_must_be_named(self):
        self.assertEqual(self.objects(probe=None)[0], 2)
        self.assertEqual(self.objects(probe="../probe")[0], 2)
        self.assertEqual(self.stub.requests, [])

    def test_probe_must_have_passed_here(self):
        def damaged():
            path = self.output / "probe/evidence.json"
            path.write_bytes(path.read_bytes() + b" ")

        self.stub.store_tags = False
        self.cli("run", run_id="failed")
        self.stub.store_tags = True
        self.stub.buckets.clear()
        self.assertEqual(self.objects(run_id="object")[0], 0)
        self.stub.requests.clear()
        simulated = fake()  # same identity and release, but not a real cluster
        simulated.aistor_version = "test-version"
        new_engine(self.output, simulated, run_id="fake", scenario_id=PROBE_ID).run()
        (self.output / "link").symlink_to(self.output / "probe")
        cases = [(name, name, lambda: None) for name in ("missing", "failed", "object", "fake", "link")] + [
            ("another release", "probe", lambda: setattr(self.stub, "versions", ["newer"])),
            ("mixed releases", "probe", lambda: setattr(self.stub, "versions", ["test-version", "newer"])),
            ("damaged", "probe", damaged),
        ]
        for number, (name, probe, change) in enumerate(cases):
            with self.subTest(name):
                self.stub.versions = ["test-version"]
                change()
                code, output = self.objects(probe=probe, run_id=f"case-{number}")
                self.assertEqual((code, output["run_status"], output["reason"]), (1, "ABORTED", "ownership_probe_not_passed_here"))
                self.report(f"case-{number}")
        self.assert_nothing_written()

    def test_probe_of_another_cluster_does_not_count(self):
        self.stub.deployment_id = "another-cluster"
        self.profile = self.make_profile(cluster={"expected_identity": "another-cluster"})
        self.assertEqual(self.objects()[1]["reason"], "ownership_probe_not_passed_here")
        self.assert_nothing_written()

    def test_probe_with_mixed_releases_never_counts(self):
        self.stub.versions = ["one", "two"]
        self.assertEqual(self.cli("run", run_id="mixed")[0], 0)
        self.stub.requests.clear()
        self.assertEqual(self.objects(probe="mixed")[1]["reason"], "ownership_probe_not_passed_here")
        self.assert_nothing_written()

    def test_label_names_may_come_back_in_any_case(self):
        for case in (str.title, str.upper):
            with self.subTest(case=case.__name__):
                self.stub.metadata_case = case
                self.assertEqual(self.objects(run_id=case.__name__)[0], 0)
                self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))

    def test_versioned_bucket_is_detected_and_nothing_is_called_deleted(self):
        self.stub.versioned = True
        _, output = self.objects()
        self.assertEqual((output["observed_test_outcome"], output["reason"]), ("INCONCLUSIVE", "bucket_is_versioned"))
        self.assertEqual(output["cleanup_outcome"], "FAILED")
        self.assertEqual((len(self.stub.buckets), len(self.stub.objects)), (1, 1))
        self.assertNotIn("DeleteObject", self.stub.operations())
        self.cli("reconcile")
        self.assertNotIn("DELETE_CONFIRMED", {r["state"] for r in self.report()["resource_registry"]})

    def test_bucket_that_becomes_versioned_before_the_delete(self):
        def enable(handler):
            self.stub.versioned = True

        self.stub.answers["DeleteObject"] = enable
        _, output = self.objects()
        self.assertEqual((output["reason"], output["cleanup_outcome"]), ("bucket_is_versioned", "FAILED"))
        for _ in range(2):  # HeadObject now answers 404, but because of a delete marker
            self.assertEqual(self.cli("reconcile", "--settle-seconds", "0")[1]["cleanup_outcome"], "FAILED")
        states = {r["resource_type"]: r["state"] for r in self.report()["resource_registry"]}
        self.assertNotEqual(states["object"], "DELETE_CONFIRMED")

    def states(self):
        return {r["resource_type"]: r["state"] for r in self.report()["resource_registry"]}

    def test_stored_object_removed_by_hand_is_missing(self):
        self.stub.versioned = True
        self.objects()
        self.stub.objects.clear()  # an administrator removed every version
        for _ in range(2):
            _, output = self.cli("reconcile", "--settle-seconds", "0")
            self.assertEqual((output["cleanup_outcome"], self.states()["object"]), ("UNKNOWN", "MISSING"))

    def test_versioned_put_is_remembered(self):
        self.stub.versioned = True
        self.stub.answers["HeadObject"] = (503, "SlowDown", None)  # so only the put answer tells
        self.objects()
        self.stub.answers.clear()
        self.stub.objects.clear()
        self.assertEqual(self.cli("reconcile", "--settle-seconds", "0")[1]["cleanup_outcome"], "UNKNOWN")
        self.assertEqual(self.states()["object"], "MISSING")

    def test_versioned_delete_is_remembered(self):
        def enable(handler):
            self.stub.versioned = True
            self.stub.answers["HeadObject"] = (503, "SlowDown", None)  # so only the delete answer tells

        self.stub.answers["DeleteObject"] = enable
        self.objects()
        self.stub.delete_markers.clear()  # a plain 404 from here on
        self.stub.answers.clear()
        self.assertEqual(self.cli("reconcile")[1]["cleanup_outcome"], "UNKNOWN")
        self.assertEqual(self.states()["object"], "MISSING")

    def test_seen_object_stays_missing_when_its_bucket_is_deleted_first(self):
        def store_unmarked_then_drop(handler):
            bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
            self.stub.objects[(bucket, key)] = (b"", {})
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.close_connection = True
            return "handled"

        self.stub.answers["PutObject"] = store_unmarked_then_drop
        self.objects()
        self.stub.objects.clear()  # removed by hand
        self.stub.answers["HeadObject"] = (503, "SlowDown", None)
        self.cli("reconcile")
        self.assertEqual(self.states(), {"object": "MISSING", "bucket": "DELETE_CONFIRMED"})
        self.stub.answers.clear()
        self.assertEqual(self.cli("reconcile")[1]["cleanup_outcome"], "UNKNOWN")

    def test_report_names_the_probe_it_relied_on(self):
        self.objects()
        digest = file_sha256(self.output / "probe/manifest.json")
        self.assertEqual(self.report()["run"]["ownership_probe"], {"run_id": "probe", "manifest_sha256": digest})
        self.assertNotIn("ownership_probe", self.report("probe")["run"])

    def refuse(self, probe, run_id):
        _, output = self.objects(probe=probe, run_id=run_id)
        self.assertEqual((output["run_status"], output["reason"]), ("ABORTED", "ownership_probe_not_passed_here"))
        self.assert_nothing_written()

    def test_inconsistent_probe_is_refused(self):
        original = json.loads((self.output / "probe/run.json").read_text())

        def rewrite(change):
            report = copy.deepcopy(original)
            change(report)
            (self.output / "probe/run.json").write_text(json.dumps(report))
            (self.output / "probe/manifest.json").unlink()
            write_manifest(self.output / "probe", **{k: report["run"][k] for k in (
                "run_id", "run_status", "cleanup_outcome", "framework_version", "catalogue_revision")},
                created_at_utc="2026-01-01T00:00:00Z", previous_manifest_sha256=None)

        rewrite(lambda r: None)
        self.assertEqual(self.objects(run_id="rewritten")[0], 0)  # so the refusals below come from the change
        self.stub.requests.clear()
        for number, change in enumerate((
            lambda r: r["run"].update(run_status="ABORTED"),
            lambda r: r["run"].update(evidence_status="INCOMPLETE"),
            lambda r: r["scenarios"][0].update(observed_test_outcome="FAIL"),
            lambda r: r["scenarios"][0].update(cleanup_outcome="FAILED"),
            lambda r: r["scenarios"][0]["assertions"].pop(),
            lambda r: r["run"].update(run_id="other"),
        )):
            with self.subTest(number):
                rewrite(change)
                self.refuse("probe", f"changed-{number}")

    def test_unusable_probe_directories_are_refused(self):
        lock = self.output / "probe/.run.lock"
        with open(lock) as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.refuse("probe", "locked")
        lock.unlink()
        os.mkfifo(lock)
        self.refuse("probe", "fifo")
        lock.unlink()
        (self.output / "elsewhere").touch()
        lock.symlink_to(self.output / "elsewhere")
        self.refuse("probe", "linked-lock")
        (self.output / "other").mkdir()
        self.refuse("other", "not-a-run")
        self.assertEqual(list((self.output / "other").iterdir()), [])
        lock.unlink()
        lock.touch()
        (self.output / "probe/manifest.json").write_text("[" * 200_000)
        self.refuse("probe", "nested")

    def test_probe_with_unknown_release_never_counts(self):
        self.stub.versions = []
        self.assertEqual(self.cli("run", run_id="unknown")[0], 0)
        self.assertIsNone(self.report("unknown")["clusters"][0]["aistor_version"])
        self.stub.requests.clear()
        self.refuse("unknown", "r1")

    def test_lost_put_reply_is_cleaned_by_marker(self):
        def store_then_drop(handler):
            bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
            metadata = {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta-")}
            self.stub.objects[(bucket, key)] = (b"", metadata)
            handler.connection.shutdown(socket.SHUT_RDWR)
            handler.close_connection = True
            return "handled"

        self.stub.answers["PutObject"] = store_then_drop
        _, output = self.objects()
        self.assertEqual((output["observed_test_outcome"], output["cleanup_outcome"]), ("INCONCLUSIVE", "SUCCEEDED"))
        self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))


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



class TwoClusterTestCase(RealTargetTestCase):
    """A real replication profile with two clusters."""

    def setUp(self):
        super().setUp()
        self.other = Stub(CERTIFICATE)
        self.addCleanup(self.other.close)
        self.other.deployment_id, self.other.secret_key = "fake-deployment-b", SECRET + "-b"
        self.write_tenant("lab-b", "avf-runner", SECRET + "-b")
        self.use_two()

    def use_two(self, reference="secretref://lab-b"):
        profile = self.make_profile(attested=False)
        environment = profile["environment"]
        first = environment["clusters"][0]
        environment["clusters"].append(
            {**first, "alias": "lab-b", "expected_identity": "fake-deployment-b", "endpoint": self.other.url, "credentials": {"tenant": reference}})
        environment["replication"] = {"source": ALIAS, "destination": "lab-b", "bucket": "avf-repl-oneway", "rule_destination": "arn:x"}
        digest = profile_content_sha256(profile)
        for cluster in environment["clusters"]:
            cluster["disposable_attestation"] = {
                "cluster_identity": cluster["expected_identity"], "attested_by": "tester", "attested_at_utc": "2026-01-01T00:00:00Z",
                "profile_revision": environment["profile_revision"], "profile_content_sha256": digest,
                "no_customer_data_or_preservation_workloads": True,
            }
        self.profile = profile


class TwoClusterTests(TwoClusterTestCase):
    def test_both_clusters_must_be_named(self):
        for extra in ((), ("--real-peer", ALIAS), ("--real-peer", "lab-c")):
            with self.subTest(extra):
                self.assertEqual(self.cli("check-target", *extra)[0], 2)
        self.assertEqual((self.stub.requests, self.other.requests), ([], []))
        code, out = self.cli("check-target", "--real-peer", "lab-b")[:2]
        self.assertEqual(code, 0, out)
        self.assertIn("fake-deployment-b", out if isinstance(out, str) else json.dumps(out))
        self.other.deployment_id = "someone-elses"
        self.assertEqual(self.cli("check-target", "--real-peer", "lab-b")[0], 1)

    def test_replication_is_refused_even_if_it_were_allowed_on_a_real_cluster(self):
        arguments = ("--scenario", "REPL-BKT-001", "--real-peer", "lab-b", "--probe-run", "p1", "--peer-probe-run", "p2")
        self.assertEqual(self.cli("run", *arguments)[0], 2)
        with patch.dict(SCENARIOS, {"REPL-BKT-001": replace(SCENARIOS["REPL-BKT-001"], on_real_cluster=True)}):
            code, out = self.cli("run", *arguments)[:2]
        self.assertEqual(code, 2)
        self.assertIn("high-risk", out if isinstance(out, str) else json.dumps(out))
        self.assertEqual((self.stub.requests, self.other.requests), ([], []))

    def test_other_tests_need_the_probe_of_the_second_cluster_too(self):
        code, out = self.cli("run", "--scenario", OBJECT_ID, "--real-peer", "lab-b", "--probe-run", "p1")[:2]
        self.assertEqual(code, 2)
        self.assertIn("peer-probe-run", out if isinstance(out, str) else json.dumps(out))
        # The probe of the first cluster proves nothing about the second.
        self.assertEqual(self.cli("run", "--real-peer", "lab-b", run_id="p1")[0], 0)
        self.assertEqual(self.cli("run", "--scenario", OBJECT_ID, "--real-peer", "lab-b", "--probe-run", "p1",
                                  "--peer-probe-run", "p1", run_id="r2")[0], 1)
        self.assertEqual(read_json(self.output / "r2" / "run.json")["scenarios"][0]["reason"], "ownership_probe_not_passed_here")
        self.assertNotIn("PutObject", self.stub.operations())

    def test_valid_probe_of_the_second_cluster_is_accepted(self):
        both, own = self.profile, self.stub
        self.assertEqual(self.cli("run", "--real-peer", "lab-b", run_id="p1")[0], 0)
        self.profile = self.make_profile(cluster={
            "alias": "lab-b", "expected_identity": "fake-deployment-b", "endpoint": self.other.url, "credentials": {"tenant": "secretref://lab-b"}})
        self.profile["test_identity_alias"] = "secretref://lab-b"
        target = self.profile["environment"]["clusters"][0]
        target["disposable_attestation"]["profile_content_sha256"] = profile_content_sha256(self.profile)
        self.assertEqual(self.cli("run", real="lab-b", run_id="p2")[0], 0)
        self.profile = both
        self.cli("run", "--scenario", OBJECT_ID, "--real-peer", "lab-b", "--probe-run", "p1", "--peer-probe-run", "p2", run_id="r2")
        report = read_json(self.output / "r2" / "run.json")
        self.assertEqual(report["scenarios"][0]["observed_test_outcome"], "PASS")
        self.assertIn("PutObject", own.operations())
        self.assertEqual((report["run"]["ownership_probe"]["run_id"], report["run"]["peer_ownership_probe"]["run_id"]), ("p1", "p2"))

    def test_each_cluster_needs_its_own_secret(self):
        self.write_tenant("lab-b", "avf-runner", SECRET)
        self.assertEqual(self.cli("check-target", "--real-peer", "lab-b")[0], 2)
        self.assertEqual((self.stub.requests, self.other.requests), ([], []))

    def test_run_all_needs_a_profile_with_one_cluster(self):
        path = self.dir / "profile.json"
        path.write_text(json.dumps(self.profile))
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = cli.main(["run-all", "--profile", str(path), "--output-dir", str(self.output), "--real-cluster", ALIAS])
        self.assertEqual(code, 2)
        self.assertIn("one cluster", out.getvalue())

    def test_an_attestation_for_only_one_cluster_is_refused(self):
        del self.profile["environment"]["clusters"][1]["disposable_attestation"]
        self.assertEqual(self.cli("check-target", "--real-peer", "lab-b")[0], 2)


if __name__ == "__main__":
    unittest.main()
