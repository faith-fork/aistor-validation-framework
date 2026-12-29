"""How a test asks for changes to a user, a group and policies that exist only for this run.

The framework may not make such changes itself: they need an administrator. ``tools/identity_changes.py`` makes them. The two
talk through files in one private directory, which must be in memory because it holds the new user's secret:

    ready             the tool runs and has changed nothing yet
    03.join-group.wanted  the test asks for its third step, by a name from STEPS and nothing else
    03.join-group.done    it is made: when, and what the test needs to know
    ended.early       the tool stops without being asked, or a step failed; it then removes everything it made

The tool holds a lock on ``ready`` as long as it runs.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from .credentials import Credentials
from .errors import AdapterError
from .outage import EARLY, OutageControl, create
from .registry import CHANGE_IDENT


STEPS = (
    "create", "give-group-full", "give-group-no-delete", "take-group-no-delete", "give-user-full", "take-user-full", "join-group",
    "leave-group", "disable-group", "make-full-read-only", "new-key", "disable-key", "delete-key", "revoke-temporary", "new-secret",
    "disable-user", "enable-user", "remove-user", "finish",
)
STEP_SECONDS = 300.0  # the tool asks for several things at the start and at the end
FINISH_SECONDS = 900.0  # it watches for three minutes after an unclear answer
IDENT = CHANGE_IDENT  # 40 random bits, chosen by the tool


class IdentityNotAsPlanned(AdapterError):
    """A change was not made, or its cleanup was not confirmed. That says nothing about the product."""

    code = "IdentityNotAsPlanned"
    category = "identity"


def user_name(ident: str) -> str:
    return f"avf-chg-{ident}"


class IdentityControl(OutageControl):
    """``ident`` is known after the first step. All names come from it."""

    def __init__(self, directory: Any):
        super().__init__(directory)
        self.ident = ""
        self._number = 0
        self._broken = False
        self._started = False

    def ask(self, step: str) -> dict[str, Any]:
        """Until the step is made. The answer says when: ``made_at`` is of time.monotonic, which all programs of a host share."""
        name = self._want(step)
        deadline = time.monotonic() + (FINISH_SECONDS if step == "finish" else STEP_SECONDS)
        while True:
            answer = self._read(f"{name}.done")
            if answer is not None:
                return answer
            self.still_as_asked()
            if time.monotonic() > deadline:
                self._broken = True
                raise IdentityNotAsPlanned("the tool did not make the change")
            time.sleep(0.05)

    def still_as_asked(self) -> None:
        """Ask this after each look at the cluster. The tool says that it ends before it removes anything, so nothing that
        was seen before this passes can come from its cleanup.
        """
        if (self.directory / EARLY).exists() or not self.is_running():
            self._broken = True
            raise IdentityNotAsPlanned("the tool ended by itself")

    def login(self, answer: dict[str, Any]) -> Credentials:
        """A new credential of this run's user, or of its access key."""
        try:
            access, secret, ident = answer["access_key"], answer["secret_key"], answer["ident"]
            good = IDENT.fullmatch(ident) and ident == (self.ident or ident) and re.fullmatch(rf"{user_name(ident)}([0-9]{{2}})?", access)
            if not good or not re.fullmatch(r"[A-Za-z0-9+/=_-]{16,128}", secret):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise IdentityNotAsPlanned("the tool's answer could not be understood") from None
        self.ident = ident
        return Credentials(access, secret)

    def finish(self, *, wait: bool = True) -> str:
        """Whether everything is gone, and whether other users, groups and policies are as before: "same" or "different"."""
        if not self._started:
            return "not started"
        if not wait or self._broken:
            if self.is_running():  # also after a step that took too long: the user must not stay until the tool's time is up
                self._want("finish")
            raise IdentityNotAsPlanned("the end was not confirmed")
        return str(self.ask("finish").get("lists"))

    def _want(self, step: str) -> str:
        if step not in STEPS:
            raise ValueError("unknown step")
        self._started = True  # first: if anything below fails, the end is still asked for
        name = f"{self._number + 1:02}.{step}"
        try:
            create(self.directory / f"{name}.wanted")
        except OSError:
            self._broken = True
            raise IdentityNotAsPlanned("the request could not be made") from None
        self._number += 1
        return name

    def _read(self, name: str) -> dict[str, Any] | None:
        try:
            with open(self.directory / name, "rb", opener=lambda path, flags: os.open(path, flags | os.O_NOFOLLOW)) as file:
                answer = json.loads(file.read(65536))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            answer = None
        if not isinstance(answer, dict):
            self._broken = True
            raise IdentityNotAsPlanned("the tool's answer could not be understood")
        return answer
