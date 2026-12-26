import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from tools import readonly_admin_info_probe as admin_probe
from tools import readonly_cluster_probe as cluster_probe


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=("mc",), returncode=returncode, stdout=stdout, stderr=stderr)


class ReadonlyClusterProbeTests(unittest.TestCase):
    def test_origin_fingerprint_excludes_userinfo_path_and_query(self):
        first = cluster_probe.origin_fingerprint(
            json.dumps({"url": "https://alice:secret@EXAMPLE.com:443/private?token=abc"})
        )
        second = cluster_probe.origin_fingerprint(json.dumps({"url": "https://example.com/other"}))
        self.assertEqual(first, second)
        self.assertEqual(first, hashlib.sha256(b"https://example.com:443").hexdigest()[:16])

    def test_origin_fingerprint_rejects_malformed_or_non_origin_export(self):
        for raw in ("not json", "{}", json.dumps({"url": "/relative/path"})):
            with self.subTest(raw=raw):
                self.assertIsNone(cluster_probe.origin_fingerprint(raw))

    def test_error_categories_are_coarse_and_do_not_return_raw_error(self):
        self.assertEqual(cluster_probe.error_category("AccessDenied secret-value"), "authorization")
        self.assertEqual(cluster_probe.error_category("unrecognized secret-value"), "unknown")

    def test_probe_skips_s3_without_designated_credential_confirmation(self):
        export = completed(json.dumps({"url": "https://cluster.example.test", "accessKey": "never-report"}))
        with patch.object(cluster_probe, "run_mc", return_value=export) as run_mc:
            result, fingerprint = cluster_probe.probe("cl1miniossl", False)
        self.assertEqual(run_mc.call_args_list[0].args, ("alias", "export", "cl1miniossl"))
        self.assertEqual(run_mc.call_count, 1)
        self.assertFalse(result["list_buckets"]["attempted"])
        self.assertEqual(fingerprint, cluster_probe.origin_fingerprint(export.stdout))
        self.assertNotIn("never-report", repr(result))

    def test_probe_classifies_list_error_without_retaining_raw_output(self):
        export = completed(json.dumps({"url": "https://cluster.example.test", "secretKey": "never-report"}))
        with patch.object(cluster_probe, "run_mc", side_effect=[export, completed(stderr="AccessDenied never-report", returncode=1)]):
            result, _ = cluster_probe.probe("cl1miniossl", True)
        self.assertEqual(result["list_buckets"]["error_category"], "authorization")
        self.assertNotIn("never-report", repr(result))

    def test_probe_does_not_list_when_alias_export_fails(self):
        with patch.object(cluster_probe, "run_mc", return_value=completed(returncode=1)) as run_mc:
            result, fingerprint = cluster_probe.probe("cl1miniossl", True)
        self.assertIsNone(fingerprint)
        self.assertFalse(result["configured"])
        self.assertFalse(result["list_buckets"]["attempted"])
        self.assertEqual(run_mc.call_count, 1)

    def test_main_writes_only_sanitized_cluster_report(self):
        def fake_run_mc(*args):
            if args == ("--version",):
                return completed(stdout="mc version RELEASE.test")
            if args[:2] == ("alias", "export"):
                return completed(stdout=json.dumps({"url": "https://cluster.example.test", "secretKey": "never-report"}))
            if args[0] == "ls":
                return completed(stdout="private-bucket-name")
            self.fail(f"unexpected mc arguments: {args!r}")

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "cluster-report.json"
            stdout = io.StringIO()
            with patch.object(cluster_probe, "run_mc", side_effect=fake_run_mc), patch(
                "sys.argv",
                ["readonly_cluster_probe.py", "--confirm-designated-discovery-credentials", "--output", str(output_path)],
            ), redirect_stdout(stdout):
                self.assertEqual(cluster_probe.main(), 0)
            report_text = output_path.read_text(encoding="utf-8")
            self.assertNotIn("never-report", report_text)
            self.assertNotIn("private-bucket-name", report_text)
            self.assertIn('"credential_scope_attested_by_operator": true', report_text)
            self.assertNotIn("never-report", stdout.getvalue())


class ReadonlyAdminInfoProbeTests(unittest.TestCase):
    def test_collect_fields_sanitizes_build_topology_and_deployment_id(self):
        raw_deployment_id = "raw-private-deployment-id"
        raw = "\n".join(
            [
                json.dumps({"deploymentID": raw_deployment_id, "version": "RELEASE.test", "commitID": "build123"}),
                json.dumps({"servers": [{"drives": [{}, {}]}, {"drives": [{}]}]}),
            ]
        )
        summary = admin_probe.collect_fields(raw)
        self.assertEqual(summary["versions"], ["RELEASE.test"])
        self.assertEqual(summary["commit_ids"], ["build123"])
        self.assertEqual(summary["server_count"], 2)
        self.assertEqual(summary["drive_count"], 3)
        self.assertEqual(summary["deployment_id_fingerprints"], [hashlib.sha256(raw_deployment_id.encode()).hexdigest()[:16]])
        self.assertNotIn(raw_deployment_id, repr(summary))

    def test_collect_fields_tolerates_unparseable_output(self):
        summary = admin_probe.collect_fields("not-json")
        self.assertEqual(summary["json_records_parsed"], 0)
        self.assertIsNone(summary["server_count"])
        self.assertIsNone(summary["drive_count"])

    def test_probe_skips_admin_request_without_scope_confirmation(self):
        with patch.object(admin_probe, "run_admin_info") as run_info:
            result = admin_probe.probe("cl1miniossl", False)
        run_info.assert_not_called()
        self.assertFalse(result["attempted"])
        self.assertEqual(result["skipped_reason"], "admin_info_scope_not_confirmed")

    def test_probe_returns_only_sanitized_summary_on_success(self):
        raw_deployment_id = "do-not-emit"
        payload = json.dumps({"deploymentID": raw_deployment_id, "version": "RELEASE.test"})
        with patch.object(admin_probe, "run_admin_info", return_value=completed(stdout=payload)):
            result = admin_probe.probe("cl1miniossl", True)
        self.assertTrue(result["success"])
        self.assertNotIn(raw_deployment_id, repr(result))
        self.assertEqual(result["sanitized_info"]["versions"], ["RELEASE.test"])

    def test_probe_sanitizes_admin_errors(self):
        with patch.object(admin_probe, "run_admin_info", return_value=completed(stderr="AccessDenied never-report", returncode=1)):
            result = admin_probe.probe("cl1miniossl", True)
        self.assertEqual(result["error_category"], "authorization")
        self.assertNotIn("never-report", repr(result))

    def test_main_writes_only_sanitized_admin_report(self):
        raw_deployment_id = "never-report"
        payload = json.dumps({"deploymentID": raw_deployment_id, "version": "RELEASE.test"})
        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "admin-report.json"
            stdout = io.StringIO()
            with patch.object(admin_probe, "run_admin_info", return_value=completed(stdout=payload)), patch(
                "sys.argv",
                ["readonly_admin_info_probe.py", "--confirm-admin-info-read-only", "--output", str(output_path)],
            ), redirect_stdout(stdout):
                self.assertEqual(admin_probe.main(), 0)
            report_text = output_path.read_text(encoding="utf-8")
            self.assertNotIn(raw_deployment_id, report_text)
            self.assertIn('"admin_info_scope_attested_by_operator": true', report_text)
            self.assertNotIn(raw_deployment_id, stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
