import importlib.util
import socket
import unittest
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
                    "https://[::ffff:8.8.8.8]", "https://0.0.0.0", ""):
            with self.subTest(bad), self.assertRaises(ValueError):
                guard.cluster_addresses(profile("https://10.0.0.9", bad), hosts)
        with self.assertRaises(ValueError):
            guard.cluster_addresses(profile(), hosts)

    def test_nothing_starts_when_the_block_does_not_work(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            self.assertFalse(guard.blocked(port))
            with patch("sys.argv", ["x", "--inside", str(port), "run-all"]), patch("os.execv") as start:
                self.assertEqual(guard.main(), 2)
            start.assert_not_called()
        self.assertFalse(guard.blocked(port))  # nothing listens: refused by the host, not by the block


if __name__ == "__main__":
    unittest.main()
