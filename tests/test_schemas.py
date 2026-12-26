import copy
import unittest

from aistor_validation.registry import ResourceRegistry
from tests.schema_check import check_schema, errors
from tests.test_fake_execution import (
    ROOT,
    RUN_ID,
    FakeFaults,
    FakeS3Adapter,
    TemporaryDirectoryTestCase,
    new_engine,
    read_json,
)
from aistor_validation.fake_s3 import SimulatedInterruption


SCHEMAS = {path.name: read_json(path) for path in sorted((ROOT / "schemas").glob("*.json"))}
RUN_V1 = SCHEMAS["run-v1.schema.json"]
RUN_V2 = SCHEMAS["run-v2.schema.json"]
MANIFEST = SCHEMAS["manifest-v1.schema.json"]
TIME = "2026-12-26T12:00:00Z"
REFERENCE = {"url": "https://docs.example.com/page", "accessed_on": "2026-12-26", "applies_to": "example release"}


def change(document, path, value):
    """Return a copy with one value replaced; ``...`` removes it."""
    changed = copy.deepcopy(document)
    target = changed
    for key in path[:-1]:
        target = target[key]
    if value is ...:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return changed


def example_v2():
    """An invented, internally consistent report. It is not evidence of anything."""
    return {
        "schema_version": 2, "notice": None, "clean_pass": True,
        "run": {
            "run_id": "r", "run_status": "COMPLETED", "reason": "all_scenarios_finished", "execution_target": "AISTOR",
            "framework_version": "0", "client": None, "catalogue_revision": "1", "environment_name": "lab",
            "environment_profile_revision": "p1", "environment_profile_sha256": "a" * 64,
            "environment_disposition": "PRESERVATION_REQUIRED", "execution_profile": "smoke", "filters": [],
            "limits": {"max_concurrency": 1, "max_object_size_bytes": 1024, "request_timeout_seconds": 5},
            "change_reference": None, "ownership_marker": "m", "started_at_utc": TIME, "ended_at_utc": TIME,
            "cleanup_outcome": "SUCCEEDED", "reconciliations": [],
        },
        "clusters": [{
            "alias": "a", "expected_identity": "i", "observed_identity": "i", "identity_verification": "PASSED",
            "aistor_version": "v", "aistor_build": "b", "edition": None, "servers": 4, "drives": 16,
            "identity_provider": "BUILTIN", "kms_configured": False,
        }],
        "scenarios": [{
            "scenario_id": "S", "title": "t", "capability_ids": ["C"], "operations": ["PutObject"],
            "cluster_aliases": ["a"], "test_identity_aliases": ["tenant"],
            "documented_support_status": "DOCUMENTED_SUPPORTED", "documented_support_reference": REFERENCE,
            "observed_test_outcome": "PASS", "reason": "assertions_passed",
            "aws_parity": "SAME", "aws_parity_reference": REFERENCE, "cleanup_outcome": "SUCCEEDED",
            "cleanup_errors": [], "retained_resource_reasons": [],
            "assertions": [{"name": "n", "passed": True, "expected": 1, "observed": 1}],
            "permission_preflight": "PASSED", "required_permissions": [], "missing_permissions": [],
            "attempts": 1, "started_at_utc": TIME, "ended_at_utc": TIME, "evidence_ids": ["e"], "resource_ids": [],
        }],
        "evidence": [{
            "evidence_id": "e", "scenario_id": "S", "timestamp_utc": TIME, "operation": "PutObject",
            "cluster_alias": "a", "resource_reference": "r", "status": "SUCCESS", "http_status": 200,
        }],
        "resource_registry": [],
    }


class SchemaTests(TemporaryDirectoryTestCase):
    def test_schemas_use_only_checked_keywords(self):
        self.assertEqual(set(SCHEMAS), {"run-v1.schema.json", "run-v2.schema.json", "manifest-v1.schema.json"})
        for name, schema in SCHEMAS.items():
            with self.subTest(name=name):
                check_schema(schema)
        with self.assertRaises(ValueError):
            check_schema({"properties": {"x": {"maxLength": 3}}})

    def test_registry_states_match_the_code(self):
        for schema in (RUN_V1, RUN_V2):
            allowed = schema["$defs"]["resource"]["properties"]["state"]["enum"]
            self.assertEqual(set(allowed), ResourceRegistry.STATES)

    def test_real_reports_match_version_2(self):
        cases = {
            "PASS": {},
            "FAIL": {"corrupt": {"body"}},
            "ERROR": {"crash_with": {"HeadObject": RuntimeError("x")}},
            "INCONCLUSIVE": {"fail_before": {"PutObject"}},
            "CLEANUP": {"product_error": {"DeleteBucket"}},
        }
        for label, faults in cases.items():
            with self.subTest(label=label):
                adapter = FakeS3Adapter(cluster_identity="fake-deployment-a", faults=FakeFaults(**faults))
                new_engine(self.dir / label, adapter).run()
                report = read_json(self.dir / label / RUN_ID / "run.json")
                self.assertEqual(errors(report, RUN_V2), [])
                if label == "CLEANUP":
                    self.assertEqual(report["run"]["cleanup_outcome"], "FAILED")
                else:
                    self.assertEqual(report["scenarios"][0]["observed_test_outcome"], label)

    def test_refused_and_reconciled_reports_match_version_2(self):
        new_engine(self.dir / "identity", FakeS3Adapter(cluster_identity="other")).run()
        denied = FakeS3Adapter(cluster_identity="fake-deployment-a", permissions=set())
        new_engine(self.dir / "denied", denied).run()
        adapter = FakeS3Adapter(
            cluster_identity="fake-deployment-a", faults=FakeFaults(interrupt_after={"PutObject"})
        )
        with self.assertRaises(SimulatedInterruption):
            new_engine(self.dir / "killed", adapter).run()
        new_engine(self.dir / "killed", adapter).reconcile_and_cleanup()
        for label in ("identity", "denied", "killed"):
            with self.subTest(label=label):
                report = read_json(self.dir / label / RUN_ID / "run.json")
                self.assertEqual(errors(report, RUN_V2), [])
        self.assertTrue(report["run"]["reconciliations"])

    def test_real_report_drift_is_refused(self):
        new_engine(self.dir).run()
        report = read_json(self.dir / RUN_ID / "run.json")
        for path, value in (
            (("schema_version",), 1),
            (("schema_version",), True),
            (("run", "extra"), 1),
            (("run", "reason"), ...),
            (("scenarios", 0, "observed_test_outcome"), "OK"),
            (("run", "started_at_utc"), "yesterday"),
        ):
            with self.subTest(path=path, value=value):
                self.assertTrue(errors(change(report, path, value), RUN_V2))

    def test_version_2_keeps_results_independent(self):
        example = example_v2()
        self.assertEqual(errors(example, RUN_V2), [])
        example["clean_pass"] = False
        scenario = ("scenarios", 0)
        for path, value in (
            (("run", "run_status"), "CANCELLED"),
            (("run", "cleanup_outcome"), "UNKNOWN"),
            ((*scenario, "observed_test_outcome"), "FAIL"),
            ((*scenario, "aws_parity"), "DIFFERENT"),
            ((*scenario, "cleanup_outcome"), "FAILED"),
        ):
            with self.subTest(path=path):
                self.assertEqual(errors(change(example, path, value), RUN_V2), [])

    def test_version_2_refuses_contradictions(self):
        example = example_v2()
        scenario = ("scenarios", 0)
        for path, value in (
            (("run", "run_status"), "CANCELLED"),  # still claims a clean pass
            (("run", "run_status"), ...),
            (("run", "cleanup_outcome"), "UNKNOWN"),
            (("run", "execution_target"), "FAKE_ADAPTER"),  # without the simulation notice
            (("scenarios",), []),
            ((*scenario, "aws_parity"), ...),
            ((*scenario, "aws_parity"), "UNSUPPORTED"),  # AIStor documents it as supported
            ((*scenario, "aws_parity_reference"), None),
            ((*scenario, "documented_support_reference"), None),
            ((*scenario, "evidence_ids"), []),
            ((*scenario, "assertions"), []),
            ((*scenario, "assertions", 0, "passed"), False),
            ((*scenario, "observed_test_outcome"), "FAIL"),
            ((*scenario, "cleanup_outcome"), "RETAINED_INTENTIONALLY"),
        ):
            with self.subTest(path=path, value=value):
                self.assertTrue(errors(change(example, path, value), RUN_V2))

    def test_manifest_contract(self):
        new_engine(self.dir).run()
        self.assertEqual(errors(read_json(self.dir / RUN_ID / "manifest.json"), MANIFEST), [])
        manifest = {
            "schema_version": 1, "run_id": "r", "run_status": "COMPLETED", "cleanup_outcome": "SUCCEEDED",
            "framework_version": "0", "catalogue_revision": "1", "created_at_utc": TIME,
            "previous_manifest_sha256": None,
            "files": [{"path": "run.json", "size_bytes": 1, "sha256": "a" * 64}],
        }
        self.assertEqual(errors(manifest, MANIFEST), [])
        entry = ("files", 0)
        for path, value in (
            ((*entry, "path"), "../run.json"),
            ((*entry, "path"), "/etc/passwd"),
            ((*entry, "path"), "manifest.json"),
            ((*entry, "sha256"), "A" * 64),
            ((*entry, "size_bytes"), -1),
            (("files",), []),
            (("previous_manifest_sha256",), "short"),
        ):
            with self.subTest(path=path, value=value):
                self.assertTrue(errors(change(manifest, path, value), MANIFEST))


if __name__ == "__main__":
    unittest.main()
