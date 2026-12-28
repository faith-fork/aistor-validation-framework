"""How a test asks for an interruption of the replication, and for its end.

The framework may not interrupt anything itself: that needs an administrator. ``tools/replication_outage.py`` does it on
request. The two talk through empty files in one private directory:

    ready        the tool runs and nothing is interrupted
    down.wanted  the test asks for the interruption       down.done  it has begun
    up.wanted    the test asks for its end                up.done    it is over
"""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

from .errors import AdapterError


ANSWER_SECONDS = 60.0
READY = "ready"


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
            status = os.lstat(self.directory)
            return (stat.S_ISDIR(status.st_mode) and status.st_uid == os.geteuid() and not status.st_mode & 0o077
                    and os.listdir(self.directory) == [READY])
        except OSError:
            return False

    def begin(self) -> None:
        self._asked = True  # first: if anything below fails, the end is still asked for
        self._ask("down")

    def end(self) -> None:
        if self._asked:
            self._asked = False
            if (self.directory / "up.done").exists():
                raise OutageNotAsPlanned("the interruption ended before the test asked for it")
            self._ask("up")

    def _ask(self, what: str) -> None:
        try:
            create(self.directory / f"{what}.wanted")
        except OSError:
            raise OutageNotAsPlanned("the request could not be made") from None
        deadline = time.monotonic() + ANSWER_SECONDS
        while not (self.directory / f"{what}.done").exists():
            if time.monotonic() > deadline:
                raise OutageNotAsPlanned("the tool did not answer")
            time.sleep(0.1)
