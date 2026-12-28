#!/usr/bin/env python3
"""Interrupt the replication for a test, on its request, and always end the interruption again.

    .venv/bin/python tools/replication_outage.py --cluster <alias of the second cluster> --control <new directory>

It disables the user avf-replica, with which the first cluster delivers its copies, and enables it again. It can touch
no other user. ``--cluster`` is an administrator's mc alias. Start it first, then the test with --outage-control and the
same directory. The interruption ends when the test asks, after --max-seconds, or when this tool is stopped. Only a
kill -9 or a crash of this host can leave the user disabled; the tool then cannot say so.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aistor_validation.outage import READY, create  # noqa: E402


USER = "avf-replica"
ATTEMPTS = 5
_stopped = False  # a signal only sets this, so that it can never skip the step that enables the user again


class Failed(Exception):
    pass


def mc(action: str, cluster: str) -> str:
    """Its output can hold details of the cluster, so it is never shown."""
    try:
        result = subprocess.run(["mc", "admin", "user", action, cluster, USER, "--json"], capture_output=True, text=True, timeout=20,
                                start_new_session=True)  # Ctrl-C must not reach mc
    except (OSError, subprocess.TimeoutExpired):
        raise Failed(f"mc admin user {action} gave no answer") from None
    if result.returncode:
        raise Failed(f"mc admin user {action} failed")
    return result.stdout


def status(cluster: str) -> str:
    try:
        answer = json.loads(mc("info", cluster))
        if answer["accessKey"] == USER and answer["userStatus"] in ("enabled", "disabled"):
            return answer["userStatus"]
    except (ValueError, KeyError, TypeError):
        pass
    raise Failed("the state of the user is not clear")


def switch(cluster: str, action: str) -> None:
    mc(action, cluster)
    if status(cluster) != f"{action}d":
        raise Failed(f"the user is not {action}d")


def enable(cluster: str) -> bool:
    for attempt in range(ATTEMPTS):
        try:
            switch(cluster, "enable")
            return True
        except Failed as exc:
            say(str(exc))
            time.sleep(min(2 ** attempt, 10) if attempt + 1 < ATTEMPTS else 0)
    return False


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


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


def main() -> int:
    parser = argparse.ArgumentParser(description=f"Disable {USER} when a test asks for it, and always enable it again")
    parser.add_argument("--cluster", required=True, help="administrator's mc alias of the second cluster")
    parser.add_argument("--control", type=Path, required=True, help="directory to create; name it in --outage-control too")
    parser.add_argument("--max-seconds", type=int, default=180, help="longest interruption")
    parser.add_argument("--wait-seconds", type=int, default=1200, help="how long to wait for the request")
    args = parser.parse_args()
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", args.cluster) or not 1 <= args.max_seconds <= 600:
        say("refused: --cluster must be a plain alias, and --max-seconds between 1 and 600")
        return 2
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, stop)
    touched = False
    try:
        if status(args.cluster) != "enabled":
            raise Failed("the user is not enabled")
        args.control.mkdir(mode=0o700)
        create(args.control / READY)
        say(f"ready; {USER} is enabled")
        if not wait(args.control / "down.wanted", args.wait_seconds):
            say("stopped or nobody asked; nothing was changed")
            return 1
        touched = True
        switch(args.cluster, "disable")
        create(args.control / "down.done")
        say(f"{USER} is disabled")
        if not wait(args.control / "up.wanted", args.max_seconds):
            say("stopped" if _stopped else "the time is up; the interruption ends without a request")
    except (Failed, OSError) as exc:
        say(f"failed: {exc if isinstance(exc, Failed) else 'the control directory cannot be used'}")
        if not touched:
            return 2
    if not enable(args.cluster):
        say(f"{USER} MAY STILL BE DISABLED. Run: mc admin user enable {args.cluster} {USER}")
        return 3
    try:
        create(args.control / "up.done")
    except OSError:
        pass
    say(f"{USER} is enabled again")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
