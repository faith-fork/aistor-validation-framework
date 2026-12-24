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


class IAMInventoryGenerationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = json.loads(SOURCE_PATH.read_text(encoding="utf-8"))
        cls.provenance = json.loads(
            (ROOT / "data/aws-service-reference/s3.provenance.json").read_text(encoding="utf-8")
        )

    def test_snapshot_checksum_matches_provenance(self):
        digest = hashlib.sha256(SOURCE_PATH.read_bytes()).hexdigest()
        self.assertEqual(digest, self.provenance["sha256"])
        self.assertTrue(self.provenance["retrieved_at_utc"].endswith("Z"))

    def test_generated_outputs_are_reproducible(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output_dir = Path(temp_dir)
            write_outputs(SOURCE_PATH, output_dir, OPERATION_MATRIX_PATH)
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
        self.assertEqual(sum(rows[name]["mapping_status"] == "VERIFIED" for name in matrix_names), 103)
        self.assertEqual(sum(rows[name]["mapping_status"] == "UNCERTAIN" for name in matrix_names), 16)
        self.assertTrue(all(rows[name]["in_operation_matrix"] == "True" for name in matrix_names))

    def test_mapping_status_does_not_infer_missing_authorizers(self):
        _, mappings = normalize(self.source)
        by_name = {item["operation"]: item for item in mappings}
        self.assertEqual(by_name["PutObject"]["mapping_status"], "VERIFIED")
        self.assertIn("s3:PutObject", by_name["PutObject"]["iam_actions"])
        self.assertEqual(by_name["GetPart"]["mapping_status"], "UNCERTAIN")
        self.assertTrue(by_name["GetPart"]["uncertainty_reason"])

    def test_inventory_contains_actions_resources_conditions_and_dependencies(self):
        inventory, _ = normalize(self.source)
        self.assertEqual(len(inventory["actions"]), len(self.source["Actions"]))
        self.assertEqual(len(inventory["resources"]), len(self.source["Resources"]))
        self.assertEqual(len(inventory["condition_keys"]), len(self.source["ConditionKeys"]))
        self.assertTrue(all("dependent_actions" in action for action in inventory["actions"]))
        permission_only = {action["name"] for action in inventory["actions"] if action["action_kind"] == "PERMISSION_ONLY"}
        self.assertIn("AllowVendedLogDeliveryForResource", permission_only)
        self.assertTrue(all("api_operations" in action for action in inventory["actions"]))


if __name__ == "__main__":
    unittest.main()
