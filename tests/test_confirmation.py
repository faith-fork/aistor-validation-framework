"""The 60-minute confirmation of a high-risk run, against two local https stand-ins. No evidence about AIStor."""

import json
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from aistor_validation import confirmation, replication
from aistor_validation.engine import CATALOGUE_REVISION
from aistor_validation.scenarios import SCENARIOS
from tests.schema_check import errors
from tests.test_fake_execution import ROOT, read_json
from tests.test_real_target import ALIAS, OBJECT_ID, SECRET, TwoClusterTestCase, setUpModule, tearDownModule  # noqa: F401
from tests.test_replication import RULE

SCENARIO, BUCKET = "REPL-BKT-001", "avf-repl-oneway"


class ConfirmationTests(TwoClusterTestCase):
    def setUp(self):
        super().setUp()
        allowed = {name: replace(s, on_real_cluster=True) for name, s in SCENARIOS.items() if s.two_clusters}
        for patcher in (patch.dict(SCENARIOS, allowed), patch.object(replication, "COPY_LIMIT_SECONDS", 2.0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        for stub, prefix in ((self.stub, "s"), (self.other, "t")):
            stub.buckets[BUCKET], stub.history[BUCKET], stub.version_prefix = {"avf-fixed-bucket": "replication"}, {}, prefix
        self.stub.copies[BUCKET] = self.other
        self.stub.rules[BUCKET] = RULE.replace("arn:minio:replication::synthetic-target:avf-repl-oneway", "arn:x")
        self.file = self.dir / "confirmed.json"

    def confirm(self, run_id="r1", scenario=SCENARIO, real=ALIAS, extra=("--real-peer", "lab-b")):
        return self.cli("confirm", "--scenario", scenario, "--confirmed-by", "tester", "--confirmation", self.file, *extra, run_id=run_id, real=real)

    def run_it(self, run_id="r1", scenario=SCENARIO, *, probes=True):
        if probes:  # that check has its own tests
            patcher = patch("aistor_validation.engine.RunEngine._passing_probe_digest", lambda *_: "a" * 64)
            patcher.start()
            self.addCleanup(patcher.stop)
        return self.cli("run", "--scenario", scenario, "--real-peer", "lab-b", "--probe-run", "p1", "--peer-probe-run", "p2",
                        "--confirmation", self.file, run_id=run_id)

    def change(self, **fields):
        document = read_json(self.file)
        document.update(fields)
        self.file.write_text(json.dumps({k: v for k, v in document.items() if v is not ...}))

    def requests(self):
        return self.stub.requests + self.other.requests

    def test_confirmed_run_passes_and_keeps_a_copy(self):
        code, out = self.confirm()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o600)
        document = read_json(self.file)
        self.assertEqual(errors(document, read_json(ROOT / "schemas/high-risk-confirmation-v1.schema.json")), [])
        self.assertEqual([c["cluster_identity"] for c in document["clusters"]], ["fake-deployment-a", "fake-deployment-b"])
        self.assertFalse({"PutObject", "DeleteObject"} & set(self.stub.operations() + self.other.operations()))
        self.assertFalse((self.output / "r1").exists())
        code, out = self.run_it()
        self.assertEqual((code, out.get("observed_test_outcome")), (0, "PASS"), out)
        report = self.report()
        self.assertEqual(report["run"]["high_risk_confirmation"]["confirmed_by"], "tester")
        self.assertIn("tester", (self.output / "r1" / "report.html").read_text())
        self.assertEqual(read_json(self.output / "r1" / confirmation.FILE_NAME), document)
        self.assertIn(confirmation.FILE_NAME, [f["path"] for f in read_json(self.output / "r1" / "manifest.json")["files"]])
        # The same file is of no use for the same or another run ID.
        self.assertEqual(self.run_it()[0], 2)
        self.assertEqual(self.run_it(run_id="r2")[0], 2)

    def test_used_file_is_refused_with_another_output_directory(self):
        self.assertEqual(self.confirm()[0], 0)
        self.assertEqual(self.run_it()[0], 0)
        before = len(self.requests())
        with patch.object(self, "output", self.dir / "elsewhere"):
            code, out = self.run_it()
        self.assertEqual((code, out["error"], len(self.requests())), (2, "run_refused", before))

    def test_file_for_something_else_is_refused_before_any_request(self):
        now = datetime.now(timezone.utc)

        def at(**age):
            return (now - timedelta(**age)).isoformat().replace("+00:00", "Z")

        self.assertEqual(self.confirm()[0], 0)
        original, before = self.file.read_text(), len(self.requests())
        clusters = read_json(self.file)["clusters"]
        for fields in (
            {"run_id": "r2"}, {"schema_version": 2}, {"schema_version": True}, {"schema_version": 1.0}, {"profile_content_sha256": "0" * 64},
            {"catalogue_revision": f"{CATALOGUE_REVISION}x"}, {"clusters": clusters[:1]}, {"clusters": clusters[::-1]}, {"clusters": None},
            {"clusters": [1, 2]}, {"scenarios": []}, {"scenarios": [{"scenario_id": "REPL-BKT-003", "risk": "high"}]},
            {"scenarios": [{"scenario_id": SCENARIO, "risk": "critical"}]},
            {"scenarios": [{"scenario_id": SCENARIO, "risk": "high"}, {"scenario_id": "REPL-BKT-003", "risk": "high"}]},
            {"confirmed_by": ""}, {"confirmed_by": ...}, {"confirmed_by": 5}, {"confirmed_by": "two words"}, {"confirmed_by": SECRET},
            {"confirmed_at_utc": at(minutes=60, seconds=5)}, {"confirmed_at_utc": at(minutes=-6)}, {"confirmed_at_utc": ...},
            {"confirmed_at_utc": "2026-13-40T00:00:00Z"}, {"confirmed_at_utc": now.isoformat()}, {"confirmed_at_utc": 7},
            {"run_id": ...}, {"clusters": ...}, {"note": "x"}, {"output_root_sha256": "0" * 64}, {"output_root_sha256": ...},
        ):
            with self.subTest(fields=str(fields)):
                self.file.write_text(original)
                self.change(**fields)
                self.assertEqual(self.run_it()[0], 2)
                self.assertFalse((self.output / "r1").exists())  # the run ID stays free
        self.assertEqual(len(self.requests()), before)
        for age in (at(minutes=59), at(minutes=-4)):
            self.file.write_text(original)
            self.change(confirmed_at_utc=age)
            confirmation.check(read_json(self.file), {k: v for k, v in read_json(self.file).items() if not k.startswith("confirmed_")}, versions_known=True)

    def test_unusable_files(self):
        self.assertEqual(self.confirm()[0], 0)
        content, before = self.file.read_bytes(), len(self.requests())

        def link():
            self.file.rename(self.dir / "real.json")
            self.file.symlink_to(self.dir / "real.json")

        for spoil in (
            lambda: self.file.chmod(0o640), lambda: self.file.unlink(), link, lambda: (self.file.unlink(), os.mkfifo(self.file, 0o600)),
            lambda: (self.file.unlink(), self.file.mkdir(mode=0o700)),
            lambda: self.file.write_text("{"), lambda: self.file.write_text("[]"), lambda: self.file.write_bytes(content + b" " * 70000),
            lambda: self.file.write_text("[" * 60000),
        ):
            self.file.rmdir() if self.file.is_dir() else self.file.unlink(missing_ok=True)
            self.file.write_bytes(content)
            self.file.chmod(0o600)
            spoil()
            code, out = self.run_it()
            self.assertEqual(code, 2)
            if self.file.is_fifo():
                self.assertIn("private", out["reason"])
        self.assertEqual(len(self.requests()), before)

    def assert_not_started(self, code, reason="confirmation_not_valid"):
        self.assertEqual(code, 1)
        report = self.report()
        self.assertEqual((report["scenarios"][0]["observed_test_outcome"], report["scenarios"][0]["reason"]), ("SKIPPED", reason))
        self.assertNotIn("high_risk_confirmation", report["run"])
        self.assertFalse((self.output / "r1" / confirmation.FILE_NAME).exists())
        self.assertNotIn("PutObject", self.stub.operations())

    def test_other_release_than_confirmed(self):
        self.assertEqual(self.confirm()[0], 0)
        for stub in (self.stub, self.other):
            stub.versions = ["newer-version"]
        self.assert_not_started(self.run_it()[0])

    def test_expires_while_the_run_is_being_prepared(self):
        self.assertEqual(self.confirm()[0], 0)

        def expires(handler):  # after the first check, before the test starts
            confirmation.VALID_SECONDS = -1

        self.addCleanup(setattr, confirmation, "VALID_SECONDS", confirmation.VALID_SECONDS)
        self.other.answers["ServerInfo"] = expires
        self.assert_not_started(self.run_it()[0])

    def test_saved_before_the_first_request_of_the_test(self):
        self.assertEqual(self.confirm()[0], 0)
        found = []

        def look(handler):
            found.append((read_json(self.output / "r1" / "run-state.json").get("high_risk_confirmation"),
                          (self.output / "r1" / confirmation.FILE_NAME).exists()))

        self.stub.answers["GetBucketReplication"] = look
        self.assertEqual(self.run_it()[0], 0)
        self.assertEqual((found[0][0]["confirmed_by"], found[0][1]), ("tester", True))

    def test_cleanup_needs_no_confirmation(self):
        self.assertEqual(self.confirm()[0], 0)
        self.stub.answers["DeleteObject"] = (403, "AccessDenied", None)
        self.assertEqual(self.run_it()[0], 1)
        self.file.unlink()
        self.stub.answers.clear()
        code, out = self.cli("reconcile", "--real-peer", "lab-b", "--settle-seconds", "0")
        self.assertEqual((code, out["cleanup_outcome"]), (0, "SUCCEEDED"))

    def test_confirm_is_refused_if_the_run_would_be(self):
        with patch.dict(SCENARIOS, {SCENARIO: replace(SCENARIOS[SCENARIO], on_real_cluster=False)}):
            self.assertEqual(self.confirm()[0], 2)
        self.assertEqual(self.confirm(extra=())[0], 2)
        self.assertEqual(self.confirm(real=None)[0], 2)
        self.assertEqual(self.requests(), [])
        self.other.deployment_id = "someone-elses"
        self.assertEqual(self.confirm()[0], 2)
        self.other.deployment_id, self.other.versions = "fake-deployment-b", ["one", "two"]
        self.assertEqual(self.confirm()[0], 2)
        self.other.versions = ["another-version"]  # the clusters must run the same one
        self.assertEqual(self.confirm()[0], 2)
        self.other.versions = ["test-version"]
        self.assertFalse(self.file.exists())
        self.file.write_text("keep")
        self.assertEqual(self.confirm()[0], 2)
        self.assertEqual(self.file.read_text(), "keep")
        self.file.unlink()
        (self.output / "r1").mkdir(parents=True)
        self.assertEqual(self.confirm()[0], 2)

    def test_confirm_checks_the_size_limit_and_that_a_confirmation_is_needed(self):
        code, out = self.confirm(scenario="REPL-BKT-010")  # larger than this profile allows
        self.assertEqual(code, 2)
        self.assertIn("max_object_size_bytes", out["reason"])
        with patch.object(type(SCENARIOS[SCENARIO]), "risk", None):
            from aistor_validation import engine
            with self.assertRaisesRegex(engine.RunConflict, "only a high-risk"):
                self.engine_for(SCENARIO).confirm("tester")
        self.assertEqual(self.requests(), [])

    def engine_for(self, scenario):
        from aistor_validation.engine import RunEngine
        from aistor_validation.credentials import Credentials
        from aistor_validation.s3_adapter import S3Adapter
        limits = self.profile["environment"]["limits"]
        adapters = [S3Adapter(endpoint=stub.url, credentials=Credentials("avf-runner", secret), ca_bundle=str(self.profile["environment"]["clusters"][0]["ca_bundle"]),
                              request_timeout_seconds=limits["request_timeout_seconds"], max_object_size_bytes=limits["max_object_size_bytes"])
                    for stub, secret in ((self.stub, SECRET), (self.other, SECRET + "-b"))]
        return RunEngine(profile=self.profile, profile_sha256="0" * 64, adapter=adapters[0], peer=adapters[1], output_root=self.output, run_id="r1",
                         known_secrets=("avf-runner", SECRET, SECRET + "-b"), scenario_id=scenario, real_cluster=ALIAS, real_peer="lab-b")

    def test_file_of_another_account(self):
        self.assertEqual(self.confirm()[0], 0)
        with patch.object(confirmation.os, "geteuid", return_value=os.geteuid() + 1), \
                self.assertRaisesRegex(confirmation.ConfirmationError, "private"):
            confirmation.read(self.file)

    def test_only_for_high_risk_tests_on_real_clusters(self):
        self.assertEqual(self.confirm()[0], 0)
        self.assertEqual(self.run_it(scenario=OBJECT_ID)[0], 2)
        self.assertFalse((self.output / "r1").exists())
        self.assertEqual({name for name, s in SCENARIOS.items() if s.risk}, {name for name, s in SCENARIOS.items() if s.two_clusters or s.identity})


if __name__ == "__main__":
    unittest.main()
