import importlib.util
import io
import json
import os
import socket
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from tests.test_fake_execution import ROOT

spec = importlib.util.spec_from_file_location("no_internet", ROOT / "tools/no_internet.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


def profile(*endpoints):
    return {"environment": {"clusters": [{"endpoint": endpoint} for endpoint in endpoints]}}


class NoInternetTests(unittest.TestCase):
    def test_only_private_cluster_addresses(self):
        hosts = "10.0.0.5 other s3.lab.example # s3.old.example\n8.8.8.8 public.example\n"
        self.assertEqual(guard.cluster_addresses(profile("https://S3.lab.example:9000", "https://10.0.0.9"), hosts),
                         ["10.0.0.5", "10.0.0.9"])
        for bad in ("https://public.example", "https://8.8.8.8", "https://s3.old.example", "https://unknown.example",
                    "https://[::ffff:8.8.8.8]", "https://0.0.0.0", "", "https://224.0.0.1", "https://127.0.0.1", "https://169.254.1.1",
                    "https://[2002:808:808::1]", "https://[2001:0:808:808::1]"):
            with self.subTest(bad), self.assertRaises(guard.Refused):
                guard.cluster_addresses(profile("https://10.0.0.9", bad), hosts)
        with self.assertRaises(guard.Refused):
            guard.cluster_addresses(profile(), hosts)

    def test_nothing_starts_when_the_block_does_not_work(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            self.assertFalse(guard.blocked(port))
            with patch("sys.argv", ["x", "--inside", str(port), "0", "framework", "run-all"]), patch("os.execv") as start:
                self.assertEqual(guard.main(), 2)
            start.assert_not_called()
        self.assertFalse(guard.blocked(port))  # nothing listens: refused by the host, not by the block

    def test_listener_is_closed_before_the_command_starts(self):
        listener = socket.create_server(("127.0.0.1", 0))
        number = listener.detach()
        with patch("sys.argv", ["x", "--inside", "1", str(number), "framework", "run-all"]), patch("os.execv", side_effect=SystemExit) as start, \
                patch.object(guard, "blocked", return_value=True), self.assertRaises(SystemExit):
            guard.main()
        self.assertEqual(start.call_args.args[1][1:], ["-m", "aistor_validation", "run-all"])
        with self.assertRaises(OSError):
            os.fstat(number)

    def test_outage_tool_runs_inside_the_block_too(self):
        with patch("sys.argv", ["x", "--inside", "1", "0", "outage", "--cluster", "lab-b"]), patch("os.execv", side_effect=SystemExit) as start, \
                patch("os.close"), patch.object(guard, "blocked", return_value=True), self.assertRaises(SystemExit):
            guard.main()
        self.assertEqual(start.call_args.args[1][1:], [str(ROOT / "tools/replication_outage.py"), "--cluster", "lab-b"])
        self.assertEqual(guard.PROGRAMS["identity"], [str(ROOT / "tools/identity_changes.py")])
        for extra, program in ((("--outage-tool",), "outage"), (("--identity-tool",), "identity"), ((), "framework")):
            _, start, _ = self.started(json.dumps(profile("https://10.0.0.9")), *extra)
            command = start.call_args.args[1]
            self.assertIn("IPAddressDeny=any", command)
            self.assertEqual(command[-2:], [program, "runner-id"])

    def started(self, content, *extra):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            path.write_text(content)
            errors = io.StringIO()
            with patch("sys.argv", ["x", "--profile", str(path), *extra, "--", "runner-id"]), patch("os.execvp") as start, \
                    redirect_stderr(errors):
                code = guard.main()
        return code, start, errors.getvalue()

    def test_everything_is_denied_except_the_cluster(self):
        _, start, _ = self.started(json.dumps(profile("https://10.0.0.9")))
        command = start.call_args.args[1]
        self.assertIn("IPAddressDeny=any", command)
        self.assertEqual([c for c in command if "Allow" in c], ["-pIPAddressAllow=10.0.0.9"])

    def test_damaged_profile_is_refused_without_details(self):
        for content in ("[]", "{}", "secret-text", '{"environment": {"clusters": [1]}}', '{"environment": null}'):
            with self.subTest(content):
                code, start, errors = self.started(content)
                self.assertEqual((code, start.called), (2, False))
                self.assertEqual(errors, "refused: the profile or /etc/hosts cannot be used\n")


if __name__ == "__main__":
    unittest.main()
