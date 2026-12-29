#!/usr/bin/env python3
"""Make and change one user, one group and two policies for a test, on its request, and remove them whatever happens.

    .venv/bin/python tools/no_internet.py --profile <profile> --identity-tool -- \\
        --profile <profile> --cluster <its alias> --control <new directory under /run>

It uses the administrator's mc alias that has the cluster's name. Start it first, then the test with --identity-control and
the same directory. The test can ask only for the steps in STEPS below. It cannot name a user or send a policy: every name
comes from ten random digits that this tool chooses, and a policy can only have one of the three texts below. If one of the names exists
already, nothing is made.

Everything is removed when the test asks, after --max-seconds, when a step fails, or when this tool is stopped, also by a
closed terminal. After kill -9 or a crash of the host, run it with --finish instead of --control: it removes what its own record
names, and nothing else. Until then the user can reach only the test bucket of its run.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import IO, Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from aistor_validation.atomicio import atomic_write_json, durable_unlink  # noqa: E402
from aistor_validation.config import ProfileError, load_profile  # noqa: E402
from aistor_validation.identity import IDENT, user_name  # noqa: E402
from aistor_validation.outage import EARLY, READY, create  # noqa: E402
from replication_outage import _write, say  # noqa: E402  its neighbour; a stopped or closed terminal never holds it up


RECORDS = Path("/root/.config/aistor-validation/identity-changes")
ATTEMPTS = 5
KEY_SECONDS = 7200  # an access key ends by itself, whatever happens to this program
MAX_KEYS = 20
FULL, READ_ONLY, NO_DELETE = "full", "read-only", "no-delete"
ABSENT = {"user": "XMinioAdminNoSuchUser", "group": "XMinioAdminNoSuchGroup", "policy": "XMinioAdminNoSuchPolicy"}
NOT_OFFERED = "XMinioTokenRevokeNotEnabled"
NO_SUCH_KEY = "XMinioAdminNoSuchAccessKey"
NOTHING_TO_REMOVE = {"XMinioInvalidIAMCredentials", "XMinioAdminServiceAccountNotFound"}  # seen; documented in MinIO's code
CLEAR = {  # refusals that certainly changed nothing; every other answer may still take effect
    *ABSENT.values(), NOT_OFFERED, *NOTHING_TO_REMOVE, "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", NO_SUCH_KEY,
    "XMinioAdminGroupNotEmpty", "XMinioIAMPolicyInUse",
}

_stopped = False  # a signal only sets this, so that it can never skip the cleanup


class Failed(Exception):
    """``code`` is the cluster's own, and only given if it clearly refused."""

    def __init__(self, text: str, code: str | None = None):
        super().__init__(text)
        self.code = code


def policy(kind: str, ident: str) -> dict[str, Any]:
    """The only three texts this tool can write. They cover the test bucket of one run and no administrator's request."""
    bucket, files = f"arn:aws:s3:::{user_name(ident)}-*", f"arn:aws:s3:::{user_name(ident)}-*/avf-*"
    if kind == NO_DELETE:
        return _document(("Deny", ["s3:DeleteObject", "s3:DeleteObjectTagging"], files))
    if kind == READ_ONLY:
        return _document(("Allow", ["s3:ListBucket"], bucket), ("Allow", ["s3:GetObject"], files))
    if kind == FULL:
        return _document(
            ("Allow", ["s3:ListBucket"], bucket),
            ("Allow", ["s3:DeleteObject", "s3:DeleteObjectTagging", "s3:GetObject", "s3:PutObject"], files))
    raise ValueError("unknown policy")


def _document(*statements: tuple[str, list[str], str]) -> dict[str, Any]:
    return {"Version": "2012-10-17", "Statement": [{"Effect": e, "Action": a, "Resource": [r]} for e, a, r in statements]}


class Changes:
    """The user, group, policies and keys of one ident. Nothing here takes a name from outside."""

    def __init__(self, cluster: str, identity: str, ident: str, keys: int, answer_seconds: float,
                 save: Callable[[Changes], None] = lambda _: None):
        if not IDENT.fullmatch(ident) or not 0 <= keys <= MAX_KEYS:
            raise ValueError("not a record of this tool")
        self.cluster, self.identity, self.ident, self.keys, self.save = cluster, identity, ident, keys, save
        self.answer_seconds = answer_seconds
        self.name = user_name(ident)
        self.policies = {kind: f"{self.name}-{kind}" for kind in (FULL, NO_DELETE)}
        self.unclear = False  # whether a change may still take effect
        self.made = 0  # changes that the cluster confirmed so far
        self.before: Any = None

    # -- requests ------------------------------------------------------------------

    def mc(self, *arguments: str, change: bool = True, given: str = "") -> list[dict[str, Any]]:
        """Its output can hold secrets and other people's names, so it is never shown."""
        try:
            result = subprocess.run(["mc", "--json", "admin", *arguments], capture_output=True, input=given.encode(),
                                    timeout=self.answer_seconds, start_new_session=True)  # Ctrl-C must not reach mc
            answer = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
            errors = [each for each in answer if each["status"] != "success"]
        except Exception:  # whatever it is, the cleanup must still run
            self.unclear |= change
            raise Failed(f"mc admin {arguments[0]} {arguments[1]} gave no clear answer") from None
        if result.returncode == 0 and not errors:
            self.made += change
            return answer
        try:
            code = errors[0]["error"]["cause"]["error"]["Code"]
            clear = code in CLEAR
        except (IndexError, KeyError, TypeError):
            clear = False
        if not clear:
            self.unclear |= change
            raise Failed(f"mc admin {arguments[0]} {arguments[1]} gave no clear answer")
        raise Failed(f"mc admin {arguments[0]} {arguments[1]} was refused: {code}", code)

    def exists(self, kind: str, name: str) -> bool:
        """Only the cluster's own "there is no such" counts as absent."""
        try:
            answer = self.mc(kind, "info", self.cluster, name, change=False)
        except Failed as exc:
            if exc.code == ABSENT[kind]:
                return False
            raise
        if len(answer) != 1 or name not in (answer[0].get("accessKey"), answer[0].get("groupName"), answer[0].get("policy")):
            raise Failed(f"the answer about a {kind} is not clear")
        return True

    def lists(self) -> Any:
        """Names of others, kept only in memory. The date of a user is left out, because it is no fact about the user."""
        users = self.mc("user", "list", self.cluster, change=False)
        groups = self.mc("group", "list", self.cluster, change=False)
        policies = self.mc("policy", "list", self.cluster, change=False)
        return (
            sorted(json.dumps({k: v for k, v in user.items() if k != "updatedAt"}, sort_keys=True) for user in users),
            sorted(name for each in groups for name in each.get("groups") or []),
            sorted(each["policy"] for each in policies))

    def write_policy(self, name: str, kind: str) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as file:
            json.dump(policy(kind, self.ident), file)
            file.flush()
            self.mc("policy", "create", self.cluster, name, file.name)

    def set_secret(self) -> dict[str, Any]:
        """For a new user, or for the same user again: mc then replaces the secret. Not on the command line, where others see it."""
        secret = secrets.token_hex(20)
        self.mc("user", "add", self.cluster, given=f"{self.name}\n{secret}\n")
        return {"access_key": self.name, "secret_key": secret}

    # -- the steps -----------------------------------------------------------------

    def create(self) -> dict[str, Any]:
        """The group comes with "join-group"; it is looked for here, because all names must be free."""
        wanted = [("user", self.name), ("group", self.name), *(("policy", name) for name in self.policies.values())]
        if any(self.exists(kind, name) for kind, name in wanted):
            raise Failed("a name is taken")
        self.before = self.lists()
        self.save(self)  # from here on, something with these names may exist
        for kind, name in self.policies.items():
            self.write_policy(name, kind)
        return self.set_secret()

    def new_key(self) -> dict[str, Any]:
        if self.keys >= MAX_KEYS:
            raise Failed("too many keys")
        self.keys += 1
        self.save(self)
        key = self.key()
        made = self.mc("accesskey", "create", self.cluster, self.name, "--access-key", key, "--expiry-duration", f"{KEY_SECONDS}s")
        if len(made) != 1 or made[0].get("accessKey") != key or not isinstance(made[0].get("secretKey"), str):
            raise Failed("the new key was not confirmed")
        return {"access_key": key, "secret_key": made[0]["secretKey"]}

    def key(self) -> str:
        """The newest one."""
        if not self.keys:
            raise Failed("there is no key")
        return f"{self.name}{self.keys:02}"

    def attach(self, verb: str, kind: str, to: str) -> None:
        self.mc("policy", verb, self.cluster, self.policies[kind], f"--{to}", self.name)

    def revoke(self) -> dict[str, Any]:
        """A server does this only if its operator switched it on."""
        try:
            self.mc("accesskey", "sts-revoke", self.cluster, self.name, "--all")
        except Failed as exc:
            if exc.code != NOT_OFFERED:
                raise
            return {"offered": False}
        return {"offered": True}

    STEPS: dict[str, Callable[[Changes], dict[str, Any] | None]] = {
        "create": create,
        "give-group-full": lambda self: self.attach("attach", FULL, "group"),
        "give-group-no-delete": lambda self: self.attach("attach", NO_DELETE, "group"),
        "take-group-no-delete": lambda self: self.attach("detach", NO_DELETE, "group"),
        "give-user-full": lambda self: self.attach("attach", FULL, "user"),
        "take-user-full": lambda self: self.attach("detach", FULL, "user"),
        "join-group": lambda self: self.mc("group", "add", self.cluster, self.name, self.name) and None,
        "leave-group": lambda self: self.mc("group", "remove", self.cluster, self.name, self.name) and None,
        "disable-group": lambda self: self.mc("group", "disable", self.cluster, self.name) and None,
        "make-full-read-only": lambda self: self.write_policy(self.policies[FULL], READ_ONLY),
        "new-key": new_key,
        "disable-key": lambda self: self.mc("accesskey", "disable", self.cluster, self.key()) and None,
        "delete-key": lambda self: self.mc("accesskey", "remove", self.cluster, self.key()) and None,
        "revoke-temporary": revoke,
        "new-secret": set_secret,
        "disable-user": lambda self: self.mc("user", "disable", self.cluster, self.name) and None,
        "enable-user": lambda self: self.mc("user", "enable", self.cluster, self.name) and None,
        "remove-user": lambda self: self.mc("user", "remove", self.cluster, self.name) and None,
    }

    # -- the end -------------------------------------------------------------------

    def remove(self) -> None:
        """Everything of this ident that is there. The order matters: AIStor keeps a policy that is in use, and a group with
        members, so a group that someone else has joined stays. A disabled key is reported as missing although it is there, so
        the user's own list decides about keys. The alias must still lead to the same cluster, or "no such user" means nothing.
        """
        check_cluster(self)
        for key in self.listed_keys():
            self.mc("accesskey", "remove", self.cluster, key)
        if self.listed_keys():
            raise Failed("a key is still there")
        if self.exists("user", self.name):
            self.end_temporary_logins()
        if self.exists("group", self.name):
            if self.name in (self.mc("group", "info", self.cluster, self.name, change=False)[0].get("members") or []):
                self.mc("group", "remove", self.cluster, self.name, self.name)
            self.mc("group", "remove", self.cluster, self.name)
        if self.exists("user", self.name):
            self.mc("user", "remove", self.cluster, self.name)
        for name in self.policies.values():
            if self.exists("policy", name):
                self.mc("policy", "remove", self.cluster, name)
        self.remove_keys_without_user()
        left = [("user", self.name), ("group", self.name), *(("policy", name) for name in self.policies.values())]
        if any(self.exists(kind, name) for kind, name in left):
            raise Failed("something is still there")
        check_cluster(self)

    def remove_keys_without_user(self) -> None:
        """They should have gone with the user, but AIStor lists no keys of a user that is gone. So each one is asked for by name.
        Both answers must be clear: a disabled key is "missing" for the second request, but the first one removes it.
        """
        for number in range(1, self.keys + 1):
            for verb, missing in (("remove", NOTHING_TO_REMOVE), ("info", {NO_SUCH_KEY})):
                try:
                    self.mc("accesskey", verb, self.cluster, f"{self.name}{number:02}", change=verb == "remove")
                except Failed as exc:
                    if exc.code not in missing:
                        raise
                else:
                    if verb == "info":
                        raise Failed("a key is still there")

    def end_temporary_logins(self) -> None:
        """If this fails, it is no reason to leave the user there: they end with the user, and by themselves."""
        try:
            self.revoke()
        except Failed as exc:
            say(str(exc))

    def listed_keys(self) -> list[str]:
        """The user was made by this tool, so every key of it is ours too."""
        try:
            answer = self.mc("accesskey", "list", self.cluster, self.name, change=False)
        except Failed as exc:
            if exc.code == ABSENT["user"]:
                return []
            raise
        try:
            return [entry["accessKey"] for each in answer if each["user"] == self.name for entry in each["svcaccs"] or []]
        except (KeyError, TypeError):
            raise Failed("the list of keys is not clear") from None

    def finish(self, late_seconds: float) -> bool:
        """False if it gives up. Until two looks in a row found nothing, because one server may know less than another; and for ``late_seconds`` after
        an unclear answer, which may still take effect.
        """
        start = time.monotonic()
        failures, clean, deadline = 0, 0, start + (late_seconds if self.unclear else 0)
        while True:
            self.unclear = False
            try:
                before = self.made
                self.remove()  # it ends with a look
                clean = clean + 1 if self.made == before else 1
            except Exception as exc:  # whatever it is, try again
                say(str(exc) if isinstance(exc, Failed) else f"unexpected: {type(exc).__name__}")
                clean = 0
                failures += 1
            now = time.monotonic()
            if self.unclear:
                deadline = now + late_seconds
            if clean >= 2 and now >= deadline:
                return True
            if failures >= ATTEMPTS and now >= start + 2 * late_seconds or now >= start + 10 + 4 * late_seconds:
                return False  # the second: something comes back again and again
            time.sleep(min(2 ** failures, 10))

    def compare(self) -> str:
        if self.before is None:
            return "not compared"
        for _ in range(3):
            try:
                if self.lists() == self.before:
                    return "same"
                found = "different"  # or a server that has not heard of the cleanup yet
            except Exception:
                found = "not compared"
            time.sleep(2)
        return found


# -- records -----------------------------------------------------------------------


def record_path(records: Path, cluster: str) -> Path:
    return records / f"{cluster}.json"  # one for each cluster, so a second start must first deal with it


def save_record(path: Path, changes: Changes) -> None:
    atomic_write_json(path, {"schema_version": 1, "cluster": changes.cluster, "identity": changes.identity, "ident": changes.ident, "keys": changes.keys})


def read_record(path: Path, cluster: str, identity: str, answer_seconds: float) -> Changes:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if set(document) != {"schema_version", "cluster", "identity", "ident", "keys"} or document["schema_version"] != 1:
            raise ValueError
        if (document["cluster"], document["identity"]) != (cluster, identity):
            raise Failed("the record is about another cluster than the profile; nothing was removed")
        return Changes(cluster, identity, document["ident"], document["keys"], answer_seconds)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise Failed("the record cannot be used") from None


# -- the program -------------------------------------------------------------------


def stop(*_: object) -> None:
    global _stopped
    _stopped = True


def in_memory(directory: Path, mounts: str) -> bool:
    """Whether files there are gone after a restart of the host."""
    found = ("", "")
    for line in mounts.splitlines():
        place, kind = line.split()[1:3]
        if directory == Path(place) or Path(place) in directory.parents:
            found = max(found, (place, kind), key=lambda each: len(each[0]))
    return found[1] in ("tmpfs", "ramfs")


def check_cluster(changes: Changes) -> None:
    """The administrator's alias must lead to the cluster of the profile."""
    answer = changes.mc("info", changes.cluster, change=False)
    try:
        good = answer[0]["info"]["deploymentID"] == changes.identity
    except (IndexError, KeyError, TypeError):
        good = False
    if not good:
        raise Failed("the mc alias does not lead to the cluster of this profile")


def next_request(control: Path, number: int, deadline: float) -> str | None:
    """The name of the step, or None if it is time to end."""
    while not _stopped and time.monotonic() < deadline:
        for path in control.glob(f"{number:02}.*.wanted"):
            return path.name.split(".")[1]
        time.sleep(0.05)
    return None


def answer(control: Path, number: int, step: str, content: dict[str, Any]) -> None:
    """The name appears only when the content is complete."""
    path = control / f"{number:02}.{step}.done"
    with open(control / "answer.tmp", "x", encoding="utf-8", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW, 0o600)) as file:
        json.dump(content, file)
    os.rename(control / "answer.tmp", path)


def serve(changes: Changes, control: Path, record: Path, alive: IO[bytes], wait_seconds: int, max_seconds: int, late_seconds: int) -> int:
    number, asked, last = 0, False, time.monotonic() + wait_seconds + max_seconds
    try:
        while True:
            number += 1
            step = next_request(control, number, min(last, time.monotonic() + wait_seconds))
            if step is None:
                say("stopped" if _stopped else "the time is up")
                break
            if step == "finish" and number > 1:
                asked = True
                break
            if step not in Changes.STEPS or (step == "create") != (number == 1):
                say("the test asked for something else")
                break
            if step == "create":
                last = time.monotonic() + max_seconds
            check_cluster(changes)  # the alias may lead elsewhere by now, and what is made there would never be found
            more = Changes.STEPS[step](changes) or {}
            answer(control, number, step, {"made_at": time.monotonic(), "ident": changes.ident, "cluster_identity": changes.identity, **more})
            say(f"made: {step}")
    except Failed as exc:
        say(f"failed: {exc}")
    except Exception as exc:
        say(f"failed: {type(exc).__name__}")
    finally:
        if not asked:
            say_early(control, alive)  # first, so that nothing the test sees from now on counts
        _quietly(lambda: [path.unlink() for path in (*control.glob("*.done"), *control.glob("*.tmp"))])  # they hold secrets
        code = end(changes, record, late_seconds)
        if asked:
            _quietly(lambda: create(control / EARLY) if code else answer(control, number, "finish", {"lists": changes.compare()}))
    return code if asked or code else 1


def say_early(control: Path, alive: IO[bytes]) -> None:
    """The test looks for the file and for the lock on ``ready``, so one of the two is enough."""
    try:
        create(control / EARLY)
    except OSError:
        alive.close()


def end(changes: Changes, record: Path, late_seconds: float) -> int:
    if not record.exists():
        say("nothing was made")
        return 0
    say("removing the user, the group, the policies and the keys")
    if not changes.finish(late_seconds):
        say(f"{changes.name} MAY STILL BE THERE, as a user, a group, or the start of a policy's name. Run this tool with --finish.", seconds=60)
        return 3
    durable_unlink(record)
    say("everything is removed")
    return 0


def _quietly(action: Callable[[], Any]) -> None:
    try:
        action()
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Change this tool's own user, group and policies when a test asks for it, and remove them whatever happens")
    parser.add_argument("--profile", type=Path, required=True, help="the profile of the test; its first cluster is used")
    parser.add_argument("--cluster", required=True, help="repeat the cluster's alias; the administrator's mc alias must have the same name")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--control", type=Path, help="directory to create, in memory; name it in --identity-control too")
    what.add_argument("--finish", action="store_true", help="only remove what an earlier start left behind")
    parser.add_argument("--records", type=Path, default=RECORDS, help="private directory for the record that --finish needs")
    parser.add_argument("--max-seconds", type=int, default=5400, help="longest time from the first change to the end")
    parser.add_argument("--wait-seconds", type=int, default=1800, help="how long to wait for the first request, and for each later one")
    parser.add_argument("--answer-seconds", type=int, default=20, help="how long each mc command may take")
    parser.add_argument("--late-seconds", type=int, default=180, help="how long to watch after an unclear answer; it also limits the cleanup, so keep the default on a real cluster")
    args = parser.parse_args()
    threading.Thread(target=_write, daemon=True).start()
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(number, stop)
    for number in (signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):  # a suspended tool could not end anything
        signal.signal(number, signal.SIG_IGN)
    os.umask(0o077)
    try:
        profile, _ = load_profile(args.profile)
        cluster = profile["environment"]["clusters"][0]
        if cluster["alias"] != args.cluster or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", args.cluster):
            raise Failed("--cluster must repeat the alias of the profile's first cluster")
        if profile["environment"].get("environment_disposition") != "DISPOSABLE":
            raise Failed("the profile must be DISPOSABLE, with its attestation")
        if not 1 <= args.max_seconds <= 7200 or not 1 <= args.answer_seconds <= 60 or not 0 <= args.late_seconds <= 3600:
            raise Failed("--max-seconds must be between 1 and 7200, --answer-seconds between 1 and 60, --late-seconds between 0 and 3600")
        args.records.mkdir(mode=0o700, exist_ok=True)
        record = record_path(args.records, args.cluster)
        # Two tools at once would share one record. The lock ends with this process.
        guard = open(args.records / f"{args.cluster}.lock", "a", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW, 0o600))
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failed("this tool runs already for this cluster") from None
        if args.finish:
            if not record.exists():
                say("nothing is left behind")
                return 0
            changes = read_record(record, args.cluster, cluster["expected_identity"], args.answer_seconds)
            check_cluster(changes)
            changes.unclear = True  # nobody knows how the earlier start ended
            return end(changes, record, args.late_seconds)
        if record.exists():
            raise Failed("an earlier start left something behind; run this tool with --finish first")
        changes = Changes(args.cluster, cluster["expected_identity"], secrets.token_hex(5), 0, args.answer_seconds, lambda each: save_record(record, each))
        check_cluster(changes)
        control = args.control.resolve()
        if not in_memory(control, Path("/proc/self/mounts").read_text(encoding="utf-8")):
            raise Failed("--control must be a directory in memory, for example under /run")
        control.mkdir(mode=0o700)
        create(control / READY)
        alive = open(control / READY, "rb")
        fcntl.flock(alive, fcntl.LOCK_EX | fcntl.LOCK_NB)  # kept until this process ends: the test checks it
    except (Failed, ProfileError, OSError, KeyError) as exc:
        say(f"refused: {exc if isinstance(exc, (Failed, ProfileError)) else 'a file or directory cannot be used'}")
        return 2
    say("ready; nothing is changed yet")
    return serve(changes, control, record, alive, args.wait_seconds, args.max_seconds, args.late_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
