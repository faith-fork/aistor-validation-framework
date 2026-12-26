import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from aistor_validation.config import ProfileError, validate_profile
from aistor_validation.engine import RunConflict, RunEngine
from aistor_validation.evidence import EvidenceRecorder
from aistor_validation.fake_s3 import FakeFaults, FakeS3Adapter, SimulatedInterruption
from aistor_validation.registry import OwnershipViolation


ROOT = Path(__file__).resolve().parents[1]
PROFILE = json.loads((ROOT / "examples/fake-environment.json").read_text(encoding="utf-8"))
PROFILE_HASH = hashlib.sha256(
    (ROOT / "examples/fake-environment.json").read_bytes()
).hexdigest()


def new_engine(directory, *, profile=None, adapter=None, run_id="run123456789abcde"):
    selected = copy.deepcopy(profile if profile is not None else PROFILE)
    target_identity = selected["environment"]["clusters"][0]["expected_identity"]
    return RunEngine(
        profile=selected,
        profile_sha256=PROFILE_HASH,
        adapter=adapter or FakeS3Adapter(cluster_identity=target_identity),
        output_root=directory,
        run_id=run_id,
    )


class EnvironmentProfileTests(unittest.TestCase):
    def test_example_profile_validates_two_distinct_targets_and_references(self):
        validate_profile(copy.deepcopy(PROFILE))

    def test_disposable_profile_requires_positive_operator_attestation(self):
        profile = copy.deepcopy(PROFILE)
        profile["environment"]["environment_disposition"] = "DISPOSABLE"
        with self.assertRaises(ProfileError):
            validate_profile(profile)
        profile["environment"]["disposable_attestation"] = {
            "attested_by": "operator-alias",
            "attested_at_utc": "2026-12-26T00:00:00Z",
            "profile_revision": profile["environment"]["profile_revision"],
            "no_customer_data_or_preservation_workloads": True,
        }
        validate_profile(profile)
        profile["environment"]["profile_revision"] = "changed-profile"
        with self.assertRaises(ProfileError):
            validate_profile(profile)

    def test_profile_rejects_literal_credential_material(self):
        profile = copy.deepcopy(PROFILE)
        profile["environment"]["clusters"][0]["credentials"]["tenant"] = "AKIA-example-secret"
        with self.assertRaises(ProfileError):
            validate_profile(profile)

    def test_profile_rejects_high_risk_execution_in_phase_1a(self):
        profile = copy.deepcopy(PROFILE)
        profile["environment"]["high_risk_scenarios_enabled"] = True
        with self.assertRaises(ProfileError):
            validate_profile(profile)


class FakeExecutionTests(unittest.TestCase):
    def test_same_run_id_cannot_be_used_concurrently_or_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            first = new_engine(directory)
            second = new_engine(directory)
            with first._exclusive_run_lock():
                with self.assertRaises(RunConflict):
                    second.run()
            first.run()
            with self.assertRaises(RunConflict):
                new_engine(directory).run()

    def test_crud_scenario_cleans_owned_resources_and_writes_json_html(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = new_engine(directory)
            result = engine.run()
            self.assertEqual(result["observed_test_outcome"], "PASS")
            self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
            self.assertEqual(result["documented_support_status"], "UNKNOWN")
            self.assertEqual(result["permission_preflight"], "PASSED_FAKE_SIMULATION")
            self.assertEqual(result["cluster_identity_preflight"], "PASSED_FAKE_SIMULATION")
            self.assertEqual(engine.adapter.buckets, set())
            self.assertEqual(engine.adapter.objects, {})
            report = json.loads((engine.output_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(report["run"]["execution_target"], "FAKE_ADAPTER")
            self.assertEqual(report["run"]["observed_test_outcome"], "PASS")
            self.assertTrue((engine.output_dir / "report.html").is_file())
            self.assertEqual(
                {record["state"] for record in report["resource_registry"]},
                {"DELETE_CONFIRMED"},
            )
            self.assertEqual(
                [item["operation"] for item in report["evidence"] if item["operation"] in {
                    "CreateBucket", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket"
                }],
                ["CreateBucket", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket"],
            )

    def test_wrong_cluster_identity_aborts_before_any_fake_request(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(cluster_identity="unexpected-deployment")
            engine = new_engine(directory, adapter=adapter)
            result = engine.run()
            self.assertEqual(result["observed_test_outcome"], "INCONCLUSIVE")
            self.assertEqual(result["reason"], "cluster_identity_mismatch")
            self.assertEqual(adapter.operations, [])

    def test_insufficient_permissions_skip_before_resource_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            permissions = set(FakeS3Adapter.REQUIRED_PERMISSIONS) - {"s3:PutObject"}
            adapter = FakeS3Adapter(cluster_identity="fake-deployment-a", permissions=permissions)
            result = new_engine(directory, adapter=adapter).run()
            self.assertEqual(result["observed_test_outcome"], "SKIPPED")
            self.assertEqual(result["missing_permissions"], ["s3:PutObject"])
            self.assertEqual(adapter.buckets, set())

    def test_request_failure_is_reported_and_owned_resources_are_cleaned(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(
                cluster_identity="fake-deployment-a",
                faults=FakeFaults(fail_before={"GetObject"}),
            )
            result = new_engine(directory, adapter=adapter).run()
            self.assertEqual(result["observed_test_outcome"], "FAIL")
            self.assertEqual(result["cleanup_outcome"], "SUCCEEDED")
            self.assertEqual(adapter.buckets, set())
            self.assertEqual(adapter.objects, {})

    def test_runner_interruption_leaves_intent_and_recovery_keeps_persisted_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(
                cluster_identity="fake-deployment-a",
                faults=FakeFaults(interrupt_after={"PutObject"}),
            )
            engine = new_engine(directory, adapter=adapter)
            with self.assertRaises(SimulatedInterruption):
                engine.run()
            bucket_record, object_record = engine.registry.ordered_records()
            self.assertEqual(bucket_record["state"], "CREATE_CONFIRMED")
            self.assertEqual(object_record["state"], "CREATE_INTENT")
            self.assertIn(bucket_record["name"], adapter.buckets)
            self.assertTrue(adapter.resource_exists("object", object_record["name"]))

            restarted = new_engine(directory, adapter=adapter)
            cleanup_outcome, errors = restarted.reconcile_and_cleanup()
            self.assertEqual((cleanup_outcome, errors), ("SUCCEEDED", []))
            self.assertTrue(all(record["state"] == "DELETE_CONFIRMED" for record in restarted.registry.ordered_records()))
            self.assertEqual(adapter.buckets, set())
            recovered = json.loads((restarted.output_dir / "run.json").read_text(encoding="utf-8"))["run"]
            self.assertEqual(recovered["observed_test_outcome"], "INCONCLUSIVE")
            self.assertEqual(recovered["cleanup_outcome"], "SUCCEEDED")
            report = json.loads((restarted.output_dir / "run.json").read_text(encoding="utf-8"))
            self.assertIn("CreateBucket", {record["operation"] for record in report["evidence"]})

    def test_interrupted_cleanup_is_reconciled_without_repeating_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(
                cluster_identity="fake-deployment-a",
                faults=FakeFaults(interrupt_after={"DeleteBucket"}),
            )
            engine = new_engine(directory, adapter=adapter)
            with self.assertRaises(SimulatedInterruption):
                engine.run()
            bucket_record = next(record for record in engine.registry.ordered_records() if record["resource_type"] == "bucket")
            self.assertEqual(bucket_record["state"], "DELETE_INTENT")
            self.assertFalse(adapter.resource_exists("bucket", bucket_record["name"]))

            restarted = new_engine(directory, adapter=adapter)
            cleanup_outcome, errors = restarted.reconcile_and_cleanup()
            self.assertEqual((cleanup_outcome, errors), ("SUCCEEDED", []))
            self.assertEqual(restarted.registry.assert_owned(
                cluster_alias="fake-cluster-a",
                cluster_identity="fake-deployment-a",
                resource_type="bucket",
                name=bucket_record["name"],
            )["state"], "DELETE_CONFIRMED")
            recovered = json.loads((restarted.output_dir / "run.json").read_text(encoding="utf-8"))["run"]
            self.assertEqual(recovered["observed_test_outcome"], "PASS")
            self.assertEqual(recovered["cleanup_outcome"], "SUCCEEDED")

    def test_recovery_refuses_changed_cluster_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(
                cluster_identity="fake-deployment-a",
                faults=FakeFaults(interrupt_after={"CreateBucket"}),
            )
            original = new_engine(directory, adapter=adapter)
            with self.assertRaises(SimulatedInterruption):
                original.run()
            bucket = original.registry.ordered_records()[0]["name"]
            changed_target = FakeS3Adapter(cluster_identity="other-deployment")
            restarted = new_engine(directory, adapter=changed_target)
            with self.assertRaises(RunConflict):
                restarted.reconcile_and_cleanup()
            self.assertIn(bucket, adapter.buckets)

    def test_cleanup_refuses_unregistered_resource(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(cluster_identity="fake-deployment-a")
            adapter.create_bucket("unregistered-bucket")
            engine = new_engine(directory, adapter=adapter)
            unregistered = {
                "resource_id": "fake-cluster-a:bucket:unregistered-bucket",
                "resource_type": "bucket",
                "name": "unregistered-bucket",
            }
            with self.assertRaises(OwnershipViolation):
                engine.cleanup_resource(unregistered)
            self.assertIn("unregistered-bucket", adapter.buckets)

    def test_registry_with_out_of_scope_resource_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            run_id = "run123456789abcde"
            output_dir = Path(directory) / run_id
            output_dir.mkdir()
            record = {
                "resource_id": "fake-cluster-a:bucket:customer-bucket",
                "run_id": run_id,
                "cluster_alias": "fake-cluster-a",
                "cluster_identity": "fake-deployment-a",
                "scenario_id": "S3-OBJ-CRUD-FAKE-001",
                "resource_type": "bucket",
                "name": "customer-bucket",
                "cleanup_action": "s3:DeleteBucket",
                "state": "CREATE_CONFIRMED",
            }
            (output_dir / "registry.json").write_text(
                json.dumps({"schema_version": 1, "run_id": run_id, "resources": [record]}),
                encoding="utf-8",
            )
            with self.assertRaises(OwnershipViolation):
                new_engine(directory, run_id=run_id)

    def test_secret_headers_known_values_and_signed_url_values_are_redacted(self):
        evidence = EvidenceRecorder(known_secrets=("literal-secret-value",))
        evidence.add(
            {
                "headers": {
                    "Authorization": "Bearer literal-secret-value",
                    "X-Amz-Security-Token": "session-secret-value",
                    "X-Amz-Credential": "key-id-and-scope",
                    "x-request-id": "request-safe-123",
                },
                "url": "https://user:pass@storage.example/object?X-Amz-Signature=signed-value&part=1#fragment-secret",
            }
        )
        encoded = json.dumps(evidence.records)
        for secret in (
            "literal-secret-value",
            "session-secret-value",
            "key-id-and-scope",
            "signed-value",
            "user:pass",
            "fragment-secret",
        ):
            self.assertNotIn(secret, encoded)
        self.assertIn("request-safe-123", encoded)
        self.assertIn("[REDACTED]", encoded)

    def test_secret_bearing_evidence_is_sanitized_before_report_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = new_engine(directory)
            engine.evidence.add(
                {
                    "operation": "synthetic-evidence-test",
                    "headers": {"Authorization": "Bearer must-not-appear"},
                    "url": "https://alice:password@fake.example/object?X-Amz-Signature=must-not-appear",
                }
            )
            engine.run()
            report_text = (engine.output_dir / "run.json").read_text(encoding="utf-8")
            self.assertNotIn("must-not-appear", report_text)
            self.assertNotIn("alice:password", report_text)

    def test_pass_and_cleanup_failure_are_reported_independently(self):
        with tempfile.TemporaryDirectory() as directory:
            adapter = FakeS3Adapter(
                cluster_identity="fake-deployment-a",
                faults=FakeFaults(fail_before={"DeleteBucket"}),
            )
            engine = new_engine(directory, adapter=adapter)
            result = engine.run()
            self.assertEqual(result["observed_test_outcome"], "PASS")
            self.assertEqual(result["cleanup_outcome"], "FAILED")
            report = json.loads((engine.output_dir / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(report["run"]["observed_test_outcome"], "PASS")
            self.assertEqual(report["run"]["cleanup_outcome"], "FAILED")
            self.assertEqual(len(adapter.buckets), 1)


if __name__ == "__main__":
    unittest.main()
