import base64
import copy
import html
import io
import json
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote
from xml.sax.saxutils import escape

from aistor_validation import cli
from aistor_validation.atomicio import content_sha256
from aistor_validation.config import ProfileError, load_profile, profile_content_sha256, validate_profile
from aistor_validation.engine import InvalidRunId, RunConflict, RunEngine
from aistor_validation.evidence import EvidenceRecorder, sanitize
from aistor_validation.fake_s3 import (
    FakeFaults,
    FakeS3Adapter,
    PersistentFakeS3Adapter,
    SimulatedInterruption,
)
from aistor_validation.package import file_sha256, verify_package
from aistor_validation.registry import OwnershipViolation, ResourceRegistry, resource_prefix
from aistor_validation.reporting import render_html, write_reports
from aistor_validation.scenarios import SCENARIO_ID, SCENARIOS
from tests import crash_runner
from tests.schema_check import errors


ROOT = Path(__file__).resolve().parents[1]
PROFILE_PATH = ROOT / "examples/fake-environment.json"
PROFILE, PROFILE_HASH = load_profile(PROFILE_PATH)
RUN_ID = "run123456789abcde"
RUN_V2 = json.loads((ROOT / "schemas/run-v2.schema.json").read_text(encoding="utf-8"))


def fake(**faults):
    return FakeS3Adapter(cluster_identity="fake-deployment-a", faults=FakeFaults(**faults))


def new_engine(directory, adapter=None, *, run_id=RUN_ID, **options):
    options.setdefault("profile_sha256", PROFILE_HASH)
    options.setdefault("profile", copy.deepcopy(PROFILE))
    return RunEngine(adapter=adapter or fake(), output_root=directory, run_id=run_id, **options)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def states(engine):
    return {r["resource_type"]: r["state"] for r in engine.registry.ordered_records()}


class TemporaryDirectoryTestCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)


class EnvironmentProfileTests(unittest.TestCase):
    def setUp(self):
        self.profile = copy.deepcopy(PROFILE)
        self.environment = self.profile["environment"]

    def rejected(self, **options):
        with self.assertRaises(ProfileError) as caught:
            validate_profile(self.profile, **options)
        return str(caught.exception)

    def attest(self, **overrides):
        self.environment["environment_disposition"] = "DISPOSABLE"
        for cluster in self.environment["clusters"]:
            cluster["disposable_attestation"] = {
                "attested_by": "operator-alias",
                "attested_at_utc": "2026-01-01T00:00:00Z",
                "cluster_identity": cluster["expected_identity"],
                "profile_revision": self.environment["profile_revision"],
                "profile_content_sha256": profile_content_sha256(self.profile),
                "no_customer_data_or_preservation_workloads": True,
            }
        self.environment["clusters"][1]["disposable_attestation"].update(overrides)

    def test_example_is_valid(self):
        validate_profile(self.profile)

    def test_requires_exactly_two_distinct_clusters(self):
        clusters = self.environment["clusters"]
        for changed in (clusters[:1], clusters + [clusters[0]], [clusters[0], clusters[0]]):
            with self.subTest(count=len(changed)):
                self.environment["clusters"] = changed
                self.rejected()
        near_duplicate = copy.deepcopy(clusters)
        near_duplicate[1]["expected_identity"] = near_duplicate[0]["expected_identity"].upper()
        self.environment["clusters"] = near_duplicate
        self.rejected()

    def test_attestation_is_required_and_valid(self):
        self.environment["environment_disposition"] = "DISPOSABLE"
        self.rejected()
        self.attest()
        validate_profile(self.profile)

    def test_every_cluster_needs_its_own_attestation(self):
        first, second = self.environment["clusters"]
        self.attest()
        copied = copy.deepcopy(first["disposable_attestation"])
        del second["disposable_attestation"]
        self.rejected()
        second["disposable_attestation"] = copied
        self.assertIn("clusters[1]", self.rejected())
        self.setUp()
        self.attest()
        self.environment["disposable_attestation"] = copied  # the old shared form
        self.rejected()

    def test_attestation_is_bound_to_profile_content(self):
        self.attest()
        self.environment["name"] = "edited"
        self.assertIn("content", self.rejected())

    def test_attestation_allows_small_clock_skew(self):
        self.attest(attested_at_utc=(datetime.now(timezone.utc) + timedelta(minutes=4)).isoformat())
        validate_profile(self.profile)

    def test_attestation_rejects_bad_values(self):
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        for overrides in (
            {"attested_at_utc": future},
            {"attested_at_utc": "2026-01-01T00:00:00"},
            {"attested_at_utc": "2026-01-01T00:00:00+05:30"},
            {"attested_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=6)).isoformat()},
            {"attested_by": True},
            {"profile_revision": "older"},
            {"no_customer_data_or_preservation_workloads": "yes"},
        ):
            with self.subTest(overrides=overrides):
                self.attest(**overrides)
                self.rejected()

    def test_high_risk_execution_is_refused(self):
        for value in (True, 1, 0, "false", None):
            with self.subTest(value=value):
                self.environment["high_risk_scenarios_enabled"] = value
                self.rejected()

    def test_credential_material_is_refused_wherever_a_reference_belongs(self):
        for value in (
            "AKIA-example-secret",
            "secretref://user:password@host",
            "secretref://vault/path?token=abc",
            "secretref://AKIAABCDEFGHIJKLMNOP",
        ):
            with self.subTest(value=value):
                self.setUp()
                self.profile["test_identity_alias"] = value
                self.assertNotIn(value, self.rejected())
                self.setUp()
                self.environment["clusters"][1]["credentials"]["admin"] = value
                self.rejected()

    def test_unknown_fields_are_refused_without_echoing_suspicious_names(self):
        for name in ("SecretAccessKey", "aws_secret_access_key", "client_secret", "s3_endpoint"):
            with self.subTest(name=name):
                self.setUp()
                self.environment["clusters"][0][name] = "never-echo-this"
                self.assertNotIn("never-echo-this", self.rejected())
        self.setUp()
        self.profile["wJalrXUtnFEMI"] = 1
        self.assertNotIn("wJalrXUtnFEMI", self.rejected())

    def test_duplicate_json_fields_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            path.write_text('{"schema_version": 1, "schema_version": 1}', encoding="utf-8")
            with self.assertRaises(ProfileError):
                load_profile(path)


class ScenarioTests(TemporaryDirectoryTestCase):
    def test_clean_pass_verifies_everything_and_leaves_nothing(self):
        adapter = fake()
        result = new_engine(self.dir, adapter).run()
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"))
        self.assertEqual(result["documented_support_status"], "UNKNOWN")
        self.assertEqual(
            [(a["name"], a["passed"]) for a in result["assertions"]],
            [
                ("get_object_payload_matches", True),
                ("head_content_length_matches", True),
                ("head_metadata_matches", True),
                ("head_ownership_marker_matches", True),
                ("delete_object_removed_payload", True),
            ],
        )
        self.assertEqual((adapter.buckets, adapter.objects), ({}, {}))
        report = read_json(self.dir / RUN_ID / "run.json")
        self.assertTrue(report["clean_pass"])
        crud = {"CreateBucket", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket"}
        self.assertEqual(
            [e["operation"] for e in report["evidence"] if e["operation"] in crud and e["status"] == "SUCCESS"],
            ["CreateBucket", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket"],
        )
        self.assertEqual(report["scenarios"][0]["attempts"], 1)
        self.assertEqual(errors(report, RUN_V2), [])

    def test_each_wrong_response_fails_its_assertion_and_is_recorded_as_failed(self):
        for corruption, assertion in (
            ("body", "get_object_payload_matches"),
            ("content_length", "head_content_length_matches"),
            ("metadata", "head_metadata_matches"),
        ):
            with self.subTest(corruption=corruption):
                adapter = fake(corrupt={corruption})
                engine = new_engine(self.dir, adapter, run_id=corruption)
                result = engine.run()
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("FAIL", "SUCCEEDED"))
                self.assertEqual((result["assertions"][-1]["name"], result["assertions"][-1]["passed"]), (assertion, False))
                recorded = [e for e in engine.evidence.records if e["operation"] == "Assertion"]
                self.assertEqual(recorded[-1]["status"], "FAILED")

    def test_delete_that_does_nothing_is_never_a_pass_or_confirmed(self):
        engine = new_engine(self.dir, fake(ignore={"DeleteObject"}))
        result = engine.run()
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("FAIL", "FAILED"))
        self.assertEqual(states(engine), {"object": "CLEANUP_FAILED", "bucket": "CLEANUP_FAILED"})

    def test_cleanup_delete_that_does_nothing_is_not_confirmed(self):
        engine = new_engine(self.dir, fake(ignore={"DeleteBucket"}))
        result = engine.run()
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "FAILED"))
        self.assertEqual(states(engine)["bucket"], "CLEANUP_FAILED")

    def test_wrong_identity_aborts_before_any_request(self):
        adapter = FakeS3Adapter(cluster_identity="unexpected-deployment")
        result = new_engine(self.dir, adapter).run()
        self.assertEqual(
            (result["observed_test_outcome"], result["reason"]), ("INCONCLUSIVE", "cluster_identity_mismatch")
        )
        self.assertIn("ended_at_utc", result)
        self.assertEqual(adapter.operations, [])

    def test_insufficient_permissions_skip_before_any_request(self):
        adapter = FakeS3Adapter(
            cluster_identity="fake-deployment-a",
            permissions=FakeS3Adapter.REQUIRED_PERMISSIONS - {"s3:PutObject"},
        )
        result = new_engine(self.dir, adapter).run()
        self.assertEqual(result["observed_test_outcome"], "SKIPPED")
        self.assertEqual(result["missing_permissions"], ["s3:PutObject"])
        self.assertEqual(adapter.operations, [])

    def test_object_size_limit_is_enforced(self):
        profile = copy.deepcopy(PROFILE)
        profile["environment"]["limits"]["max_object_size_bytes"] = 1
        adapter = fake()
        result = new_engine(self.dir, adapter, profile=profile).run()
        self.assertEqual(result["reason"], "payload_exceeds_max_object_size")
        self.assertEqual(adapter.operations, [])

    def test_error_categories_are_distinct(self):
        for name, faults, outcome, reason in (
            ("connect", {"fail_before": {"GetObject"}}, "INCONCLUSIVE", "connectivity_failure"),
            ("timeout", {"latency_seconds": {"GetObject": 11}}, "INCONCLUSIVE", "connectivity_failure"),
            ("product", {"product_error": {"GetObject"}}, "FAIL", "product_error"),
            ("bug", {"crash_with": {"GetObject": KeyError("x")}}, "ERROR", "framework_or_adapter_error"),
        ):
            with self.subTest(name=name):
                adapter = fake(**faults)
                result = new_engine(self.dir, adapter, run_id=name).run()
                self.assertEqual((result["observed_test_outcome"], result["reason"]), (outcome, reason))
                self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
                self.assertEqual(adapter.buckets, {})

    def test_authorization_failure_after_preflight_is_inconclusive(self):
        adapter = fake()
        engine = new_engine(self.dir, adapter)
        with patch.object(adapter, "missing_permissions", return_value=set()):
            adapter.permissions -= {"s3:PutObject"}
            result = engine.run()
        self.assertEqual(
            (result["observed_test_outcome"], result["reason"]), ("INCONCLUSIVE", "authorization_failure")
        )

    def test_pass_and_cleanup_failure_are_independent(self):
        result = new_engine(self.dir, fake(fail_before={"DeleteBucket"})).run()
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "FAILED"))
        report = read_json(self.dir / RUN_ID / "run.json")
        self.assertEqual((report["scenarios"][0]["observed_test_outcome"], report["clean_pass"]), ("PASS", False))

    def test_unexpected_cleanup_error_does_not_stop_other_resources_or_the_report(self):
        adapter = fake(fail_before={"GetObject"}, crash_with={"DeleteObject": OSError("raw detail")})
        engine = new_engine(self.dir, adapter)
        result = engine.run()
        self.assertEqual(result["cleanup_errors"], ["OSError", "BucketNotEmpty"])
        self.assertNotIn("raw detail", (engine.output_dir / "run.json").read_text(encoding="utf-8"))


class OwnershipTests(TemporaryDirectoryTestCase):
    def test_existing_bucket_survives_a_name_conflict(self):
        marker = "a" * 32
        existing = f"{resource_prefix(RUN_ID, marker)}crud"
        # Without a marker the bucket may still be ours, so the cleanup result must not look settled.
        for owner, cleanup in ((None, "UNKNOWN"), ("b" * 32, "NOT_REQUIRED")):
            with self.subTest(owner=owner):
                adapter = fake()
                adapter.buckets[existing] = owner
                engine = new_engine(self.dir / str(owner), adapter)
                with patch("aistor_validation.engine.new_ownership_marker", return_value=marker):
                    result = engine.run()
                self.assertEqual(
                    (result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                    ("INCONCLUSIVE", "resource_name_conflict", cleanup),
                )
                self.assertIn(existing, adapter.buckets)
                self.assertNotIn("DeleteBucket", adapter.operations)

    def test_reused_run_id_in_another_output_directory_gets_different_names(self):
        adapter = fake(fail_before={"DeleteBucket"})
        for directory in ("one", "two"):
            new_engine(self.dir / directory, adapter).run()
        self.assertEqual(len(adapter.buckets), 2)

    def test_uncertain_create_of_a_foreign_bucket_is_not_deleted(self):
        adapter = fake(interrupt_after={"CreateBucket"})
        engine = new_engine(self.dir, adapter)
        with self.assertRaises(SimulatedInterruption):
            engine.run()
        name = next(iter(adapter.buckets))
        for owner, outcome in ((None, "UNKNOWN"), ("someone-else", "NOT_REQUIRED")):
            with self.subTest(owner=owner):
                adapter.buckets[name] = owner
                self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup()[0], outcome)
                self.assertIn(name, adapter.buckets)

    def test_lost_create_response_is_cleaned_by_marker(self):
        for operation in ("PutBucketTagging", "PutObject"):
            with self.subTest(operation=operation):
                adapter = fake(lose_response_after={operation})
                result = new_engine(self.dir, adapter, run_id=operation).run()
                self.assertEqual(
                    (result["observed_test_outcome"], result["cleanup_outcome"]), ("INCONCLUSIVE", "SUCCEEDED")
                )
                self.assertEqual((adapter.buckets, adapter.objects), ({}, {}))

    def test_unanswered_create_leaves_an_unmarked_bucket_for_the_operator(self):
        adapter = fake(lose_response_after={"CreateBucket"})
        engine = new_engine(self.dir, adapter)
        self.assertEqual(engine.run()["cleanup_outcome"], "UNKNOWN")
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(0)[0], "UNKNOWN")
        self.assertEqual((list(adapter.buckets.values()), states(engine)["bucket"]), ([None], "STATE_UNKNOWN"))
        self.assertNotIn("DeleteBucket", adapter.operations)
        adapter.buckets.clear()  # removed by hand: it did exist, so it must not become NOT_CREATED
        again = new_engine(self.dir, adapter)
        self.assertEqual(again.reconcile_and_cleanup(0)[0], "UNKNOWN")
        self.assertEqual(states(again)["bucket"], "MISSING")

    def test_failed_tag_never_leads_to_a_delete(self):
        for number, faults in enumerate(({"product_error": {"PutBucketTagging"}}, {"ignore": {"PutBucketTagging"}})):
            with self.subTest(faults=faults):
                adapter = fake(**faults)
                engine = new_engine(self.dir, adapter, run_id=f"r{number}")
                self.assertEqual(engine.run()["cleanup_outcome"], "FAILED")
                self.assertEqual((len(adapter.buckets), states(engine)["bucket"]), (1, "CREATE_CONFIRMED"))
                self.assertNotIn("DeleteBucket", adapter.operations)

    def test_late_landing_create_is_unknown_until_settled_then_cleaned(self):
        adapter = fake(product_error={"CreateBucket"})
        engine = new_engine(self.dir, adapter)
        self.assertEqual(engine.run()["cleanup_outcome"], "UNKNOWN")
        record = engine.registry.ordered_records()[0]
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup()[0], "UNKNOWN")
        adapter.buckets[record["name"]] = engine.registry.marker  # the create lands late
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup()[0], "SUCCEEDED")
        self.assertEqual(adapter.buckets, {})

    def test_never_applied_create_settles_as_not_required(self):
        adapter = fake(product_error={"CreateBucket"})
        new_engine(self.dir, adapter).run()
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(settle_seconds=0)[0], "NOT_REQUIRED")

    def test_unregistered_resource_is_refused(self):
        adapter = fake()
        adapter.buckets["customer-bucket"] = None
        engine = new_engine(self.dir, adapter)
        engine.registry.initialize("a" * 32)
        with self.assertRaises(OwnershipViolation):
            engine._cleanup_resource({"resource_type": "bucket", "name": "customer-bucket"}, 0)
        self.assertIn("customer-bucket", adapter.buckets)

    def test_registry_rejects_invalid_content(self):
        marker = "a" * 32
        path = self.dir / "registry.json"
        registry = ResourceRegistry(path, "abc")
        registry.initialize(marker)
        registry.register_intent(
            cluster_alias="c", cluster_identity="i", scenario_id="s", resource_type="bucket",
            name=f"{registry.prefix}crud", created_at_utc="t",
        )
        good = read_json(path)
        ResourceRegistry(path, "abc").load(marker)

        def rename(document, name):
            document["resources"][0].update(name=name, resource_id=f"c:bucket:{name}")

        mutations = {
            "out of scope": lambda d: rename(d, "customer-bucket"),
            "similar run ID": lambda d: rename(d, f"{resource_prefix('abc-def', 'c' * 32)}crud"),
            "object path as bucket": lambda d: rename(d, f"{registry.prefix}crud/key"),
            "duplicate": lambda d: d["resources"].append(d["resources"][0]),
            "bad state": lambda d: d["resources"][0].update(state="WHATEVER"),
            "bad type": lambda d: d["resources"][0].update(name=["x"]),
            "wrong action": lambda d: d["resources"][0].update(cleanup_action="s3:DeleteObject"),
            "wrong marker": lambda d: d.update(ownership_marker="b" * 32),
        }
        for label, mutate in mutations.items():
            with self.subTest(label):
                document = copy.deepcopy(good)
                document.pop("content_sha256")
                mutate(document)
                # A recomputed digest proves the specific check, not just the integrity check.
                path.write_text(json.dumps({**document, "content_sha256": content_sha256(document)}), encoding="utf-8")
                with self.assertRaises(OwnershipViolation):
                    ResourceRegistry(path, "abc").load(marker)

    def test_bucket_names_are_s3_legal_for_any_run_id(self):
        for run_id in ("A" * 64, "Run_ID_9", "x_-_"):
            with self.subTest(run_id=run_id):
                self.assertRegex(f"{resource_prefix(run_id, 'a' * 32)}crud", r"^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$")


class RecoveryTests(TemporaryDirectoryTestCase):
    def interrupted(self, operation, run_id=RUN_ID):
        adapter = fake(interrupt_after={operation})
        engine = new_engine(self.dir, adapter, run_id=run_id)
        with self.assertRaises(SimulatedInterruption):
            engine.run()
        return adapter, engine

    def test_interrupted_run_keeps_assertions_and_evidence(self):
        adapter, _ = self.interrupted("HeadObject")
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(), ("SUCCEEDED", []))
        report = read_json(self.dir / RUN_ID / "run.json")
        self.assertEqual((report["run"]["run_status"], report["clean_pass"]), ("INTERRUPTED", False))
        self.assertEqual(report["scenarios"][0]["observed_test_outcome"], "INCONCLUSIVE")
        self.assertEqual([a["name"] for a in report["scenarios"][0]["assertions"]], ["get_object_payload_matches"])
        self.assertIn("CreateBucket", {e["operation"] for e in report["evidence"]})
        self.assertEqual(adapter.buckets, {})

    def test_interrupted_cleanup_keeps_the_pass_and_does_not_repeat_the_delete(self):
        adapter, _ = self.interrupted("DeleteBucket")
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.assertEqual(adapter.operations.count("DeleteBucket"), 1)
        report = read_json(self.dir / RUN_ID / "run.json")
        self.assertEqual(report["scenarios"][0]["observed_test_outcome"], "PASS")
        self.assertEqual((report["run"]["run_status"], report["clean_pass"]), ("INTERRUPTED", False))

    def test_untrusted_registry_yields_unknown_and_touches_nothing(self):
        def emptied(path):
            document = read_json(path)
            document["resources"] = []
            path.write_text(json.dumps(document), encoding="utf-8")

        for label, damage in (
            ("missing", lambda path: path.unlink()),
            ("emptied", emptied),
            ("truncated", lambda path: path.write_text("{", encoding="utf-8")),
        ):
            with self.subTest(label):
                adapter, engine = self.interrupted("PutObject", run_id=label)
                damage(engine.registry.path)
                before = list(adapter.operations)
                outcome = new_engine(self.dir, adapter, run_id=label).reconcile_and_cleanup()
                self.assertEqual(outcome, ("UNKNOWN", ["ResourceRegistryUntrusted"]))
                self.assertEqual(adapter.operations, before)

    def test_resource_that_vanished_is_not_reported_as_cleaned(self):
        adapter, _ = self.interrupted("GetObject")
        adapter.buckets.clear()
        adapter.objects.clear()
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup()[0], "UNKNOWN")

    def test_changed_identity_or_profile_is_refused(self):
        adapter, engine = self.interrupted("PutObject")
        other = FakeS3Adapter(cluster_identity="other-deployment")
        for restarted in (new_engine(self.dir, other), new_engine(self.dir, adapter, profile_sha256="0" * 64)):
            with self.assertRaises(RunConflict):
                restarted.reconcile_and_cleanup()
        self.assertEqual(other.operations, [])
        self.assertEqual(len(adapter.buckets), 1)

    def test_engine_built_early_cannot_erase_later_records(self):
        adapter = fake(interrupt_after={"PutObject"})
        early = new_engine(self.dir, adapter)
        with self.assertRaises(SimulatedInterruption):
            new_engine(self.dir, adapter).run()
        self.assertEqual(early.reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.assertEqual((adapter.buckets, adapter.objects), ({}, {}))

    def test_constructor_writes_nothing(self):
        new_engine(self.dir)
        self.assertEqual(list(self.dir.iterdir()), [])
        new_engine(self.dir).run()
        path = self.dir / RUN_ID / "evidence.json"
        before = path.stat().st_ino
        new_engine(self.dir)
        self.assertEqual(path.stat().st_ino, before)

    def test_run_id_cannot_be_concurrent_or_replayed(self):
        first = new_engine(self.dir)
        with first._exclusive_run_lock(create=True):
            for action in (new_engine(self.dir).run, new_engine(self.dir).reconcile_and_cleanup):
                with self.assertRaises(RunConflict):
                    action()
        with self.assertRaises(RunConflict):  # the directory exists, even though nothing ran
            first.run()
        new_engine(self.dir, run_id="other").run()
        with self.assertRaises(RunConflict):
            new_engine(self.dir, run_id="other").run()

    def test_settled_run_is_not_rewritten(self):
        adapter = fake()
        new_engine(self.dir, adapter).run()
        path = self.dir / RUN_ID / "run.json"
        before = path.read_bytes()
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.assertEqual(path.read_bytes(), before)

    def test_failed_cleanup_can_be_retried_and_history_is_kept(self):
        adapter = fake(fail_before={"DeleteBucket"})
        ended = new_engine(self.dir, adapter).run()["ended_at_utc"]
        adapter.faults.fail_before.clear()
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(), ("SUCCEEDED", []))
        run = read_json(self.dir / RUN_ID / "run.json")["run"]
        self.assertEqual(run["ended_at_utc"], ended)
        self.assertEqual(len(run["reconciliations"]), 1)


# A process being started briefly holds copies of every open lock, so do not recover at that moment.
STARTING = threading.Lock()


class ProcessKillTests(unittest.TestCase):
    def test_recovery_after_sigkill_before_every_file_write(self):
        self.kill_at_every_write("before")

    def test_recovery_after_sigkill_after_every_file_write(self):
        self.kill_at_every_write("after")

    @staticmethod
    def execute(directory, number, moment):
        with STARTING:
            process = subprocess.Popen(
                [sys.executable, "-B", "-m", "tests.crash_runner", directory, str(number), moment],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
        with process:
            try:
                output, errors = process.communicate(timeout=30)
            except BaseException:
                process.kill()
                raise
        return subprocess.CompletedProcess(process.args, process.returncode, output, errors)

    def kill_at_every_write(self, moment):
        with tempfile.TemporaryDirectory() as directory:
            complete = self.execute(directory, 0, moment)
        self.assertEqual(complete.returncode, 0, complete.stderr)
        writes = int(complete.stdout)
        self.unmarked = []
        self.assertGreater(writes, 25)
        with ThreadPoolExecutor(max_workers=4) as pool:  # each case has its own directory
            results = list(pool.map(lambda number: self.kill_and_recover(number, moment), range(1, writes + 1)))
        self.assertEqual([failure for failure in results if failure], [])
        self.assertEqual(set(self.unmarked), {"UNKNOWN", "FAILED"})
        self.assertLessEqual(len(self.unmarked), 6)  # a narrow window, not the usual result

    def kill_and_recover(self, number, moment):
        with tempfile.TemporaryDirectory() as directory:
            process = self.execute(directory, number, moment)
            try:
                self.assertEqual(process.returncode, -signal.SIGKILL, process.stderr)
                with STARTING:
                    self.recover(Path(directory))
            except Exception as exc:
                return f"write {number}: {exc!r}"
        return None

    def recover(self, output):
        adapter = PersistentFakeS3Adapter(
            output / crash_runner.CLUSTER_FILE, cluster_identity="fake-deployment-a", must_exist=True
        )
        engine = new_engine(output, adapter, run_id=crash_runner.RUN_ID)
        if not engine.state_path.exists():
            self.assertEqual(adapter.buckets, {})  # nothing may be created before state exists
            return
        existed = (engine.output_dir / "manifest.json").exists()
        settled = read_json(engine.state_path)["stage"] == "COMPLETED"
        first, _ = engine.reconcile_and_cleanup()
        report = read_json(engine.output_dir / "run.json")
        self.assertEqual(report["run"]["run_status"], "COMPLETED" if settled else "INTERRUPTED")
        self.assertTrue(settled or not existed)
        self.assertEqual(errors(report, RUN_V2), [])
        verify_package(engine.output_dir, file_sha256(engine.output_dir / "manifest.json"))
        if first == "UNKNOWN":
            first, _ = new_engine(output, adapter, run_id=crash_runner.RUN_ID).reconcile_and_cleanup(0)
        adapter = PersistentFakeS3Adapter(output / crash_runner.CLUSTER_FILE, cluster_identity="x")
        self.assertEqual(adapter.objects, {})
        if first in {"SUCCEEDED", "NOT_REQUIRED"}:
            self.assertEqual(adapter.buckets, {})
            return
        # Only a stop between create and tag may leave a bucket: empty, unmarked and listed as unresolved.
        self.assertEqual(list(adapter.buckets.values()), [None])
        report = read_json(engine.output_dir / "run.json")
        listed = {r["name"]: r["state"] for r in report["resource_registry"]}
        self.assertEqual(listed.keys(), adapter.buckets.keys())
        self.assertIn((first, *listed.values()), {("UNKNOWN", "STATE_UNKNOWN"), ("FAILED", "CREATE_CONFIRMED")})
        self.assertFalse(report["clean_pass"])
        self.unmarked.append(first)


class RedactionTests(TemporaryDirectoryTestCase):
    SECRET = "pl4nted/Secret+Value=="

    def test_secret_shapes_are_redacted(self):
        secret = self.SECRET
        for value in (
            {"secret": secret},
            {"client_secret": secret},
            {"x-amz-server-side-encryption-customer-key": secret},
            {"headers": {"Authorization": secret, "X-Unlisted": secret}},
            {"headers": [["Authorization", secret]]},
            {"headers": f"Authorization: {secret}"},
            {"items": [("Cookie", secret)]},
            {"name": "X-Amz-Security-Token", "value": secret},
            {"message": f"Authorization: AWS4-HMAC-SHA256 Credential=a/b, Signature={secret}"},
            {"message": f"sent Bearer {secret}"},
            {"message": f"aws_secret_access_key = {secret}"},
            {"path": f"/bucket/key?X-Amz-Signature={secret}&part=1"},
            {"url": f"https://user:{secret}@host/x"},
            {"url": f"https://host/x?X-Amz-Signature={secret}#{secret}"},
        ):
            with self.subTest(value=value):
                clean = json.dumps(sanitize(value))
                self.assertNotIn("pl4nted", clean)
                self.assertEqual(json.dumps(sanitize(json.loads(clean))), clean)

    def test_known_secret_is_removed_in_encoded_forms_and_keys(self):
        value = {
            f"k{self.SECRET}": 1,
            "plain": f"x {self.SECRET} y",
            "percent": "pl4nted%2FSecret%2BValue%3D%3D",
            "base64": "cGw0bnRlZC9TZWNyZXQrVmFsdWU9PQ==",
        }
        clean = json.dumps(sanitize(value, (self.SECRET,)))
        for leaked in ("pl4nted", "cGw0bnRlZC9"):
            self.assertNotIn(leaked, clean)

    def test_known_secret_is_removed_from_escaped_and_encoded_text(self):
        secret = 'p&ss"w<rd/+\u00e99'
        raw = secret.encode()
        for label, text in {
            "json": json.dumps(secret)[1:-1],
            "json unicode": json.dumps(secret, ensure_ascii=False)[1:-1],
            "xml": escape(secret),
            "html": html.escape(secret),
            "lowercase percent": quote(secret, safe="").lower(),
            "url-safe base64": base64.urlsafe_b64encode(raw).decode(),
            "unpadded base64": base64.b64encode(raw).decode().rstrip("="),
            "bytes": repr(raw)[2:-1],
            "hex": raw.hex(),
        }.items():
            with self.subTest(label=label):
                self.assertEqual(sanitize({"m": f"before {text} after"}, (secret,)), {"m": "before [REDACTED] after"})

    def test_useful_values_survive(self):
        value = {"headers": {"x-amz-request-id": "abc-123", "ETag": "e1"}, "url": "https://host/a?part=1"}
        self.assertEqual(sanitize(value), value)
        self.assertEqual(sanitize({"b": b"abc"})["b"]["byte_count"], 3)

    def test_planted_secrets_reach_no_output_file(self):
        engine = new_engine(self.dir, fake(crash_with={"GetObject": ValueError(self.SECRET)}),
                            known_secrets=(self.SECRET,))
        path, engine.evidence.path = engine.evidence.path, self.dir / "aside.json"  # run() creates its own directory
        engine.evidence.add({"operation": "planted", "note": self.SECRET, "headers": {"Authorization": self.SECRET}})
        engine.evidence.path = path
        engine.run()
        files = [path for path in self.dir.rglob("*") if path.is_file()]
        self.assertGreaterEqual(len(files), 6)
        for path in files:
            self.assertNotIn("pl4nted", path.read_text(encoding="utf-8"), path.name)

    def test_run_results_are_sanitized_not_only_evidence(self):
        write_reports(self.dir, {"notice": None, "clean_pass": False, "run": {"note": self.SECRET, "token": "t0ken"},
                                 "clusters": [], "scenarios": [], "resource_registry": []}, (self.SECRET,))
        for name in ("run.json", "report.html"):
            text = (self.dir / name).read_text(encoding="utf-8")
            self.assertNotIn("pl4nted", text)
            self.assertNotIn("t0ken", text)

    def test_registry_refuses_known_secrets(self):
        registry = ResourceRegistry(self.dir / "r.json", self.SECRET, known_secrets=(self.SECRET,))
        with self.assertRaises(OwnershipViolation):
            registry.initialize("a" * 32)

    def test_failed_evidence_write_does_not_change_memory(self):
        recorder = EvidenceRecorder(path=self.dir / "e.json")
        with patch("aistor_validation.evidence.atomic_write_json", side_effect=OSError):
            with self.assertRaises(OSError):
                recorder.add({"a": 1})
        self.assertEqual(recorder.records, [])


class ReportTests(TemporaryDirectoryTestCase):
    def test_html_matches_json_and_warns_about_simulation(self):
        engine = new_engine(self.dir, fake(fail_before={"DeleteBucket"}))
        engine.run()
        report = read_json(engine.output_dir / "run.json")
        page = (engine.output_dir / "report.html").read_text(encoding="utf-8")
        self.assertEqual(page, render_html(report))
        for text in (report["notice"], "documented_support_status", "RequestNotSent", "CLEANUP_FAILED",
                     "Clean pass: <strong>NO</strong>", "delete_object_removed_payload"):
            self.assertIn(text, page)

    def test_html_lists_requests_and_checks_in_order(self):
        engine = new_engine(self.dir, fake(fail_before={"DeleteBucket"}))
        engine.run()
        page = (engine.output_dir / "report.html").read_text(encoding="utf-8")
        steps = page[page.index("What was done, in order"):page.index("Access and policies")]
        positions = [steps.index(text) for text in (
            "<td>CreateBucket</td>", "aws s3api create-bucket", "<td>PutObject</td>", "<td>GetObject</td>",
            "Check: The content read back", "<td>DeleteObject</td>", "Check: The object is gone", "<td>DeleteBucket</td>",
        )]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('<tr class="error">', steps)  # the failed bucket delete
        self.assertIn("<code>s3:PutObject</code>", page)

    def test_every_scenario_says_what_it_is_about(self):
        self.assertTrue(all(scenario.about and scenario.limits for scenario in SCENARIOS.values()))
        self.assertIn(SCENARIOS[SCENARIO_ID].about, (self.finished_run() / "report.html").read_text(encoding="utf-8"))

    def test_html_shows_a_request_without_a_result_and_a_failed_check(self):
        report = read_json(self.finished_run() / "run.json")
        report["evidence"] = [e for e in report["evidence"] if (e["operation"], e["status"]) != ("PutObject", "SUCCESS")]
        check = next(e for e in report["evidence"] if e["operation"] == "Assertion")
        check["assertion"]["passed"] = False
        page = render_html(report)
        self.assertEqual(page.count("<td>no result recorded</td>"), 1)
        self.assertEqual(page.count("<td>FAILED</td>"), 1)

    def finished_run(self):
        engine = new_engine(self.dir)
        engine.run()
        return engine.output_dir

    def test_every_run_file_is_tagged_as_fake(self):
        engine = new_engine(self.dir)
        engine.run()
        for name in ("run-state.json", "registry.json", "evidence.json"):
            self.assertEqual(read_json(engine.output_dir / name)["execution_target"], "FAKE_ADAPTER", name)
        self.assertIn("SIMULATION ONLY", read_json(engine.output_dir / "run.json")["notice"])

    def test_html_is_escaped_everywhere(self):
        attack = "<script>alert('x')</script>"
        page = render_html({
            "notice": attack, "clean_pass": False,
            "run": {attack: attack, "reconciliations": [attack], "limits": {attack: attack}},
            "clusters": [{"alias": attack}],
            "scenarios": [{"scenario_id": attack, "cleanup_errors": [attack],
                           "assertions": [{"name": attack, "passed": False, "expected": attack, "observed": attack}]}],
            "resource_registry": [{"resource_type": attack, "name": attack, "state": attack}],
            "evidence": [
                {"operation": "GetObject", "resource_reference": f"{attack}/{attack}", "status": "ERROR",
                 "error_code": attack, "request_id": attack, "elapsed_ms": attack, "timestamp_utc": attack * 3},
                {"operation": attack, "resource_reference": attack, "status": "STARTED"},
                {"operation": attack, "resource_reference": attack, "status": attack},
                {"operation": "Assertion", "status": "FAILED", "assertion": {"name": attack, "passed": False}},
            ],
        })
        self.assertNotIn("<script", page)

    def test_non_fake_adapter_is_refused(self):
        adapter = fake()
        adapter.execution_target = "AISTOR"
        with self.assertRaises(ValueError):
            new_engine(self.dir, adapter)


class CommandLineTests(TemporaryDirectoryTestCase):
    KEY = "AKIA" + "SYNTHETIC0000000"  # synthetic, access-key-shaped

    def run_captured(self, command, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        arguments = [command, "--profile", str(PROFILE_PATH), "--output-dir", str(self.dir), *extra]
        if command == "reconcile" and "--run-id" not in extra:
            arguments += ["--run-id", "a"]
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(arguments)
        return code, json.loads(stdout.getvalue()), stdout.getvalue() + stderr.getvalue()

    def run_cli(self, command, *extra):
        stdout = io.StringIO()
        arguments = [command, "--profile", str(PROFILE_PATH), *extra]
        if command != "profile-digest":
            arguments += ["--output-dir", str(self.dir)]
        with redirect_stdout(stdout), redirect_stderr(io.StringIO()):
            code = cli.main(arguments)
        return code, json.loads(stdout.getvalue())

    def test_run_then_replay_and_bad_input(self):
        self.assertEqual(self.run_cli("run", "--run-id", "a")[0], 0)
        self.assertEqual(self.run_cli("run", "--run-id", "a")[0], 2)
        self.assertEqual(self.run_cli("run", "--run-id", "../x")[0], 2)
        self.assertEqual(self.run_cli("run", "--run-id", "")[0], 2)

    def test_identity_mismatch_is_reachable(self):
        code, output = self.run_cli("run", "--simulated-identity", "someone-else")
        self.assertEqual((code, output["reason"]), (1, "cluster_identity_mismatch"))

    def test_reconcile(self):
        self.assertEqual(self.run_cli("reconcile", "--run-id", "nope")[0], 2)
        adapter = PersistentFakeS3Adapter(
            self.dir / "fake-cluster.fake-cluster-a.json", cluster_identity="fake-deployment-a",
            faults=FakeFaults(interrupt_after={"PutObject"}),
        )
        with self.assertRaises(SimulatedInterruption):
            new_engine(self.dir, adapter, run_id="r").run()
        code, output = self.run_cli("reconcile", "--run-id", "r")
        self.assertEqual((code, output["cleanup_outcome"], output["observed_test_outcome"]),
                         (0, "SUCCEEDED", "INCONCLUSIVE"))
        self.assertEqual(self.run_cli("reconcile", "--run-id", "nope")[0], 2)
        self.assertFalse((self.dir / "nope").exists())

    def test_credential_shaped_input_is_refused_before_anything_is_created(self):
        for command, option in (("run", "--run-id"), ("reconcile", "--run-id"), ("run", "--simulated-identity")):
            for value in (self.KEY, f"x-{self.KEY}-y"):
                with self.subTest(command=command, option=option, value=value):
                    code, output, text = self.run_captured(command, option, value)
                    self.assertEqual(code, 2)
                    self.assertNotIn(self.KEY, text)
                    self.assertEqual(list(self.dir.iterdir()), [])
        with self.assertRaises(InvalidRunId):
            new_engine(self.dir, run_id=self.KEY)

    def test_report_paths_are_printed_as_given_except_recognized_credentials(self):
        # The redaction contract for paths: shapes are removed, ordinary labels are not detectable.
        for name, printed in (("private-looking-label", "private-looking-label"), (f"x-{self.KEY}-y", "x-[REDACTED]-y")):
            with self.subTest(name=name):
                code, output, text = self.run_captured("run", "--run-id", "a", "--output-dir", str(self.dir / name))
                self.assertEqual(code, 0)
                self.assertEqual(output["report_json"], str(self.dir / printed / "a" / "run.json"))
                self.assertEqual(output["report_html"], str(self.dir / printed / "a" / "report.html"))
                self.assertNotIn(self.KEY, text)
                self.assertTrue((self.dir / name / "a" / "run.json").is_file())

    def test_error_and_interruption_output_is_sanitized(self):
        # Bypass validation to prove that output is safe on its own.
        for error, expected in ((OSError("raw"), 3), (KeyboardInterrupt(), 130)):
            with self.subTest(error=type(error).__name__), patch.object(cli, "_dispatch", side_effect=error):
                code, output, text = self.run_captured("run", "--run-id", self.KEY)
                self.assertEqual((code, output["run_id"]), (expected, "[REDACTED]"))
                self.assertNotIn(self.KEY, text)

    def test_interrupted_profile_digest_exits_cleanly(self):
        with patch.object(cli, "_dispatch", side_effect=KeyboardInterrupt):
            self.assertEqual(self.run_cli("profile-digest")[0], 130)

    def test_argument_errors_are_sanitized(self):
        for extra in (["--settle-seconds", self.KEY], ["--run-id", "a", self.KEY]):
            stderr = io.StringIO()
            with self.subTest(extra=extra), redirect_stderr(stderr), self.assertRaises(SystemExit) as caught:
                cli.main(["reconcile", "--profile", "p", "--output-dir", "o", "--run-id", "a", *extra])
            self.assertEqual(caught.exception.code, 2)
            self.assertNotIn(self.KEY, stderr.getvalue())

    def test_framework_error_hides_raw_message(self):
        with patch.object(cli.RunEngine, "run", side_effect=OSError("raw-detail")):
            code, output = self.run_cli("run")
        self.assertEqual(code, 3)
        self.assertNotIn("raw-detail", json.dumps(output))

    def test_profile_digest_matches_attestation_contract(self):
        self.assertEqual(self.run_cli("profile-digest"), (0, {"profile_content_sha256": profile_content_sha256(PROFILE)}))

    def test_invalid_run_id_type(self):
        with self.assertRaises(InvalidRunId):
            new_engine(self.dir, run_id="-leading")


if __name__ == "__main__":
    unittest.main()
