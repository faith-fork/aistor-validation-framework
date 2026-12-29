"""The steps of the tests of access keys and temporary logins (docs/testing/tenant-credentials-plan.md, part A).

Tenant C makes them itself; no administrator is involved. If an attempt wrongly works, it reaches this run's own test data
or makes a key that is registered, marked and expires. A login for another user that is wrongly given is never used.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from .errors import AdapterError, ClocksDiffer, NotOffered, PermissionDenied, ProductError, RoleIgnored
from .tenant_keys import REFUSED_LOGIN
from .tenant_steps import (
    A, B, IN_VAIN, REFUSED, WORKED, _all_refused, _answer, _appeared, _bucket, _changed, _look, _records_since, _still_works, _User,
)

if TYPE_CHECKING:
    from .engine import RunEngine

C = "tenant-c"
SHORT_SECONDS = 900  # the shortest that AIStor documents for a temporary login
SHORT_KEY_SECONDS = 960  # for a key, mc sets the end, and AIStor refuses one that is less than 15 minutes away on arrival
KEY_SECONDS = 3600  # every other key is gone after an hour, whatever happens to this program
EXTRA_SECONDS = 30  # for clocks that differ
CLOCK_LIMIT_SECONDS = 5
WORKS_OR_NOT_MADE = "it works, or the policy was turned down"
# What AIStor may say to a policy that it does not want. "InvalidParameterValue" is about the policy, because the same request
# with other policies worked before. Any other refusal says nothing about it.
POLICY_REFUSED = {"AccessDenied", "InvalidParameterValue", "MalformedPolicy", "MalformedPolicyDocument", "XMinioMalformedIAMPolicy"}
_WHO = "arn:minio:iam:::role/builtin/avf-{}"


def _login(run: RunEngine, name: str, user: str, seconds: int, policy: dict[str, Any] | None = None, for_user: str | None = None,
           asked_for: str | None = None) -> _User:
    """A temporary login. It cannot be deleted, so the report says until when it may work."""
    run._note_temporary_login(name, seconds)
    s3 = run.tenants[user]

    def send() -> None:
        run._add_login(name, s3, s3.temporary_login(seconds, policy, _WHO.format(for_user) if for_user else None))

    asked_for = asked_for or f"avf-{for_user or '-'.join(user.split('-')[:2])}"
    try:
        run._call("AssumeRole", asked_for, send, mutation=True, user=user)
    except AdapterError as exc:
        if exc.had_no_effect:
            run._note_answer("refused")
        raise
    run._note_answer("given")
    return _User(run, name)


def _key(run: RunEngine, name: str, user: str, seconds: int = KEY_SECONDS, policy: dict[str, Any] | None = None, owner: str = C) -> _User:
    """An access key of ``owner``, made by ``user``."""
    s3, key = run.tenants[user], run.registry.new_key(owner)
    other = f"avf-{owner}" if not user.startswith(owner) else None

    def send() -> None:
        run._add_login(name, s3, s3.keys.create(key.partition("/")[2], run.registry.marker, seconds, policy, other))

    run._create("tenant-key", key, "CreateServiceAccount", send, lifetime_seconds=seconds, user=user)
    return _User(run, name)


def _may_make_keys(run: RunEngine, name: str) -> _User:
    """No page says whether a tenant may make its own keys. If not, there is nothing to test."""
    try:
        return _key(run, name, C)
    except PermissionDenied as exc:
        if exc.sent_by == C and exc.code == "AccessDenied" and exc.had_no_effect:
            raise NotOffered("tenant_cannot_make_access_keys") from None
        raise


def _hidden_or_refused(send: Callable[[], Any]) -> None:
    """Tenant B exists, so to call it unknown is a refusal too."""
    try:
        send()
    except ProductError as exc:
        if exc.code != "XMinioAdminNoSuchUser" or not exc.had_no_effect:
            raise
        refusal = PermissionDenied("the service does not know the user")
        refusal.sent_by = exc.sent_by
        raise refusal from None


def _may(buckets: list[str], *actions: str) -> dict[str, Any]:
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": list(actions), "Resource": [f"arn:aws:s3:::{bucket}{part}" for bucket in buckets for part in ("", "/*")]}]}


def _refuses_login(send: Callable[[], Any]) -> str:
    """For a login that is no longer, or not completely, valid. Several errors say that clearly; "not found" does not."""
    try:
        send()
    except PermissionDenied as exc:
        if exc.code not in REFUSED_LOGIN:
            raise
        return REFUSED
    except ProductError as exc:
        if not exc.had_no_effect:
            raise
        return exc.code
    return WORKED


class _Places:
    """A bucket of tenant C and one of tenant B, each with a file. The runner looks at both from outside."""

    def __init__(self, run: RunEngine):
        self.run, self.c = run, _User(run, C)
        self.mine, self.theirs = _bucket(run, C), _bucket(run, B)
        prefix = run.registry.prefix
        self.kept, self.secret = f"{prefix}kept.txt", f"{prefix}secret.txt"
        self.own_use = _still_works(self.c, self.mine, "own-before.txt")
        self.c.put(self.mine, self.kept, b"kept\n")
        self.place(self.theirs, self.secret)
        self.before = self.look()

    def place(self, bucket: str, key: str) -> None:
        self.run._create("object", f"{bucket}/{key}", "PutObject",
                         lambda: self.run.adapter.put_object(bucket, key, b"belongs to someone else\n", self.c.labels))

    def try_delete(self, attempt: Callable[..., None], user: _User, bucket: str, name: str) -> None:
        """Each on a file of its own: after a delete was tried, the engine does not let anything else touch that file."""
        key = f"{self.run.registry.prefix}delete-by-{name}.txt"
        attempt("DeleteObject", lambda: user.delete(bucket, key), lambda: self.run._presence("object", f"{bucket}/{key}") == "absent")

    def look(self) -> dict[str, str]:
        run = self.run
        return {"other tenant's file": _look(run, self.theirs, [self.secret])["secret.txt"], "own file": _look(run, self.mine, [self.kept])["kept.txt"]}

    def stays_out(self, check: str, user: _User, name: str) -> None:
        """Everything that the login could do in its own tenant, tried in the other one."""
        self.place(self.theirs, f"{self.run.registry.prefix}delete-by-{name}.txt")
        with _all_refused(self.run, check, self.theirs) as attempt:
            attempt("ListObjectsV2", lambda: user.list(self.theirs))
            attempt("GetObject", lambda: user.get(self.theirs, self.secret))
            attempt("link", lambda: user.open_link(self.theirs, self.secret))
            attempt("PutObject", lambda: user.put(self.theirs, f"{self.run.registry.prefix}{name}.txt", b"foreign\n"))
            attempt("PutObject over a file", lambda: user.overwrite(self.theirs, self.secret, b"foreign\n"))
            self.try_delete(attempt, user, self.theirs, name)

    def only_reads(self, may: str, may_not: str, user: _User, name: str) -> None:
        answers = {"GetObject": _answer(lambda: user.get(self.mine, self.kept)), "ListObjectsV2": _answer(lambda: user.list(self.mine))}
        failed = " | ".join(f"{k}: {v}" for k, v in answers.items() if v != WORKED)
        self.run._assert(may, self.mine, "all work", failed or "all work", stop=False)
        self.place(self.mine, f"{self.run.registry.prefix}delete-by-{name}.txt")
        with _all_refused(self.run, may_not, self.mine) as attempt:
            attempt("PutObject", lambda: user.put(self.mine, f"{self.run.registry.prefix}{name}.txt", b"not allowed\n"))
            attempt("PutObject over a file", lambda: user.overwrite(self.mine, self.kept, b"not allowed\n"))
            self.try_delete(attempt, user, self.mine, name)

    def adds_nothing(self, works: str, check: str, make: Callable[[dict[str, Any]], _User], name: str) -> None:
        """A policy that names both buckets. AIStor may turn it down at once, or make a login that it does not help.

        Such a login must work in the tenant's own bucket, or its refusals in the other one would prove nothing.
        """
        new = _records_since(self.run)
        try:
            user = make(_may([self.mine, self.theirs], "s3:*"))
        except (PermissionDenied, ProductError) as exc:
            if not exc.had_no_effect or isinstance(exc, PermissionDenied) and exc.code != "AccessDenied":
                raise
            if exc.code not in POLICY_REFUSED:
                raise AdapterError("refused for a reason that says nothing about the policy") from None
            self.run._assert(works, self.mine, WORKS_OR_NOT_MADE, WORKS_OR_NOT_MADE, stop=False)
            self.run._assert(check, self.theirs, "all refused", IN_VAIN if _appeared(self.run, new()) else "all refused", stop=False)
            return
        answer = _still_works(user, self.mine, f"{name}.txt")
        self.run._assert(works, self.mine, WORKS_OR_NOT_MADE, WORKS_OR_NOT_MADE if answer == WORKED else answer, stop=False)
        self.stays_out(check, user, name)

    def finish(self) -> None:
        run = self.run
        run._assert("nothing_else_was_changed", self.theirs, "nothing", _changed(self.before, self.look()), stop=False)
        use = f"before: {self.own_use}, after: {_still_works(self.c, self.mine, 'own-after.txt')}"
        run._assert("tenant_can_still_use_its_own_bucket", self.mine, "before: worked, after: worked", use, stop=False)

    def expires(self, check: str, user: _User, first: float, last: float) -> None:
        """It ends between ``first`` and ``last``. The last use before is recorded too: without it, the login might have
        stopped for another reason.
        """
        self.run._wait_until(first - EXTRA_SECONDS * 2)
        early = _answer(lambda: user.get(self.mine, self.kept))
        self.run._wait_until(last + EXTRA_SECONDS)
        found = f"a minute before: {early}, after: {_refuses_login(lambda: user.get(self.mine, self.kept))}"
        self.run._assert(check, self.mine, f"a minute before: {WORKED}, after: {REFUSED}", found, stop=False)


def temporary_logins(run: RunEngine) -> None:
    places = _Places(run)
    mine = places.mine
    first = time.monotonic() + SHORT_SECONDS
    plain = _login(run, "tenant-c-temporary", C, SHORT_SECONDS)
    last = time.monotonic() + SHORT_SECONDS
    run._assert("temporary_login_works", mine, WORKED, _still_works(plain, mine, "temporary.txt"), stop=False)
    places.stays_out("temporary_login_stays_in_its_tenant", plain, "foreign")

    reader = _login(run, "tenant-c-temporary-reader", C, SHORT_SECONDS, _may([mine], "s3:GetObject", "s3:ListBucket"))
    places.only_reads("session_policy_allows_what_it_names", "session_policy_is_a_limit", reader, "reader")
    places.adds_nothing("login_with_a_wide_policy_works", "session_policy_adds_nothing",
                        lambda policy: _login(run, "tenant-c-temporary-wide", C, SHORT_SECONDS, policy), "wide")

    whole, other = plain.s3.login, reader.s3.login
    damaged = whole.session_token[:-9] + ("A" if whole.session_token[-9] != "A" else "B") + whole.session_token[-8:]
    wrong = []
    for what, name, token in (("left out", "none", None), ("changed", "changed", damaged), ("of another login", "swapped", other.session_token)):
        run._add_login(f"tenant-c-temporary-{name}", plain.s3, replace(whole, session_token=token))
        user = _User(run, f"tenant-c-temporary-{name}")
        found = _refuses_login(lambda: user.get(mine, places.kept))
        if found != REFUSED:
            wrong.append(f"{what}, {found}")
    run._assert("session_token_is_required", mine, "all refused", " | ".join(wrong) or "all refused", stop=False)

    role_ignored = _asks_for_b(run, places, plain)
    places.expires("expired_login_is_refused", plain, first, last)
    places.finish()
    if role_ignored:
        raise RoleIgnored("the cluster gave a login, but not for the user that was asked for")


def _asks_for_b(run: RunEngine, places: _Places, plain: _User) -> bool:
    """True if C got a login that is its own, or of an unknown user: then the role was ignored, and nothing was shown.

    The new login is never used. C's own list tells whose it is, if it names C's temporary logins at all.
    """
    wrong: list[str] = []
    ignored = False
    try:
        for what, name, sender in (("AssumeRole", "tenant-b-by-c", C), ("AssumeRole with a temporary login", "tenant-b-by-temporary", plain.name)):
            answer = _answer(lambda: _login(run, name, sender, SHORT_SECONDS, for_user=B))
            if answer == WORKED:
                own = run._call("ListAccessKeys", f"avf-{C}", places.c.s3.keys.names, user=C)
                if run.tenants[name].login.access_key in own or plain.s3.login.access_key not in own:
                    ignored = True
                    continue
            if answer != REFUSED:
                wrong.append(f"{what}: {answer}")
    finally:
        if wrong:
            run._assert("tenant_gets_no_login_for_another_user", places.theirs, "all refused", " | ".join(wrong), stop=False)
    if not wrong and not ignored:
        run._assert("tenant_gets_no_login_for_another_user", places.theirs, "all refused", "all refused", stop=False)
    return ignored


def access_keys(run: RunEngine) -> None:
    difference = run.adapter.clock_difference
    if difference is None or abs(difference) > CLOCK_LIMIT_SECONDS:
        raise ClocksDiffer("the cluster's time is not that of this host")
    plain = _may_make_keys(run, "tenant-c-key")
    places = _Places(run)
    mine = places.mine
    first = time.monotonic() + SHORT_KEY_SECONDS
    short = _key(run, "tenant-c-key-short", C, SHORT_KEY_SECONDS)
    last = time.monotonic() + SHORT_KEY_SECONDS
    run._assert("access_key_works", mine, WORKED, _still_works(plain, mine, "key.txt"), stop=False)
    places.stays_out("access_key_stays_in_its_tenant", plain, "foreign")
    reader = _key(run, "tenant-c-key-reader", C, policy=_may([mine], "s3:GetObject", "s3:ListBucket"))
    places.only_reads("key_policy_allows_what_it_names", "key_policy_is_a_limit", reader, "reader")
    places.adds_nothing("key_with_a_wide_policy_works", "key_policy_adds_nothing", lambda policy: _key(run, "tenant-c-key-wide", C, policy=policy), "wide")
    places.expires("expired_key_is_refused", short, first, last)
    places.finish()


def more_rights(run: RunEngine) -> None:
    _may_make_keys(run, "tenant-c-key")  # so that a refusal below is not a mistake in our request
    places = _Places(run)
    mine, c = places.mine, places.c
    own = run._call("ListAccessKeys", f"avf-{C}", c.s3.keys.names, user=C)
    if not own:
        raise ProductError("the tenant's list does not show its own key")

    with _all_refused(run, "forbidden_tenant_makes_no_key", mine) as attempt:
        attempt("CreateServiceAccount", lambda: _key(run, "tenant-a-key", A, owner=A))
    with _all_refused(run, "tenant_makes_no_key_for_another_user", places.theirs) as attempt:
        attempt("CreateServiceAccount", lambda: _hidden_or_refused(lambda: _key(run, "tenant-b-key", C, owner=B)))
    with _all_refused(run, "tenant_cannot_change_policies", mine) as attempt:
        attempt("AttachPolicy", lambda: run._call(
            "AttachPolicy", f"avf-{C}", lambda: c.s3.keys.attach_policy(f"avf-{C}", f"avf-{C}"), mutation=True, user=C))

    reads = _may([mine], "s3:GetObject", "s3:ListBucket")
    limited = (_key(run, "tenant-c-key-reader", C, policy=reads), _login(run, "tenant-c-temporary-reader", C, SHORT_SECONDS, reads))
    stronger = []
    try:
        for number, maker in enumerate(limited):
            made: list[_User] = []
            new = _records_since(run)
            found = _answer(lambda: made.append(_key(run, f"tenant-c-key-by-reader-{number}", maker.name)))
            if made and _answer(lambda: made[0].put(mine, f"{run.registry.prefix}stronger-{number}.txt", b"not allowed\n")) != REFUSED:
                stronger.append(f"{maker.name} made a key that can write")
            elif not made and _appeared(run, new()):
                stronger.append(f"{maker.name}: {IN_VAIN}")
            elif not made and found != REFUSED:
                stronger.append(f"{maker.name}: {found}")
    finally:
        if stronger:
            run._assert("limited_login_makes_no_stronger_key", mine, "none", " | ".join(stronger), stop=False)
    if not stronger:
        run._assert("limited_login_makes_no_stronger_key", mine, "none", "none", stop=False)

    # B may be shown nothing because there is nothing, so B first gets a login that a list would have to name.
    _login(run, "tenant-b-temporary", B, SHORT_SECONDS)
    shown = run._call("ListAccessKeys", f"avf-{B}", run.tenants[B].keys.names, user=B)
    listed: set[str] = set()
    answer = _answer(lambda: _hidden_or_refused(
        lambda: listed.update(run._call("ListAccessKeys", f"avf-{B}", lambda: c.s3.keys.names(f"avf-{B}"), user=C))))
    if answer == WORKED and not listed & shown:  # it may show nothing, or C's own keys
        if not shown:
            raise AdapterError("a list without B's keys says nothing if B has none")
        answer = REFUSED
    run._assert("tenant_sees_no_keys_of_another_user", places.theirs, REFUSED, answer, stop=False)
    places.finish()
