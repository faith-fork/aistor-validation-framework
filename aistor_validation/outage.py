"""How a test asks for an interruption of the replication, and for its end.

The framework may not interrupt anything itself: that needs an administrator. ``tools/replication_outage.py`` does it on
request. The two talk through empty files in one private directory:

    ready        the tool runs and nothing is interrupted
    down.wanted  the test asks for the interruption       down.done  it has begun
    up.wanted    the test asks for its end                up.done    it is over
    ended.early  the tool ends it without being asked, or could not begin it

The tool holds a lock on ``ready`` as long as it runs.
"""

from __future__ import annotations

import fcntl
import os
import stat
import time
from pathlib import Path

from .errors import AdapterError


ANSWER_SECONDS = 60.0
READY, EARLY = "ready", "ended.early"


class OutageNotAsPlanned(AdapterError):
    """The interruption did not begin, did not end, or did not stop the copies. That says nothing about the product."""

    code = "OutageNotAsPlanned"
    category = "outage"


def create(path: Path) -> None:
    """A new empty private file. Never follows a link or replaces a file."""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))


class OutageControl:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self._asked = False

    def is_ready(self) -> bool:
        """The directory is private, and the tool waits in it for its first request."""
        try:
            return os.listdir(self.directory) == [READY] and self.is_running()
        except OSError:
            return False

    def is_running(self) -> bool:
        try:
            status = os.lstat(self.directory)
            if not (stat.S_ISDIR(status.st_mode) and status.st_uid == os.geteuid() and not status.st_mode & 0o077):
                return False
            with open(self.directory / READY, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as file:
                fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return False  # nobody holds the lock, so the tool is gone
        except BlockingIOError:
            return True
        except OSError:
            return False

    def begin(self) -> None:
        self._asked = True  # first: if anything below fails, the end is still asked for
        self._ask("down")

    def end(self, *, wait: bool = True) -> None:
        """Without ``wait`` only the request is made."""
        if self._asked:
            self._ask("up", wait)

    def _ask(self, what: str, wait: bool = True) -> None:
        self._not_early()
        try:
            create(self.directory / f"{what}.wanted")
        except OSError:
            raise OutageNotAsPlanned("the request could not be made") from None
        if what == "up":
            self._asked = False
        if not wait:
            return
        deadline = time.monotonic() + ANSWER_SECONDS
        while not (self.directory / f"{what}.done").exists():
            if time.monotonic() > deadline:
                raise OutageNotAsPlanned("the tool did not answer")
            time.sleep(0.1)
            if what == "down":
                self._not_early()
        self._not_early()  # it could have ended by itself just before it was asked to

    def _not_early(self) -> None:
        if (self.directory / EARLY).exists():
            raise OutageNotAsPlanned("the tool ended the interruption by itself")
