"""The tool that interrupts the replication, against a fake mc, and how a test talks to it. No evidence about AIStor."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aistor_validation import outage
from aistor_validation.outage import OutageControl, OutageNotAsPlanned
from tests.test_fake_execution import ROOT

MC = """#!{python}
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
with (here / "calls").open("a") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
state, action = here / "state", sys.argv[3]
broken = here / f"broken-{{action}}"
if broken.exists():
    left = int(broken.read_text())
    if left:
        broken.write_text(str(left - 1))
        print("secret detail"); sys.exit(1)
if action in ("enable", "disable"):
    if (here / "slow").exists():
        time.sleep(0.5)
    if not (here / "ignored").exists():
        state.write_text(action + "d")
    print(json.dumps({{"status": "success"}}))
else:
    print(json.dumps({{"status": "success", "accessKey": sys.argv[5], "userStatus": state.read_text()}}))
"""


class ToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.bin = self.dir / "bin"
        self.bin.mkdir()
        (self.bin / "mc").write_text(MC.format(python=sys.executable))
        (self.bin / "mc").chmod(0o755)
        self.set("state", "enabled")
        self.control = self.dir / "control"
        patcher = patch.object(outage, "ANSWER_SECONDS", 10)
        patcher.start()
        self.addCleanup(patcher.stop)

    def set(self, name, text=""):
        (self.bin / name).write_text(text)

    def state(self):
        return (self.bin / "state").read_text()

    def start(self, *extra, ready=True):
        tool = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "tools/replication_outage.py"), "--cluster", "lab-b", "--control", str(self.control), *extra],
            env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(lambda: tool.poll() is None and tool.kill())
        self.addCleanup(tool.stdout.close)
        self.addCleanup(tool.stderr.close)
        control = OutageControl(self.control)
        deadline = time.monotonic() + 10
        while ready and not control.is_ready():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        return tool, control

    def finish(self, tool):
        code = tool.wait(30)
        said = tool.stderr.read() + tool.stdout.read()
        self.assertNotIn("secret detail", said)
        return code, said

    def test_disables_only_that_user_and_enables_it_again(self):
        tool, control = self.start()
        self.assertEqual(self.state(), "enabled")
        control.begin()
        self.assertEqual(self.state(), "disabled")
        self.assertFalse(control.is_ready())  # so no other run can use it
        control.end()
        self.assertEqual((self.state(), self.finish(tool)[0]), ("enabled", 0))
        calls = (self.bin / "calls").read_text().splitlines()
        self.assertEqual({call.split()[4] for call in calls}, {"avf-replica"})
        self.assertEqual([call.split()[2] for call in calls], ["info", "disable", "info", "enable", "info"])
        self.assertEqual(self.control.stat().st_mode & 0o777, 0o700)

    def test_ends_when_the_time_is_up(self):
        tool, control = self.start("--max-seconds", "1")
        control.begin()
        self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))
        with self.assertRaises(OutageNotAsPlanned):  # it was shorter than the test believes
            control.end()

    def test_a_signal_at_any_time_leaves_the_user_enabled(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            for delay in (None, 0.2, 0.7):  # None: only after it has begun; 0.2: while mc is at work
                with self.subTest(number=number, delay=delay):
                    self.control = self.dir / f"control-{number}-{delay}"
                    self.set("slow")
                    tool, control = self.start()
                    if delay is None:
                        control.begin()
                    else:
                        outage.create(self.control / "down.wanted")
                        time.sleep(delay)
                    tool.send_signal(number)
                    time.sleep(0.1)
                    tool.send_signal(number)  # someone is impatient
                    code, _ = self.finish(tool)
                    self.assertEqual((self.state(), code), ("enabled", 0))

    def test_ctrl_c_does_not_reach_mc(self):
        """A terminal sends it to the whole group."""
        self.set("slow")
        tool, control = self.start()
        control.begin()
        outage.create(self.control / "up.wanted")
        time.sleep(0.4)  # mc is enabling the user now
        os.killpg(tool.pid, signal.SIGINT)
        code, said = self.finish(tool)
        self.assertEqual((code, self.state()), (0, "enabled"))
        self.assertNotIn("failed", said)

    def test_signal_before_the_request_changes_nothing(self):
        tool, _ = self.start()
        tool.terminate()
        self.assertEqual(self.finish(tool)[0], 1)
        self.assertNotIn("able", (self.bin / "calls").read_text())

    def test_tries_again_to_enable(self):
        self.set("broken-enable", "2")
        tool, control = self.start()
        control.begin()
        control.end()
        self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))

    def test_says_loudly_if_the_user_stays_disabled(self):
        tool, control = self.start()
        control.begin()
        self.set("broken-enable", "99")
        outage.create(self.control / "up.wanted")
        code, said = self.finish(tool)
        self.assertEqual(code, 3)
        self.assertIn("mc admin user enable lab-b avf-replica", said)
        self.assertFalse((self.control / "up.done").exists())

    def test_disable_that_fails_is_undone_and_not_confirmed(self):
        for how in (("broken-disable", "99"), ("ignored", "")):
            with self.subTest(how), patch.object(outage, "ANSWER_SECONDS", 1):
                self.control = self.dir / f"control-{how[0]}"
                self.set(*how)
                tool, control = self.start()
                with self.assertRaises(OutageNotAsPlanned):
                    control.begin()
                self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))
                self.assertFalse((self.control / "down.done").exists())
                self.assertIn("enable", (self.bin / "calls").read_text().split())

    def test_refuses_before_any_change(self):
        for spoil in (lambda: self.set("state", "disabled"), lambda: self.set("state", "odd"), lambda: self.set("broken-info", "9"),
                      lambda: self.control.mkdir()):
            with self.subTest():
                self.set("state", "enabled")
                self.set("broken-info", "0")
                spoil()
                tool, _ = self.start(ready=False)
                self.assertEqual(self.finish(tool)[0], 2)
        for extra in (("--max-seconds", "0"), ("--max-seconds", "601"), ("--cluster", "-x"), ("--cluster", "a/b")):
            with self.subTest(extra):
                self.set("state", "enabled")
                self.set("broken-info", "0")
                self.control = self.dir / "never"
                tool, _ = self.start("=".join(extra), ready=False)
                self.assertEqual(self.finish(tool)[0], 2)
                self.assertFalse(self.control.exists())
        self.assertNotIn("able", (self.bin / "calls").read_text())


class ControlTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name) / "control"
        self.dir.mkdir(mode=0o700)

    def test_directory_must_be_private_and_unused(self):
        control = OutageControl(self.dir)
        self.assertFalse(control.is_ready())
        outage.create(self.dir / "ready")
        self.assertTrue(control.is_ready())
        self.dir.chmod(0o755)
        self.assertFalse(control.is_ready())
        self.dir.chmod(0o700)
        link = self.dir.parent / "link"
        link.symlink_to(self.dir)
        self.assertFalse(OutageControl(link).is_ready())
        outage.create(self.dir / "down.wanted")
        self.assertFalse(control.is_ready())

    def test_no_answer(self):
        control = OutageControl(self.dir)
        with patch.object(outage, "ANSWER_SECONDS", 0.2):
            control.end()  # nothing was begun, so nothing is asked
            self.assertEqual(list(self.dir.iterdir()), [])
            with self.assertRaises(OutageNotAsPlanned):
                control.begin()
            with self.assertRaises(OutageNotAsPlanned):
                control.end()
        self.assertEqual({path.name for path in self.dir.iterdir()}, {"down.wanted", "up.wanted"})


if __name__ == "__main__":
    unittest.main()
