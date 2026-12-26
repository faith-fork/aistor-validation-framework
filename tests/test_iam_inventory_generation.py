import csv
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tools.generate_iam_inventory import normalize, parse_operation_matrix, write_outputs


ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / "data/aws-service-reference/s3.json"
GENERATED_DIR = ROOT / "generated/iam"
OPERATION_MATRIX_PATH = ROOT / "docs/capability-inventory/aws-s3-operation-matrix.md"
PERMISSION_ONLY_EVIDENCE_PATH = ROOT / "data/aws-service-reference/s3-permission-only-evidence.json"
EXPLICIT_PERMISSION_ONLY_ACTIONS = {"InitiateReplication", "PauseReplication"}
MATRIX_UNCERTAIN_OPERATIONS = {
    "CreateSession",
    "DeleteObjectAnnotation",
    "GetBucketAbac",
    "GetBucketDefaultStorageClass",
    "GetObjectAnnotation",
    "GetPart",
    "ListDirectoryBuckets",
    "ListObjectAnnotations",
    "PutBucketAbac",
    "PutBucketDefaultStorageClass",
    "PutBucketNotification",
    "PutObjectAnnotation",
    "RenameObject",
    "UpdateBucketMetadataAnnotationTableConfiguration",
    "UpdateObjectEncryption",
    "WriteGetObjectResponse",
}


class IAMInventoryGenerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = json.loads(SOURCE_PATH.read_text(encoding="utf-8"))
        cls.provenance = json.loads(
            (ROOT / "data/aws-service-reference/s3.provenance.json").read_text(encoding="utf-8")
        )
        cls.permission_only_evidence = json.loads(PERMISSION_ONLY_EVIDENCE_PATH.read_text(encoding="utf-8"))

    def test_snapshot_sha256_matches_provenance_sidecar(self):
        digest = hashlib.sha256(SOURCE_PATH.read_bytes()).hexdigest()
        self.assertEqual(digest, self.provenance["sha256"])
        self.assertTrue(self.provenance["retrieved_at_utc"].endswith("Z"))

    def test_generated_outputs_are_reproducible(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            write_outputs(SOURCE_PATH, output_dir, OPERATION_MATRIX_PATH, PERMISSION_ONLY_EVIDENCE_PATH)
            for name in ("s3-iam-inventory.json", "s3-api-operation-iam-mapping.csv"):
                self.assertEqual((GENERATED_DIR / name).read_bytes(), (output_dir / name).read_bytes())

    def test_every_source_operation_has_one_mapping_row(self):
        mapping_path = GENERATED_DIR / "s3-api-operation-iam-mapping.csv"
        with mapping_path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), len(self.source["Operations"]))
        self.assertEqual(
            {row["operation"] for row in rows},
            {operation["Name"] for operation in self.source["Operations"]},
        )
        self.assertEqual(len(rows), len({row["operation"] for row in rows}))

    def test_current_operation_matrix_is_fully_accounted_for(self):
        matrix_names = parse_operation_matrix(OPERATION_MATRIX_PATH)
        with (GENERATED_DIR / "s3-api-operation-iam-mapping.csv").open(encoding="utf-8", newline="") as stream:
            rows = {row["operation"]: row for row in csv.DictReader(stream)}
        self.assertEqual(len(matrix_names), 119)
        self.assertTrue(matrix_names.issubset(rows))
        self.assertEqual(sum(rows[name]["mapping_status"] == "AWS_PUBLISHED" for name in matrix_names), 103)
        self.assertEqual(sum(rows[name]["mapping_status"] == "UNCERTAIN" for name in matrix_names), 16)
        self.assertTrue(all(rows[name]["in_operation_matrix"] == "True" for name in matrix_names))
        self.assertEqual(
            {name for name in matrix_names if rows[name]["mapping_status"] == "UNCERTAIN"},
            MATRIX_UNCERTAIN_OPERATIONS,
        )
        for name in MATRIX_UNCERTAIN_OPERATIONS:
            source_operation = next(item for item in self.source["Operations"] if item["Name"] == name)
            self.assertNotIn("AuthorizedActions", source_operation, name)
            self.assertEqual(rows[name]["uncertainty_reason"], "AWS source has no S3 AuthorizedActions entry for this operation")

    def test_generator_refuses_a_matrix_that_loses_or_repeats_rows(self):
        text = OPERATION_MATRIX_PATH.read_text(encoding="utf-8")
        row = next(line for line in text.splitlines(keepends=True) if line.startswith("| CopyObject |"))
        for label, damaged in (
            ("removed", ""),
            ("misspelled status", row.replace("DOCUMENTED_SUPPORTED", "DOCUMENTED_SUPORTED")),
            ("missing leading pipe", row[2:]),
            ("extra space", row.replace("| CopyObject |", "|  CopyObject |")),
            ("repeated", row + row),
            ("not in AWS snapshot", row.replace("CopyObject", "CopyObjectt")),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                matrix = Path(directory) / "matrix.md"
                output = Path(directory) / "out"
                matrix.write_text(text.replace(row, damaged), encoding="utf-8")
                with self.assertRaises(ValueError):
                    write_outputs(SOURCE_PATH, output, matrix, PERMISSION_ONLY_EVIDENCE_PATH)
                self.assertFalse(output.exists())

    def test_every_operation_mapping_matches_source_authorized_actions(self):
        _, mappings = normalize(
            self.source, self.permission_only_evidence, parse_operation_matrix(OPERATION_MATRIX_PATH)
        )
        generated = {mapping["operation"]: mapping for mapping in mappings}
        self.assertEqual(set(generated), {operation["Name"] for operation in self.source["Operations"]})
        for operation in self.source["Operations"]:
            with self.subTest(operation=operation["Name"]):
                authorizers = operation.get("AuthorizedActions", [])
                expected_s3 = sorted(
                    {f"s3:{item['Name']}" for item in authorizers if item.get("Service") == "s3"}
                )
                expected_other = sorted(
                    {f"{item.get('Service', 'unknown')}:{item['Name']}" for item in authorizers if item.get("Service") != "s3"}
                )
                mapping = generated[operation["Name"]]
                self.assertEqual(mapping["aws_published_authorizers"], expected_s3)
                self.assertEqual(mapping["other_service_authorizers"], expected_other)
                self.assertEqual(
                    mapping["mapping_status"], "AWS_PUBLISHED" if expected_s3 else "UNCERTAIN"
                )
                if not expected_s3:
                    reason = (
                        "AWS source lists authorizers only for other services"
                        if expected_other
                        else "AWS source has no S3 AuthorizedActions entry for this operation"
                    )
                    self.assertEqual(mapping["uncertainty_reason"], reason)
                else:
                    self.assertEqual(mapping["uncertainty_reason"], "")
                self.assertEqual(mapping["minimum_permissions_status"], "UNKNOWN")
                self.assertEqual(mapping["minimum_required_actions"], [])

    def test_copy_object_multi_action_and_non_s3_authorizers_are_preserved(self):
        _, mappings = normalize(
            self.source, self.permission_only_evidence, parse_operation_matrix(OPERATION_MATRIX_PATH)
        )
        mapping = next(item for item in mappings if item["operation"] == "CopyObject")
        self.assertGreater(len(mapping["aws_published_authorizers"]), 1)
        self.assertIn("s3:GetObject", mapping["aws_published_authorizers"])
        self.assertIn("s3:PutObject", mapping["aws_published_authorizers"])
        self.assertIn("s3-object-lambda:PutObject", mapping["other_service_authorizers"])
        self.assertEqual(mapping["minimum_permissions_status"], "UNKNOWN")
        self.assertEqual(mapping["minimum_required_actions"], [])

    def test_inventory_contains_actions_resources_conditions_and_dependencies(self):
        inventory, _ = normalize(self.source, self.permission_only_evidence)
        self.assertEqual(len(inventory["actions"]), len(self.source["Actions"]))
        self.assertEqual(len(inventory["resources"]), len(self.source["Resources"]))
        self.assertEqual(len(inventory["condition_keys"]), len(self.source["ConditionKeys"]))
        self.assertTrue(all("dependent_actions" in action for action in inventory["actions"]))
        self.assertTrue(all("api_operations" in action for action in inventory["actions"]))

    def test_supported_by_is_preserved_for_every_action(self):
        inventory, _ = normalize(self.source, self.permission_only_evidence)
        source_actions = {action["Name"]: action for action in self.source["Actions"]}
        generated_actions = {action["name"]: action for action in inventory["actions"]}
        self.assertEqual(set(generated_actions), set(source_actions))
        for name, source_action in source_actions.items():
            with self.subTest(action=name):
                self.assertEqual(generated_actions[name]["supported_by"], source_action["SupportedBy"])

    def test_explicit_permission_only_evidence_is_complete_and_applied(self):
        self.assertEqual(set(self.permission_only_evidence["actions"]), EXPLICIT_PERMISSION_ONLY_ACTIONS)
        self.assertEqual(self.permission_only_evidence["source_url"], "https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html")
        self.assertTrue(self.permission_only_evidence["section"])
        self.assertTrue(self.permission_only_evidence["retrieved_at_utc"].endswith("Z"))
        inventory, _ = normalize(self.source, self.permission_only_evidence)
        by_name = {action["name"]: action for action in inventory["actions"]}
        self.assertEqual(
            {name for name, action in by_name.items() if action["action_kind"] == "PERMISSION_ONLY"},
            EXPLICIT_PERMISSION_ONLY_ACTIONS,
        )
        self.assertEqual(by_name["InitiateReplication"]["action_kind"], "PERMISSION_ONLY")
        self.assertEqual(by_name["PauseReplication"]["action_kind"], "PERMISSION_ONLY")

    def test_permission_only_evidence_matches_dated_page_capture(self):
        directory = SOURCE_PATH.parent
        evidence = json.loads((directory / "s3-permission-only-evidence.json").read_text(encoding="utf-8"))
        capture = json.loads((directory / "s3-permission-only-capture.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(evidence["actions"]), sorted(row["action"] for row in capture["rows"]))
        self.assertEqual((evidence["source_url"], evidence["section"]), (capture["source_url"], capture["section"]))

    def test_every_action_classification_follows_mapping_and_explicit_evidence(self):
        inventory, _ = normalize(self.source, self.permission_only_evidence)
        by_name = {action["name"]: action for action in inventory["actions"]}
        mapped_names = {
            authorizer["Name"]
            for operation in self.source["Operations"]
            for authorizer in operation.get("AuthorizedActions", [])
            if authorizer.get("Service") == "s3"
        }
        for source_action in self.source["Actions"]:
            name = source_action["Name"]
            with self.subTest(action=name):
                expected = (
                    "HAS_OPERATION_MAPPING"
                    if name in mapped_names
                    else "PERMISSION_ONLY"
                    if name in EXPLICIT_PERMISSION_ONLY_ACTIONS
                    else "NO_OPERATION_MAPPING"
                )
                self.assertEqual(by_name[name]["action_kind"], expected)
        self.assertEqual(by_name["GetBucketAbac"]["action_kind"], "NO_OPERATION_MAPPING")
        self.assertEqual(by_name["AllowVendedLogDeliveryForResource"]["action_kind"], "NO_OPERATION_MAPPING")


if __name__ == "__main__":
    unittest.main()
