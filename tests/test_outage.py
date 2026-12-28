"""The tool that interrupts the replication, against a fake mc, and how a test talks to it. No evidence about AIStor."""

import fcntl
import os
import pty
import signal
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from contextlib import suppress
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
if (here / f"hangs-{{action}}").exists():
    time.sleep(60)
if (here / f"bytes-{{action}}").exists():
    state.write_text(action + "d")
    sys.stdout.buffer.write(b"\\xff\\xfe"); sys.exit(0)
if (here / f"late-{{action}}").exists():  # it fails, but takes effect a little later
    import subprocess
    subprocess.Popen([sys.executable, "-c", f"import time; time.sleep(3); open({{str(state)!r}}, 'w').write({{action + 'd'!r}})"],
                     start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    sys.exit(1)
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
    print(json.dumps({{"status": "success", "accessKey": "someone" if (here / "other").exists() else sys.argv[5], "userStatus": state.read_text()}}))
"""


TOOL = ROOT / "tools/replication_outage.py"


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

    def start(self, *extra, ready=True, stderr=subprocess.PIPE, terminal=False, new_session=True):
        def own_terminal():
            os.setsid()
            fcntl.ioctl(stderr, termios.TIOCSCTTY, 0)

        tool = subprocess.Popen(
            [sys.executable, "-B", str(TOOL), "--cluster", "lab-b", "--control", str(self.control), "--late-seconds", "6", *extra],
            env={**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}"}, stdout=subprocess.DEVNULL, stderr=stderr, text=True,
            **({"preexec_fn": own_terminal} if terminal else {"start_new_session": True} if new_session else {"process_group": 0}))
        self.addCleanup(lambda: tool.poll() is None and tool.kill())
        if tool.stderr:
            self.addCleanup(tool.stderr.close)
        control = OutageControl(self.control)
        deadline = time.monotonic() + 10
        while ready and not control.is_ready():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        return tool, control

    def finish(self, tool):
        code = tool.wait(30)
        said = "" if tool.stderr.closed else tool.stderr.read()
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

    def test_end_that_was_asked_for_while_the_tool_ends_it_by_itself(self):
        self.set("slow")
        tool, control = self.start("--max-seconds", "1")
        control.begin()
        deadline = time.monotonic() + 10
        while not (self.control / "ended.early").exists():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        real, looks = control._not_early, []
        with patch.object(control, "_not_early", lambda: looks.append(1) or len(looks) == 1 or real()), self.assertRaises(OutageNotAsPlanned):
            control.end()  # its first look was just before the tool ended the interruption
        self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))

    def test_a_signal_at_any_time_leaves_the_user_enabled(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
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

    def test_lost_terminal_or_pipe(self):
        for how in ("terminal", "pipe"):
            for number in (signal.SIGINT, None):  # None: the end is asked for as usual
                with self.subTest(how=how, number=number):
                    self.control = self.dir / f"control-{how}-{number}"
                    self.set("broken-enable", "1")  # so that it has something to say before the user is enabled
                    ours, theirs = pty.openpty() if how == "terminal" else os.pipe()
                    tool, control = self.start(stderr=theirs, terminal=how == "terminal")
                    os.close(theirs)
                    control.begin()
                    self.assertEqual(self.state(), "disabled")
                    os.close(ours)
                    if how == "pipe" and number:
                        tool.send_signal(number)
                    elif how == "pipe":
                        control.end()
                    self.assertEqual((tool.wait(30), self.state()), (0, "enabled"))

    def test_ctrl_z_does_not_suspend_it(self):
        tool, control = self.start("--max-seconds", "2", new_session=False)  # the kernel ignores Ctrl-Z in a session of its own
        control.begin()
        tool.send_signal(signal.SIGTSTP)
        self.addCleanup(lambda: tool.poll() is None and tool.send_signal(signal.SIGCONT))
        self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))

    def test_answer_that_is_not_text(self):
        """Only the state that is read afterwards counts."""
        self.set("bytes-disable")
        tool, control = self.start()
        control.begin()
        self.assertEqual(self.state(), "disabled")
        control.end()
        self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))

    def test_mc_that_hangs(self):
        self.set("hangs-disable")
        tool, _ = self.start("--answer-seconds", "2")
        outage.create(self.control / "down.wanted")
        code, said = self.finish(tool)
        self.assertEqual((code, self.state()), (0, "enabled"))
        self.assertIn("gave no answer", said)

    def test_disable_that_takes_effect_late_is_undone(self):
        self.set("late-disable")
        tool, _ = self.start()
        outage.create(self.control / "down.wanted")
        code, said = self.finish(tool)
        self.assertEqual((code, self.state()), (0, "enabled"))
        self.assertGreater((self.bin / "calls").read_text().count("user enable"), 1)
        self.assertIn("Check the user again later", said)

    def test_unclear_disable_is_watched_for_minutes(self):
        self.assertRegex(TOOL.read_text(), r'"--late-seconds", type=int, default=180')

    def test_stopped_terminal_or_full_pipe_holds_up_nothing(self):
        """Ctrl-S, or a reader that does not read: writing then blocks instead of failing."""
        for how in ("terminal", "pipe"):
            for end in ("time", "signal", "request"):
                with self.subTest(how=how, end=end):
                    self.control = self.dir / f"control-{how}-{end}"
                    ours, theirs = pty.openpty() if how == "terminal" else os.pipe()
                    tool, control = self.start("--max-seconds", "2" if end == "time" else "60", stderr=theirs, terminal=how == "terminal")
                    if how == "terminal":
                        termios.tcflow(theirs, termios.TCOOFF)
                    else:
                        os.set_blocking(theirs, False)
                        with suppress(BlockingIOError):
                            while True:
                                os.write(theirs, b"x" * 4096)
                        os.set_blocking(theirs, True)  # the tool shares this setting
                    control.begin()
                    self.assertEqual(self.state(), "disabled")
                    if end == "signal":
                        tool.send_signal(signal.SIGTERM)
                    elif end == "request":
                        control.end()
                    self.assertEqual((tool.wait(15), self.state()), (0, "enabled"))
                    os.close(ours)
                    os.close(theirs)

    def test_end_that_could_not_be_announced_is_not_called_as_planned(self):
        """The disk is full just when the tool ends the interruption by itself."""
        tool, control = self.start("--max-seconds", "2")
        control.begin()
        self.control.chmod(0o700)
        (self.control / "ended.early").symlink_to(self.dir / "nowhere")  # so that it cannot be created
        self.assertEqual((self.finish(tool)[0], self.state()), (0, "enabled"))
        self.assertFalse((self.control / "up.done").exists())
        with patch.object(outage, "ANSWER_SECONDS", 0.5), self.assertRaises(OutageNotAsPlanned):
            control.end()

    def test_limit_for_each_answer_is_checked(self):
        for seconds in ("0", "61"):
            tool, _ = self.start("--answer-seconds", seconds, ready=False)
            self.assertEqual(self.finish(tool)[0], 2)

    def test_answer_about_another_user_is_refused(self):
        self.set("other")
        tool, _ = self.start(ready=False)
        self.assertEqual(self.finish(tool)[0], 2)

    def test_tool_that_is_gone_is_not_ready(self):
        tool, control = self.start()
        tool.kill()
        tool.wait(10)
        self.assertTrue((self.control / "ready").exists())
        self.assertFalse(control.is_ready())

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
        self.assertFalse(control.is_ready())  # nobody holds the lock
        with open(self.dir / "ready", "rb") as alive:
            fcntl.flock(alive, fcntl.LOCK_EX)
            self.check_ready(control)

    def check_ready(self, control):
        self.assertTrue(control.is_ready())
        with patch("os.geteuid", return_value=os.geteuid() + 1):
            self.assertFalse(control.is_ready())
        self.dir.chmod(0o755)
        self.assertFalse(control.is_ready())
        self.dir.chmod(0o700)
        link = self.dir.parent / "link"
        link.symlink_to(self.dir)
        self.assertFalse(OutageControl(link).is_ready())
        outage.create(self.dir / "down.wanted")
        self.assertFalse(control.is_ready())

    def test_request_never_replaces_or_follows_anything(self):
        victim = self.dir.parent / "victim"
        for spoil in (lambda path: path.touch(), lambda path: path.symlink_to(victim)):
            path = self.dir / "down.wanted"
            spoil(path)
            with self.assertRaises(OutageNotAsPlanned):
                OutageControl(self.dir).begin()
            path.unlink()
        self.assertFalse(victim.exists())

    def test_end_without_waiting(self):
        control = OutageControl(self.dir)
        with patch.object(outage, "ANSWER_SECONDS", 0.2), self.assertRaises(OutageNotAsPlanned):
            control.begin()
        with patch.object(outage, "ANSWER_SECONDS", 60):
            started = time.monotonic()
            control.end(wait=False)
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue((self.dir / "up.wanted").exists())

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
