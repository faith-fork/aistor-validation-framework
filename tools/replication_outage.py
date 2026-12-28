#!/usr/bin/env python3
"""Interrupt the replication for a test, on its request, and end the interruption again whatever happens.

    .venv/bin/python tools/no_internet.py --profile <profile> --outage-tool -- \\
        --cluster <alias of the second cluster> --control <new directory>

It disables the user avf-replica, with which the first cluster delivers its copies, and enables it again. It can touch
no other user. ``--cluster`` is an administrator's mc alias. Start it first, then the test with --outage-control and the
same directory. The interruption ends when the test asks, after --max-seconds, or when this tool is stopped, also by a
closed terminal. Only kill -9, kill -STOP or a crash of this host can leave the user disabled without a word.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aistor_validation.outage import EARLY, READY, create  # noqa: E402


USER = "avf-replica"
ATTEMPTS = 5
LATE_SECONDS = 15  # a request to disable that got no clear answer could still take effect
_stopped = False  # a signal only sets this, so that it can never skip the step that enables the user again
_answer_seconds = 20


class Failed(Exception):
    pass


def mc(action: str, cluster: str) -> str:
    """Its output can hold details of the cluster, so it is never shown."""
    try:
        result = subprocess.run(["mc", "admin", "user", action, cluster, USER, "--json"], capture_output=True, text=True,
                                errors="replace", stdin=subprocess.DEVNULL, timeout=_answer_seconds,
                                start_new_session=True)  # Ctrl-C must not reach mc
    except Exception:  # whatever it is, the user must still be enabled again
        raise Failed(f"mc admin user {action} gave no answer") from None
    if result.returncode:
        raise Failed(f"mc admin user {action} failed")
    return result.stdout


def status(cluster: str) -> str:
    try:
        answer = json.loads(mc("info", cluster))
        if answer["accessKey"] == USER and answer["userStatus"] in ("enabled", "disabled"):
            return answer["userStatus"]
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise Failed("the state of the user is not clear")


def switch(cluster: str, action: str) -> None:
    mc(action, cluster)
    if status(cluster) != f"{action}d":
        raise Failed(f"the user is not {action}d")


def enable(cluster: str, watch_seconds: float) -> bool:
    """Until it is so, and for ``watch_seconds`` again if that does not last."""
    deadline, failures, good = time.monotonic() + watch_seconds, 0, False
    while True:
        try:
            if not good or status(cluster) != "enabled":
                switch(cluster, "enable")
            good = True
        except Failed as exc:
            say(str(exc))
            good = False
            failures += 1
            if failures >= ATTEMPTS and time.monotonic() >= deadline:
                return False
        if good and time.monotonic() >= deadline:
            return True
        time.sleep(1 if good else min(2 ** failures, 10))


def say(text: str) -> None:
    """The terminal may be gone. That must never stop this tool."""
    try:
        print(text, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        sys.stderr = open(os.devnull, "w")


def wait(path: Path, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not path.exists():
        if _stopped or time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


def stop(*_: object) -> None:
    global _stopped
    _stopped = True


def interrupt(cluster: str, control: Path, max_seconds: int) -> int:
    unclear, asked, enabled = True, False, False
    try:
        switch(cluster, "disable")
        unclear = False
        create(control / "down.done")
        say(f"{USER} is disabled")
        asked = wait(control / "up.wanted", max_seconds)
        if not asked:
            say("stopped" if _stopped else "the time is up; the interruption ends without a request")
    except (Failed, OSError) as exc:
        say(f"failed: {exc if isinstance(exc, Failed) else 'the control directory cannot be used'}")
    finally:
        if not asked:
            _note(control / EARLY)  # before the user is enabled, so that the test cannot miss it
        enabled = enable(cluster, LATE_SECONDS if unclear else 0)
    if not enabled:
        say(f"{USER} MAY STILL BE DISABLED. Run: mc admin user enable {cluster} {USER}")
        return 3
    _note(control / "up.done")
    say(f"{USER} is enabled again")
    return 0


def _note(path: Path) -> None:
    try:
        create(path)
    except OSError:
        pass


def main() -> int:
    global _answer_seconds
    parser = argparse.ArgumentParser(description=f"Disable {USER} when a test asks for it, and enable it again whatever happens")
    parser.add_argument("--cluster", required=True, help="administrator's mc alias of the second cluster")
    parser.add_argument("--control", type=Path, required=True, help="directory to create; name it in --outage-control too")
    parser.add_argument("--max-seconds", type=int, default=180, help="longest interruption")
    parser.add_argument("--wait-seconds", type=int, default=1200, help="how long to wait for the request")
    parser.add_argument("--answer-seconds", type=int, default=20, help="how long each mc command may take")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", args.cluster) or not 1 <= args.max_seconds <= 600:
        say("refused: --cluster must be a plain alias, and --max-seconds between 1 and 600")
        return 2
    _answer_seconds = args.answer_seconds
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, stop)
    for number in (signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):  # a suspended tool could not end anything
        signal.signal(number, signal.SIG_IGN)
    try:
        if status(args.cluster) != "enabled":
            raise Failed("the user is not enabled")
        args.control.mkdir(mode=0o700)
        create(args.control / READY)
        alive = open(args.control / READY, "rb")
        fcntl.flock(alive, fcntl.LOCK_EX | fcntl.LOCK_NB)  # kept until this process ends: the test checks it
    except (Failed, OSError) as exc:
        say(f"failed: {exc if isinstance(exc, Failed) else 'the control directory cannot be used'}")
        return 2
    say(f"ready; {USER} is enabled")
    if not wait(args.control / "down.wanted", args.wait_seconds):
        say("stopped or nobody asked; nothing was changed")
        return 1
    return interrupt(args.cluster, args.control, args.max_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
