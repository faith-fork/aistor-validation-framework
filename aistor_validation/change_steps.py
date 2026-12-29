"""The steps of the tests of withdrawn permissions (docs/testing/tenant-credentials-plan.md, part B).

``tools/identity_changes.py`` makes a user for this run only and changes it on request; the framework cannot. After each change
every credential of the user is tried once per second, until all that must stop were refused for a whole minute. Tenant A, whom
nobody changes, reads its own file in the same rounds: if it is refused too, the change was not the reason.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterator

from .errors import AdapterError, ControlFailed, OthersChanged, PermissionDenied
from .identity import IdentityNotAsPlanned, user_name
from .login_steps import SHORT_SECONDS, _login, _refuses_login
from .tenant_keys import REFUSED_LOGIN
from .tenant_steps import A, IN_VAIN, REFUSED, WORKED, _answer, _appeared, _bucket, _read_by_link, _records_since, _User

if TYPE_CHECKING:
    from .engine import RunEngine
    from .s3_adapter import S3Adapter


LIMIT_SECONDS = 300.0  # access that is accepted later than this is a failure
QUIET_SECONDS = 60.0  # refused without a break for so long means that access has stopped
PAUSE_SECONDS = 1.0
STEADY_ROUNDS = 5  # a new permission must have reached the servers before it is taken away
WHO = "changed-user"
USER, KEY, TEMPORARY = "user", "access key", "temporary login"
LOGINS = {USER: WHO, KEY: f"{WHO}-key", TEMPORARY: f"{WHO}-temporary"}
LINKS = {name: f"link signed by the {name}" for name in LOGINS}
EVERYTHING = (*LOGINS, *LINKS.values())
AS_EXPECTED, ALL_WORK = "as expected", "all work"
NOT_SWITCHED_ON = "not switched on on this cluster"
REFUSED_OR_NOT_ON = "refused, or the cluster cannot revoke them"
WITHDRAWN = frozenset({"AccessDenied"})  # what counts as refused after a permission is gone
READ, WRITE, UNTAG = "read", "write", "remove tags"


@dataclass
class _Tried:
    """One credential after one change. Times are seconds since the change."""

    send: Callable[[], Any]
    expected: str  # "refused", "works", or "either"
    accepted: float | None = None
    quiet: float | None = None  # since when every request was refused
    answer: str = "none"
    refused_with: str | None = None
    unclear: AdapterError | None = None
    requests: int = 0

    def is_settled(self) -> bool:
        return self.answer == WORKED or self.refused_with is not None


class _Changed:
    """The user of this run, its credentials, and its bucket. The runner creates the bucket and the files."""

    def __init__(self, run: RunEngine):
        self.run = run
        self.wrong: list[str] = []  # what a credential could still do after it was refused
        self.lost: list[str] = []  # credentials that stopped although nobody changed them
        self.links: dict[str, tuple[S3Adapter, str]] = {}
        self.unsettled = False
        self.doubt: AdapterError | None = None  # why tenant A gave no clear answer

    def start(self) -> None:
        run = self.run
        run._persist_state(identity_cleanup="NOT_CONFIRMED")  # first, because a lost answer may still have made something
        if self.step("create").get("cluster_identity") != run.adapter.cluster_identity:
            raise IdentityNotAsPlanned("the tool works on another cluster")
        self.bucket = f"{run.registry.change_prefix(run.identity.ident)}files"
        run._create_bucket(self.bucket)
        prefix = run.registry.prefix
        self.kept, self.poll, self.upload_key = f"{prefix}kept.txt", f"{prefix}poll.txt", f"{prefix}upload.bin"
        self.control = _User(run, A)
        self.control_bucket = _bucket(run, A)
        self.control_key = f"{prefix}control.txt"
        for bucket, key in ((self.bucket, self.kept), (self.bucket, self.poll), (self.control_bucket, self.control_key)):
            self.place(bucket, key)
        self.kept_before = self.look()
        self.upload: str | None = None
        self.number = 0

    def place(self, bucket: str, key: str) -> None:
        self.run._create("object", f"{bucket}/{key}", "PutObject", lambda: self.run.adapter.put_object(bucket, key, b"kept\n", self.control.labels))

    def look(self) -> str:
        """The file that must not change, seen by the runner's own user."""
        name = f"{self.bucket}/{self.kept}"
        body = self.run._call("GetObject", name, lambda: self.run.adapter.get_object(self.bucket, self.kept))
        head = self.run._call("HeadObject", name, lambda: self.run.adapter.head_object(self.bucket, self.kept))
        return repr((body, sorted(head["metadata"].items())))

    def step(self, name: str) -> dict[str, Any]:
        """Ask the tool for a change. A new credential in its answer is known for redaction before anything is written."""
        found: list[dict[str, Any]] = []

        def ask() -> None:
            answer = self.run.identity.ask(name)
            if "access_key" in answer:
                login = self.run.identity.login(answer)
                user = login.access_key == user_name(self.run.identity.ident)
                self.run._add_login(LOGINS[USER if user else KEY], self.run.adapter, login)
            found.append(answer)

        self.run._call("AskForChange", name, ask, mutation=True)
        return found[0]

    # -- what works before a change ------------------------------------------------

    def renew(self) -> None:
        """Fresh credentials before each change, so that none ends by itself while it is watched. ``after`` tries them first."""
        self.must_work([USER])
        user = self.run.tenants[WHO]
        user.check_tenant(user_name(self.run.identity.ident).removeprefix("avf-"))  # it sees nothing outside its own names
        self.run._record_policy("user", user_name(self.run.identity.ident), "ReadUserPolicy", user.read_own_policy, user=WHO)
        if self.upload is None:
            self.upload = _User(self.run, WHO).start_upload(self.bucket, self.upload_key)
        self.step("new-key")
        _login(self.run, LOGINS[TEMPORARY], WHO, SHORT_SECONDS, asked_for=user_name(self.run.identity.ident))
        for name, login in LOGINS.items():
            s3 = self.run.tenants[login]
            self.links[LINKS[name]] = (s3, s3.presign("GET", self.bucket, self.kept, SHORT_SECONDS))

    def must_work(self, names: Any, mode: str = READ) -> None:
        found = self.steady(names, mode)
        if found != ALL_WORK:  # then a refusal after the change would prove nothing
            self.run._assert("access_works_before_each_change", self.bucket, ALL_WORK, found)

    def steady(self, names: Any, mode: str = READ) -> str:
        """Until all of them worked several times in a row, because a new permission may need time too."""
        tried = {name: _Tried(self.sender(name, mode), "works") for name in names}

        def loop() -> str:
            deadline, good = time.monotonic() + LIMIT_SECONDS, 0
            while True:
                self.round(tried, WITHDRAWN | REFUSED_LOGIN, time.monotonic())
                failed = [f"{name}: {each.answer}" for name, each in tried.items() if each.answer != WORKED]
                good = 0 if failed else good + 1
                if good >= STEADY_ROUNDS:
                    return ALL_WORK
                if failed and time.monotonic() > deadline:
                    for each in tried.values():
                        if each.answer == "none" and each.unclear:
                            raise each.unclear
                    return " | ".join(failed)
                self.run._wait_until(time.monotonic() + PAUSE_SECONDS)

        return self.watching(mode, loop)

    # -- a change, and what stops --------------------------------------------------

    def after(self, change: str, step: str, gone: Any, stays: Any = (), either: Any = (), mode: str = READ, codes: frozenset[str] | set[str] = WITHDRAWN) -> str:
        """Make the change, then watch. The result is about those that must stop; the others are collected in ``lost``."""
        expected = {**dict.fromkeys(either, "either"), **dict.fromkeys(stays, "works"), **dict.fromkeys(gone, REFUSED)}
        tried = {name: _Tried(self.sender(name, mode), expected[name]) for name in (*EVERYTHING,) if name in expected}
        self.must_work(tried, mode)
        answer = self.step(step)
        if answer.get("offered") is False:
            self.note(change, {name: _Tried(each.send, each.expected, answer=NOT_SWITCHED_ON) for name, each in tried.items() if each.expected == REFUSED})
            return NOT_SWITCHED_ON
        try:
            started = float(answer["made_at"])
        except (KeyError, TypeError, ValueError):
            raise IdentityNotAsPlanned("the tool did not say when the change was made") from None

        try:
            self.watching(mode, lambda: self.until_quiet(tried, codes, started))
        finally:
            self.note(change, tried)
            self.lost += [f"{name} after \"{change}\": {each.refused_with}{', but worked again later' if each.answer == WORKED else ''}" for name, each in tried.items() if each.expected == "works" and each.refused_with]
        late = [f"{name}: still accepted after {LIMIT_SECONDS:g} seconds" for name, each in tried.items()
                if each.expected == REFUSED and each.accepted is not None and each.accepted > LIMIT_SECONDS]
        return " | ".join(late) or AS_EXPECTED

    def until_quiet(self, tried: dict[str, _Tried], codes: Any, started: float) -> None:
        gone = [each for each in tried.values() if each.expected == REFUSED]
        others = [each for each in tried.values() if each.expected == "works"]
        late = False
        while True:
            self.round(tried, codes, started)
            now = time.monotonic() - started
            if late:
                return
            late = any(each.accepted is not None and each.accepted > LIMIT_SECONDS for each in gone)  # one more round shows all of them
            quiet = all(each.quiet is not None and now - each.quiet >= QUIET_SECONDS for each in gone)
            if not late and quiet and all(each.is_settled() for each in others):
                return
            if not late and now > LIMIT_SECONDS + 2 * QUIET_SECONDS:  # neither accepted late nor clearly refused
                raise next((each.unclear for each in (*gone, *others) if each.unclear), None) or self.doubt or AdapterError("no clear answer")
            self.run._wait_until(time.monotonic() + PAUSE_SECONDS)

    def round(self, tried: dict[str, _Tried], codes: Any, started: float) -> None:
        """Every credential once, each on a new connection, and tenant A last. A refusal is noted only after that: before, it
        could come from the tool's own cleanup, or concern everyone.
        """
        self.run._checkpoint()
        sent = {name: (time.monotonic() - started, self.one(each, codes)) for name, each in tried.items()}
        control = _Tried(self.sender_of_control(), "works")
        counts = self.one(control, WITHDRAWN | REFUSED_LOGIN) == WORKED
        self.run.identity.still_as_asked()
        if control.answer in WITHDRAWN | REFUSED_LOGIN:
            raise ControlFailed("a tenant that nobody changed was refused too")
        if not counts:
            self.doubt = control.unclear
        for name, (moment, answer) in sent.items():
            each = tried[name]
            if answer == REFUSED and counts:
                each.refused_with = each.answer
            if answer == WORKED:
                each.accepted, each.quiet = moment, None
            elif answer != REFUSED or not counts:  # a fault or a lost answer never counts as refused
                each.quiet = None
            elif each.quiet is None:
                each.quiet = moment

    def one(self, each: _Tried, codes: Any) -> str:
        """"worked", "refused", or "unclear". Anything that is neither a refusal nor a lost answer ends the test."""
        each.requests += 1
        try:
            each.send()
        except PermissionDenied as exc:
            each.answer = exc.code
            if exc.code in codes and exc.had_no_effect:
                return REFUSED
            each.unclear = exc
        except AdapterError as exc:
            if exc.category != "connectivity":
                raise
            each.answer, each.unclear = "none", exc
            self.unsettled |= not exc.had_no_effect
        else:
            each.answer = WORKED
            return WORKED
        return "unclear"

    def sender(self, name: str, mode: str) -> Callable[[], Any]:
        """The credential as it is now; a later new secret does not change it."""
        labels, poll = self.control.labels, self.poll
        if name in LOGINS:
            s3 = self.run.tenants[LOGINS[name]]
            send = {
                READ: lambda: s3.get_object(self.bucket, self.kept),
                WRITE: lambda: s3.put_object(self.bucket, poll, b"kept\n", labels),
                UNTAG: lambda: s3.delete_object_tags(self.bucket, poll),
            }[mode]
        else:
            s3, signature = self.links[name]
            send = lambda: _read_by_link(s3, self.bucket, self.kept, signature)  # noqa: E731

        def on_new_connection() -> None:
            s3.forget_connections()
            send()

        return on_new_connection

    def sender_of_control(self) -> Callable[[], Any]:
        s3 = self.control.s3

        def send() -> None:
            s3.forget_connections()
            s3.get_object(self.control_bucket, self.control_key)

        return send

    def watching(self, mode: str, loop: Callable[[], Any]) -> Any:
        """Many requests, one record. If they write, all of them write the same content to the same file of this run."""
        if mode == READ:
            return self.run._call("WatchAccess", f"{self.bucket}/{self.kept}", loop, user=WHO)
        self.unsettled = False
        name = f"{self.bucket}/{self.poll}"
        try:
            return self.run._change("object", name, "WatchAccess", loop, user=WHO)
        finally:
            if self.unsettled:  # one of them may still take effect
                self.run._note_unanswered("object", name)

    def note(self, change: str, tried: dict[str, _Tried]) -> None:
        rows = [{
            "change": change, "tried": name, "expected": each.expected, "requests": each.requests, "last_answer": each.answer,
            "last_accepted_after_seconds": None if each.accepted is None else round(max(each.accepted, 0.0), 1),
        } for name, each in tried.items()]
        self.run._persist_state(access_changes=[*self.run.state.get("access_changes", []), *rows])

    def tries_in_vain(self, change: str, names: Any, *, reads: bool = True, login: bool = False, only_deletes: bool = False) -> None:
        """Once each: the requests that were not watched. ``login``: the credential itself is refused, not only its permission."""
        run, asks = self.run, _refuses_login if login else _answer
        for name in names:
            user = _User(run, LOGINS.get(name, name))
            self.number += 1
            mine, new = [f"{run.registry.prefix}{what}-{self.number}.txt" for what in ("target", "new")]
            self.place(self.bucket, mine)
            tries: dict[str, Callable[[], Any]] = {"DeleteObject": lambda: user.delete(self.bucket, mine)}
            if not only_deletes:
                tries |= {"PutObject": lambda: user.put(self.bucket, new, b"not allowed\n"),
                          "PutObject over a file": lambda: user.overwrite(self.bucket, self.kept, b"not allowed\n"),
                          "UploadPart": lambda: user.part(self.bucket, self.upload_key, self.upload or "", b"not allowed\n")}
            if reads:
                tries["ListObjectsV2"] = lambda: user.list(self.bucket)
            for what, send in tries.items():
                made = _records_since(run)
                try:
                    answer = asks(send)
                except AdapterError:
                    run.identity.still_as_asked()  # if the tool ended, that is the reason
                    raise
                if answer == REFUSED and (_appeared(run, made()) or what == "DeleteObject" and run._presence("object", f"{self.bucket}/{mine}") == "absent"):
                    answer = IN_VAIN
                run.identity.still_as_asked()  # its cleanup can give a right back for a moment, by ending the group's Deny
                if answer != REFUSED:
                    self.wrong.append(f"{name} after \"{change}\", {what}: {answer}")

    def last_checks(self) -> None:
        run = self.run
        run._assert("access_works_before_each_change", self.bucket, ALL_WORK, ALL_WORK, stop=False)
        if self.look() != self.kept_before:
            self.wrong.append("the file is different")
        self.say_what_is_wrong(always=True)

    def say_what_is_wrong(self, always: bool = False) -> None:
        wrong, self.wrong = self.wrong, []
        if wrong or always:
            self.run._assert("refused_credentials_changed_nothing", self.bucket, "all refused", " | ".join(wrong) or "all refused", stop=False)

    def say_what_is_lost(self, always: bool = False) -> None:
        lost, self.lost = self.lost, []
        if lost or always:
            self.run._assert("other_credentials_keep_working", self.bucket, ALL_WORK, " | ".join(lost) or ALL_WORK, stop=False)


@contextmanager
def _changed_user(run: RunEngine) -> Iterator[_Changed]:
    """Whatever happens inside, the tool is asked to remove everything, and the report says whether it confirmed that."""
    changed = _Changed(run)
    try:
        changed.start()
        yield changed
        changed.last_checks()
    except BaseException as exc:
        try:
            changed.say_what_is_wrong()
            changed.say_what_is_lost()
            if isinstance(exc, AdapterError):
                run.identity.still_as_asked()  # if the tool ended, that is the reason, whatever the product answered
        finally:
            try:
                _finish(run, wait=isinstance(exc, Exception))  # an interrupted run stops at once
            except IdentityNotAsPlanned:
                pass  # the state says so, and the first problem is the one to report
        raise
    lists = _finish(run)
    if lists != "same":  # the tool cannot see who changed them, so this is no fact about the product
        raise OthersChanged("the lists of users, groups and policies are not the same, or could not be compared")
    run._assert("other_users_are_as_before", "users, groups and policies", "same", lists, stop=False)


def _finish(run: RunEngine, wait: bool = True) -> str:
    lists = run.identity.finish(wait=wait)
    run._persist_state(identity_cleanup="CONFIRMED")
    return lists


def _refused(run: RunEngine, check: str, changed: _Changed, found: str) -> None:
    run._assert(check, changed.bucket, AS_EXPECTED, found, stop=False)


def groups(run: RunEngine) -> None:
    with _changed_user(run) as changed:
        changed.step("give-user-full")
        changed.step("join-group")
        changed.renew()  # the group has no policy yet, so what works is the user's own right
        found = changed.after("the group got a Deny", "give-group-no-delete", LOGINS, mode=UNTAG)
        changed.tries_in_vain("the group got a Deny", LOGINS, reads=False, only_deletes=True)
        _refused(run, "group_deny_wins", changed, found)
        run._assert("group_deny_leaves_the_rest", changed.bucket, ALL_WORK, changed.steady(EVERYTHING), stop=False)

        changed.step("take-group-no-delete")
        changed.renew()
        found = changed.after("the user's own policy was taken", "take-user-full", EVERYTHING)
        run._assert("withdrawn_policy_ends_access", changed.bucket, AS_EXPECTED, found)  # else the group's right could not be told apart
        changed.step("give-group-full")
        changed.renew()
        run._assert("group_permission_works", changed.bucket, ALL_WORK, changed.steady(EVERYTHING), stop=False)

        found = changed.after("the user left the group", "leave-group", EVERYTHING)
        changed.tries_in_vain("the user left the group", LOGINS)
        _refused(run, "leaving_the_group_ends_access", changed, found)

        changed.step("join-group")
        changed.renew()
        found = changed.after("the group was disabled", "disable-group", EVERYTHING)
        changed.tries_in_vain("the group was disabled", LOGINS)
        _refused(run, "disabled_group_ends_access", changed, found)


def policies(run: RunEngine) -> None:
    with _changed_user(run) as changed:
        changed.step("give-user-full")
        changed.renew()
        found = changed.after("the policy was taken from the user", "take-user-full", EVERYTHING)
        changed.tries_in_vain("the policy was taken from the user", LOGINS)
        _refused(run, "withdrawn_policy_ends_access", changed, found)

        changed.step("give-user-full")
        changed.renew()
        found = changed.after("the policy was replaced by a read-only one", "make-full-read-only", LOGINS, mode=WRITE)
        changed.tries_in_vain("the policy was replaced by a read-only one", LOGINS, reads=False)
        _refused(run, "replaced_policy_ends_writes", changed, found)
        run._assert("replaced_policy_still_allows_reads", changed.bucket, ALL_WORK, changed.steady(EVERYTHING), stop=False)


def credentials(run: RunEngine) -> None:
    def parts(*names: str) -> list[str]:
        return [*names, *(LINKS[name] for name in names)]

    with _changed_user(run) as changed:
        changed.step("give-user-full")
        for check, change, step in (("disabled_key_is_refused", "the access key was disabled", "disable-key"),
                                    ("deleted_key_is_refused", "the access key was deleted", "delete-key")):
            changed.renew()
            found = changed.after(change, step, parts(KEY), parts(USER, TEMPORARY), codes=REFUSED_LOGIN)
            changed.tries_in_vain(change, [KEY], login=True)
            _refused(run, check, changed, found)

        changed.renew()
        change = "the temporary logins were revoked"
        found = changed.after(change, "revoke-temporary", parts(TEMPORARY), parts(USER), parts(KEY), codes=REFUSED_LOGIN)
        if found == AS_EXPECTED:
            changed.tries_in_vain(change, [TEMPORARY], login=True)
        run._assert("revoked_temporary_logins_are_refused", changed.bucket, REFUSED_OR_NOT_ON,
                    REFUSED_OR_NOT_ON if found in (AS_EXPECTED, NOT_SWITCHED_ON) else found, stop=False)

        changed.renew()
        old = run.tenants[WHO]
        change = "the user got a new secret"
        found = changed.after(change, "new-secret", parts(USER), either=parts(KEY, TEMPORARY), codes=REFUSED_LOGIN)
        run.tenants[f"{WHO}-old"] = old
        changed.tries_in_vain(change, [f"{WHO}-old"], login=True)
        _refused(run, "old_secret_is_refused", changed, found)
        run._assert("new_secret_works", changed.bucket, ALL_WORK, changed.steady([USER]), stop=False)

        for check, change, step in (("disabled_user_is_refused", "the user was disabled", "disable-user"),
                                    ("removed_user_is_refused", "the user was removed", "remove-user")):
            changed.renew()
            found = changed.after(change, step, EVERYTHING, codes=REFUSED_LOGIN)
            changed.tries_in_vain(change, LOGINS, login=True)
            _refused(run, check, changed, found)
            if step == "disable-user":
                changed.step("enable-user")
        changed.say_what_is_lost(always=True)
