"""The steps of the tests of access keys and temporary logins (docs/testing/tenant-credentials-plan.md, part A).

Tenant C makes them itself; no administrator is involved. If an attempt wrongly works, it reaches this run's own test data
or makes a key that is registered, marked and expires. A login for another user that is wrongly given is never used.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable

from .errors import AdapterError, NotOffered, PermissionDenied, ProductError
from .tenant_keys import REFUSED_LOGIN
from .tenant_steps import A, B, REFUSED, WORKED, _all_refused, _answer, _bucket, _changed, _look, _still_works, _User

if TYPE_CHECKING:
    from .engine import RunEngine

C = "tenant-c"
SHORT_SECONDS = 900  # the shortest that AIStor documents for a temporary login
KEY_SECONDS = 3600  # every other key is gone after an hour, whatever happens to this program
EXTRA_SECONDS = 30  # for clocks that differ
_WHO = "arn:minio:iam:::role/builtin/avf-{}"


def _login(run: RunEngine, name: str, user: str, seconds: int, policy: dict[str, Any] | None = None, for_user: str | None = None) -> _User:
    """A temporary login. It cannot be deleted, so the report says until when it may work."""
    run._note_temporary_login(name, seconds)
    s3 = run.tenants[user]

    def send() -> None:
        run._add_login(name, s3, s3.temporary_login(seconds, policy, _WHO.format(for_user) if for_user else None))

    run._call("AssumeRole", f"avf-{for_user or C}", send, mutation=True, user=user)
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


def _may(bucket: str, *actions: str) -> dict[str, Any]:
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": list(actions), "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"]}]}


def _refuses_login(send: Callable[[], Any]) -> str:
    """For a login that is no longer, or not completely, valid. Several errors say that clearly; "not found" does not."""
    try:
        send()
    except PermissionDenied as exc:
        if exc.sent_by is None or exc.code not in REFUSED_LOGIN or not exc.had_no_effect:
            raise
        return REFUSED
    except ProductError as exc:
        if exc.sent_by is None or not exc.had_no_effect:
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

    def adds_nothing(self, check: str, make: Callable[[dict[str, Any]], _User], name: str) -> None:
        """A policy that names the other tenant's bucket. AIStor may turn it down at once, or make a login that it does not help."""
        try:
            user = make(_may(self.theirs, "s3:*"))
        except (PermissionDenied, ProductError) as exc:
            if exc.sent_by != C or not exc.had_no_effect or (isinstance(exc, PermissionDenied) and exc.code != "AccessDenied"):
                raise
            self.run._assert(check, self.theirs, "all refused", "all refused", stop=False)
            return
        self.stays_out(check, user, name)

    def finish(self) -> None:
        run = self.run
        run._assert("nothing_else_was_changed", self.theirs, "nothing", _changed(self.before, self.look()), stop=False)
        use = f"before: {self.own_use}, after: {_still_works(self.c, self.mine, 'own-after.txt')}"
        run._assert("tenant_can_still_use_its_own_bucket", self.mine, "before: worked, after: worked", use, stop=False)

    def expires(self, check: str, user: _User, deadline: float) -> None:
        """The last use before is recorded too: without it, the login might have stopped for another reason."""
        self.run._wait_until(deadline - EXTRA_SECONDS * 2)
        early = _answer(lambda: user.get(self.mine, self.kept))
        self.run._wait_until(deadline + EXTRA_SECONDS)
        found = f"a minute before: {early}, after: {_refuses_login(lambda: user.get(self.mine, self.kept))}"
        self.run._assert(check, self.mine, f"a minute before: {WORKED}, after: {REFUSED}", found, stop=False)


def temporary_logins(run: RunEngine) -> None:
    places = _Places(run)
    mine = places.mine
    plain = _login(run, "tenant-c-temporary", C, SHORT_SECONDS)
    deadline = time.monotonic() + SHORT_SECONDS
    run._assert("temporary_login_works", mine, WORKED, _still_works(plain, mine, "temporary.txt"), stop=False)
    places.stays_out("temporary_login_stays_in_its_tenant", plain, "foreign")

    reader = _login(run, "tenant-c-temporary-reader", C, SHORT_SECONDS, _may(mine, "s3:GetObject", "s3:ListBucket"))
    places.only_reads("session_policy_allows_what_it_names", "session_policy_is_a_limit", reader, "reader")
    places.adds_nothing("session_policy_adds_nothing", lambda policy: _login(run, "tenant-c-temporary-wide", C, SHORT_SECONDS, policy), "wide")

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

    with _all_refused(run, "tenant_gets_no_login_for_another_user", places.theirs) as attempt:
        attempt("AssumeRole", lambda: _login(run, "tenant-b-by-c", C, SHORT_SECONDS, for_user=B))
        attempt("AssumeRole with a temporary login", lambda: _login(run, "tenant-b-by-temporary", plain.name, SHORT_SECONDS, for_user=B))
    places.expires("expired_login_is_refused", plain, deadline)
    places.finish()


def access_keys(run: RunEngine) -> None:
    plain = _may_make_keys(run, "tenant-c-key")
    places = _Places(run)
    mine = places.mine
    short = _key(run, "tenant-c-key-short", C, SHORT_SECONDS)
    deadline = time.monotonic() + SHORT_SECONDS
    run._assert("access_key_works", mine, WORKED, _still_works(plain, mine, "key.txt"), stop=False)
    places.stays_out("access_key_stays_in_its_tenant", plain, "foreign")
    reader = _key(run, "tenant-c-key-reader", C, policy=_may(mine, "s3:GetObject", "s3:ListBucket"))
    places.only_reads("key_policy_allows_what_it_names", "key_policy_is_a_limit", reader, "reader")
    places.adds_nothing("key_policy_adds_nothing", lambda policy: _key(run, "tenant-c-key-wide", C, policy=policy), "wide")
    places.expires("expired_key_is_refused", short, deadline)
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
        attempt("CreateServiceAccount", lambda: _key(run, "tenant-b-key", C, owner=B))
    with _all_refused(run, "tenant_cannot_change_policies", mine) as attempt:
        attempt("AttachPolicy", lambda: run._call(
            "AttachPolicy", f"avf-{C}", lambda: c.s3.keys.attach_policy(f"avf-{C}", f"avf-{C}"), mutation=True, user=C))

    reads = _may(mine, "s3:GetObject", "s3:ListBucket")
    limited = (_key(run, "tenant-c-key-reader", C, policy=reads), _login(run, "tenant-c-temporary-reader", C, SHORT_SECONDS, reads))
    stronger = []
    try:
        for number, maker in enumerate(limited):
            made: list[_User] = []
            found = _answer(lambda: made.append(_key(run, f"tenant-c-key-by-reader-{number}", maker.name)))
            if made and _answer(lambda: made[0].put(mine, f"{run.registry.prefix}stronger-{number}.txt", b"not allowed\n")) != REFUSED:
                stronger.append(f"{maker.name} made a key that can write")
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
    answer = _answer(lambda: listed.update(run._call("ListAccessKeys", f"avf-{B}", lambda: c.s3.keys.names(f"avf-{B}"), user=C)))
    if answer == WORKED and not listed:
        if not shown:
            raise AdapterError("an empty list says nothing about keys that do not exist")
        answer = REFUSED
    run._assert("tenant_sees_no_keys_of_another_user", places.theirs, REFUSED, answer, stop=False)
    places.finish()
