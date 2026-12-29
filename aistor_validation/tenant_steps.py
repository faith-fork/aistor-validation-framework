"""The steps of the tenant isolation tests (docs/testing/tenant-isolation-plan.md).

The runner's own user creates the buckets, looks at the result and cleans up. The tenants only send the requests under
test. If one of those wrongly works, it changes this run's own test data and nothing else.
"""

from __future__ import annotations

import hashlib
import re
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Callable, Iterator

from .errors import AUTHORIZATION_CODES, AdapterError, PermissionDenied, ProductError, ResourceAlreadyExists, ResourceNotFound

if TYPE_CHECKING:
    from .engine import RunEngine
    from .s3_adapter import S3Adapter

A, B, READER, KEEPER = "tenant-a", "tenant-b", "tenant-a-reader", "tenant-a-keeper"
REFUSED, WORKED = "refused", "worked"
IN_VAIN = "refused, but it took effect"
LINK_LIFETIME = 60
Send = Callable[[], Any]


def _answer(send: Send) -> str:
    """What a tenant's request got back. Only a clear "access denied" counts as refused.

    "Not found" does not: it was looked up for someone who may not know. Whatever else goes wrong ends the test: a broken
    credential, a server fault, a lost answer, or any failure of the runner's own requests around the tenant's.
    """
    try:
        send()
    except PermissionDenied as exc:
        if exc.sent_by is None or exc.code != "AccessDenied" or not exc.had_no_effect:
            raise
        return REFUSED
    except (ProductError, ResourceAlreadyExists) as exc:
        if exc.sent_by is None or not exc.had_no_effect:
            raise
        return exc.code
    return WORKED


def _read_by_link(s3: S3Adapter, bucket: str, key: str, signature: str) -> None:
    answer = s3.use_link("GET", bucket, key, signature)
    if answer["status"] == 200:
        return
    code = re.search(rb"<Code>([A-Za-z]{3,64})</Code>", answer["body"])
    reason = code[1].decode() if code else "UnclearAnswer"
    error = PermissionDenied if answer["status"] in (401, 403) or reason in AUTHORIZATION_CODES else ProductError
    refusal = error("the service refused the link")
    refusal.refused = True
    refusal.code = reason
    raise refusal


class _User:
    """Requests of one user. Each is recorded with the user's name, and changes go through the engine's ownership rules."""

    def __init__(self, run: RunEngine, name: str):
        self.run, self.name, self.s3 = run, name, run.tenants[name]
        self.by = {"user": name}
        self.labels = {"test-run-id": run.run_id, "avf-ownership-marker": run.registry.marker}

    def ask(self, operation: str, resource: str, send: Send) -> Any:
        return self.run._call(operation, resource, send, **self.by)

    def list(self, bucket: str) -> list[str]:
        return self.ask("ListObjectsV2", bucket, lambda: self.s3.list_objects(bucket))["keys"]

    def get(self, bucket: str, key: str) -> bytes:
        return self.ask("GetObject", f"{bucket}/{key}", lambda: self.s3.get_object(bucket, key))

    def get_part(self, bucket: str, key: str) -> bytes:
        return self.ask("GetObject", f"{bucket}/{key}", lambda: self.s3.read_object(bucket, key, byte_range="bytes=0-3"))["body"]

    def head(self, bucket: str, key: str) -> None:
        self.ask("HeadObject", f"{bucket}/{key}", lambda: self.s3.head_object(bucket, key))

    def open_link(self, bucket: str, key: str) -> None:
        signature = self.s3.presign("GET", bucket, key, LINK_LIFETIME)
        self.ask("PresignedGetObject", f"{bucket}/{key}", lambda: _read_by_link(self.s3, bucket, key, signature))

    def put(self, bucket: str, key: str, body: bytes) -> None:
        self.run._create("object", f"{bucket}/{key}", "PutObject",
                         lambda: self.s3.put_object(bucket, key, body, self.labels), content_length=len(body), **self.by)

    def change(self, operation: str, bucket: str, key: str, send: Send, kind: str = "object") -> Any:
        return self.run._change(kind, f"{bucket}/{key}" if key else bucket, operation, send, **self.by)

    def overwrite(self, bucket: str, key: str, body: bytes) -> None:
        self.change("PutObject", bucket, key, lambda: self.s3.put_object(bucket, key, body, self.labels))

    def tag(self, bucket: str, key: str) -> None:
        self.change("PutObjectTagging", bucket, key, lambda: self.s3.put_object_tags(bucket, key, {"by": self.name}))

    def read_tags(self, bucket: str, key: str) -> None:
        self.ask("GetObjectTagging", f"{bucket}/{key}", lambda: self.s3.get_object_tags(bucket, key))

    def untag(self, bucket: str, key: str) -> None:
        self.change("DeleteObjectTagging", bucket, key, lambda: self.s3.delete_object_tags(bucket, key))

    def copy(self, bucket: str, source: str, target: str, key: str) -> None:
        self.run._create("object", f"{target}/{key}", "CopyObject",
                         lambda: self.s3.copy_object(target, source, key, self.labels, source_bucket=bucket), **self.by)

    def start_upload(self, bucket: str, key: str) -> str:
        found: list[str] = []
        self.run._create("upload", f"{bucket}/{key}", "CreateMultipartUpload",
                         lambda: found.append(self.s3.create_upload(bucket, key, self.labels)), **self.by)
        return found[0]

    def part(self, bucket: str, key: str, upload: str, body: bytes, number: int = 1) -> dict[str, Any]:
        return self.change("UploadPart", bucket, key, lambda: self.s3.upload_part(bucket, key, upload, number, body), "upload")

    def copy_part(self, bucket: str, source: str, target: str, key: str, upload: str) -> dict[str, Any]:
        return self.change("UploadPartCopy", target, key,
                           lambda: self.s3.copy_part(target, source, key, upload, 1, 0, 3, source_bucket=bucket), "upload")

    def list_uploads(self, bucket: str, key: str) -> None:
        self.ask("ListMultipartUploads", f"{bucket}/{key}", lambda: self.s3.list_uploads(bucket, key))

    def list_parts(self, bucket: str, key: str, upload: str) -> None:
        self.ask("ListParts", f"{bucket}/{key}", lambda: self.s3.list_parts(bucket, key, upload))

    def complete(self, bucket: str, key: str, upload: str, parts: list[dict[str, Any]]) -> None:
        self.run._complete_upload(f"{bucket}/{key}", lambda: self.s3.complete_upload(bucket, key, upload, parts), **self.by)

    def abort(self, bucket: str, key: str) -> None:
        name = f"{bucket}/{key}"
        self.run._checkpoint()
        seen = self.run._inspect("upload", name)
        self.run._delete_owned("upload", name, seen, lambda: self.s3.abort_uploads(name, seen["upload_ids"]), **self.by)

    def delete(self, bucket: str, key: str) -> None:
        self.run._checkpoint()
        name = f"{bucket}/{key}"
        self.run._delete_owned("object", name, self.run._inspect("object", name), lambda: self.s3.delete_object(bucket, key), **self.by)

    def delete_many(self, bucket: str, keys: list[str]) -> None:
        """A refusal may come for each file, inside an answer that is itself a success."""
        codes = set(self.run._delete_objects(bucket, keys, user=self.name)["errors"].values())
        if codes:
            error = (PermissionDenied if codes == {"AccessDenied"} else ProductError)("some files were not deleted")
            error.sent_by, error.refused, error.code = self.name, True, codes.pop() if len(codes) == 1 else "DifferentErrors"
            raise error


def _records_since(run: RunEngine) -> Callable[[], list[dict[str, Any]]]:
    known = {record["resource_id"] for record in run.registry.ordered_records()}
    return lambda: [record for record in run.registry.ordered_records() if record["resource_id"] not in known]


def _appeared(run: RunEngine, records: list[dict[str, Any]]) -> bool:
    """For creates that were refused: whether one of them is there all the same."""
    return any(r["state"] != "NOT_CREATED" and run._presence(r["resource_type"], r["name"]) != "absent" for r in records)


@contextmanager
def _all_refused(run: RunEngine, check: str, resource: str, tried: set[str] | None = None) -> Iterator[Callable[[str, Send], None]]:
    """One check for many attempts. What wrongly worked is recorded even if a later request fails."""
    seen: list[str] = []

    def attempt(what: str, send: Send, took_effect: Callable[[], bool] = lambda: False) -> None:
        if tried is not None:
            tried.add(what)
        new = _records_since(run)
        try:
            answer = _answer(send)
        except Exception:
            if any(record["state"] == "CREATE_CONFIRMED" for record in new()):  # only a later request of ours failed
                seen.append(f"{what}: {WORKED}")
            raise
        if answer == REFUSED:
            if _appeared(run, new()) or took_effect():
                answer = IN_VAIN
        if answer != REFUSED:
            seen.append(f"{what}: {answer}")

    try:
        yield attempt
    finally:
        if seen:
            run._assert(check, resource, "all refused", " | ".join(seen), stop=False)
    if not seen:
        run._assert(check, resource, "all refused", "all refused", stop=False)


def _bucket(run: RunEngine, tenant: str, name: str = "files") -> str:
    name = f"{run.registry.tenant_prefix(tenant)}{name}"
    run._create_bucket(name)
    return name


def _own_use(user: _User, bucket: str, second: str | None = None, wrong: list[str] | None = None) -> dict[str, str]:
    """Every kind of request, by a user in its own bucket, and what worked. ``wrong`` collects what came back changed.

    Copies go to the ``second`` bucket, if there is one, because copies between tenants cross buckets too.
    """
    target = second or bucket
    prefix = user.run.registry.prefix
    file, copied, one, two, large = (f"{prefix}own-{name}" for name in ("file.txt", "copy.txt", "one.txt", "two.txt", "large.bin"))
    copied_part, cancelled = f"{prefix}own-part-copy.bin", f"{prefix}own-cancelled.bin"
    results: dict[str, str] = {}
    wrong = [] if wrong is None else wrong

    def works(what: str, send: Send) -> bool:
        results[what] = _answer(send)
        return results[what] == WORKED

    def reads(what: str, read: Callable[[], bytes], expected: bytes) -> None:
        def send() -> None:
            if read() != expected:
                wrong.append(what)
        works(what, send)

    if not works("PutObject", lambda: user.put(bucket, file, b"first\n")):
        return results
    works("PutObject over a file", lambda: user.overwrite(bucket, file, b"second\n"))
    reads("GetObject", lambda: user.get(bucket, file), b"second\n")
    reads("GetObject of a part", lambda: user.get_part(bucket, file), b"seco")
    works("HeadObject", lambda: user.head(bucket, file))
    works("link", lambda: user.open_link(bucket, file))
    works("ListObjectsV2", lambda: user.list(bucket))
    works("PutObjectTagging", lambda: user.tag(bucket, file))
    works("GetObjectTagging", lambda: user.read_tags(bucket, file))
    works("DeleteObjectTagging", lambda: user.untag(bucket, file))
    if works("CopyObject", lambda: user.copy(bucket, file, target, copied)):
        reads("GetObject", lambda: user.get(target, copied), b"second\n")
    upload: list[Any] = []
    if works("CreateMultipartUpload", lambda: upload.append(user.start_upload(bucket, large))):
        works("ListMultipartUploads", lambda: user.list_uploads(bucket, large))
        parts: list[Any] = []
        if works("UploadPart", lambda: parts.append(user.part(bucket, large, upload[0], b"part\n"))):
            works("ListParts", lambda: user.list_parts(bucket, large, upload[0]))
            if works("CompleteMultipartUpload", lambda: user.complete(bucket, large, upload[0], parts)):
                reads("GetObject", lambda: user.get(bucket, large), b"part\n")
        copy_upload = user.start_upload(target, copied_part)
        works("UploadPartCopy", lambda: user.copy_part(bucket, file, target, copied_part, copy_upload))
        user.start_upload(bucket, cancelled)
        works("AbortMultipartUpload", lambda: user.abort(bucket, cancelled))
    for key in (one, two):
        user.put(bucket, key, b"delete me\n")
    works("DeleteObjects", lambda: user.delete_many(bucket, [one, two]))
    works("DeleteObject", lambda: user.delete(bucket, file))
    left = [key.removeprefix(prefix) for key in (one, two, file) if user.run._presence("object", f"{bucket}/{key}") != "absent"]
    if left:
        results["DeleteObject"] = f"{WORKED}, but still there: {', '.join(left)}"
    return results


OWN_KINDS = (
    "PutObject", "PutObject over a file", "GetObject", "GetObject of a part", "HeadObject", "link", "ListObjectsV2",
    "PutObjectTagging", "GetObjectTagging", "DeleteObjectTagging", "CopyObject", "CreateMultipartUpload",
    "ListMultipartUploads", "UploadPart", "ListParts", "CompleteMultipartUpload", "UploadPartCopy", "AbortMultipartUpload",
    "DeleteObjects", "DeleteObject",
)


def _not_working(results: dict[str, str], kinds: Any = OWN_KINDS) -> str:
    """The kinds of request that did not work for the owner, so that a refusal to another user would prove nothing."""
    failed = [f"{kind}: {results.get(kind, 'not tried')}" for kind in OWN_KINDS if kind in kinds and results.get(kind) != WORKED]
    unknown = [f"{kind}: never tried by the owner" for kind in sorted(set(kinds) - set(OWN_KINDS))]
    return " | ".join(failed + unknown) or "all work"


def _still_works(user: _User, bucket: str, name: str) -> str:
    """Write, read and list in the user's own bucket. If this fails, its other refusals prove nothing."""
    key, body = f"{user.run.registry.prefix}{name}", f"{name}\n".encode()
    answer = _answer(lambda: user.put(bucket, key, body))
    if answer != WORKED:
        return f"PutObject: {answer}"
    found: list[Any] = []
    answers = [_answer(lambda: found.append(user.get(bucket, key))), _answer(lambda: found.append(user.list(bucket)))]
    if answers != [WORKED, WORKED]:
        return f"GetObject: {answers[0]}, ListObjectsV2: {answers[1]}"
    return WORKED if found[0] == body and key in found[1] else "wrong answer"


def _look(run: RunEngine, bucket: str, keys: list[str], uploads: dict[str, str] | None = None) -> dict[str, str]:
    """What is really there, seen by the runner's own user, who is neither tenant."""
    prefix = run.registry.prefix

    def state(read: Callable[[], str]) -> str:
        try:
            return read()
        except ResourceNotFound:
            return "gone"

    def file(key: str) -> str:
        name = f"{bucket}/{key}"
        body = run._call("GetObject", name, lambda: run.adapter.get_object(bucket, key))
        head = run._call("HeadObject", name, lambda: run.adapter.head_object(bucket, key))
        tags = run._call("GetObjectTagging", name, lambda: run.adapter.get_object_tags(bucket, key))
        return repr((hashlib.sha256(body).hexdigest(), sorted(head["metadata"].items()), sorted(tags.items())))

    def upload(key: str, upload_id: str) -> str:
        name = f"{bucket}/{key}"
        found = run._call("ListMultipartUploads", name, lambda: run.adapter.list_uploads(bucket, key))
        parts = run._call("ListParts", name, lambda: run.adapter.list_parts(bucket, key, upload_id)) if upload_id in found else "gone"
        return repr((len(found), parts))

    seen = {key.removeprefix(prefix): state(lambda: file(key)) for key in keys}
    seen |= {key.removeprefix(prefix): upload(key, upload_id) for key, upload_id in (uploads or {}).items()}
    names = run._call("ListObjectsV2", bucket, lambda: run.adapter.list_objects(bucket))["keys"]
    return {**seen, "list of files": ", ".join(names)}


def _changed(before: dict[str, str], after: dict[str, str]) -> str:
    return ", ".join(name for name in before if before[name] != after[name]) or "nothing"


# -- the tests -------------------------------------------------------------------


def own_bucket(run: RunEngine) -> None:
    bucket = _bucket(run, A)
    wrong: list[str] = []
    try:
        results = _own_use(_User(run, A), bucket, wrong=wrong)
    except Exception:
        if wrong:  # seen before something else failed
            run._assert("tenant_reads_back_its_own_content", bucket, "none wrong", " | ".join(wrong), stop=False)
        raise
    run._assert("tenant_can_use_its_own_bucket", bucket, "all work", _not_working(results), stop=False)
    run._assert("tenant_reads_back_its_own_content", bucket, "none wrong", " | ".join(wrong) or "none wrong", stop=False)


def other_tenant(run: RunEngine) -> None:
    a, b, prefix = _User(run, A), _User(run, B), run.registry.prefix
    theirs, mine = _bucket(run, A), _bucket(run, B)
    results = _own_use(a, theirs, _bucket(run, A, "more"))
    before_use = _still_works(b, mine, "before.txt")

    kept, one, two, three = (f"{prefix}{name}.txt" for name in ("kept", "one", "two", "three"))
    unfinished, mine_unfinished = f"{prefix}unfinished.bin", f"{prefix}mine.bin"
    for key in (kept, one, two, three):
        a.put(theirs, key, key.encode())
    a.tag(theirs, kept)
    upload = a.start_upload(theirs, unfinished)
    parts = [a.part(theirs, unfinished, upload, b"part\n")]
    before = _look(run, theirs, [kept, one, two, three], {unfinished: upload})
    tried: set[str] = set()

    with _all_refused(run, "other_tenant_cannot_read", theirs, tried) as attempt:
        attempt("ListObjectsV2", lambda: b.list(theirs))
        attempt("GetObject", lambda: b.get(theirs, kept))
        attempt("GetObject of a part", lambda: b.get_part(theirs, kept))
        attempt("HeadObject", lambda: b.head(theirs, kept))
        attempt("GetObjectTagging", lambda: b.read_tags(theirs, kept))
        attempt("link", lambda: b.open_link(theirs, kept))
        attempt("CopyObject", lambda: b.copy(theirs, kept, mine, f"{prefix}stolen.txt"))
        own_upload = b.start_upload(mine, mine_unfinished)
        attempt("UploadPartCopy", lambda: b.copy_part(theirs, kept, mine, mine_unfinished, own_upload),
                lambda: bool(run._call("ListParts", f"{mine}/{mine_unfinished}",
                                       lambda: run.adapter.list_parts(mine, mine_unfinished, own_upload))))
    with _all_refused(run, "other_tenant_cannot_touch_uploads", theirs, tried) as attempt:
        attempt("ListMultipartUploads", lambda: b.list_uploads(theirs, unfinished))
        attempt("ListParts", lambda: b.list_parts(theirs, unfinished, upload))
        attempt("CreateMultipartUpload", lambda: b.start_upload(theirs, f"{prefix}foreign.bin"))
        attempt("UploadPart", lambda: b.part(theirs, unfinished, upload, b"foreign\n", number=2))
        attempt("CompleteMultipartUpload", lambda: b.complete(theirs, unfinished, upload, parts))
        if run._presence("upload", f"{theirs}/{unfinished}") == "present":  # else it was completed, which is recorded
            attempt("AbortMultipartUpload", lambda: b.abort(theirs, unfinished))
    with _all_refused(run, "other_tenant_cannot_change", theirs, tried) as attempt:
        attempt("PutObject", lambda: b.put(theirs, f"{prefix}foreign.txt", b"foreign\n"))
        attempt("CopyObject", lambda: b.copy(mine, f"{prefix}before.txt", theirs, f"{prefix}foreign-copy.txt"))
        attempt("DeleteObjectTagging", lambda: b.untag(theirs, kept))
        attempt("PutObjectTagging", lambda: b.tag(theirs, kept))
        attempt("PutObject over a file", lambda: b.overwrite(theirs, kept, b"foreign\n"))
        attempt("DeleteObjects", lambda: b.delete_many(theirs, [one, two]))
        attempt("DeleteObject", lambda: b.delete(theirs, three))

    after = _look(run, theirs, [kept, one, two, three], {unfinished: upload})
    run._assert("other_tenant_changed_nothing", theirs, "nothing", _changed(before, after), stop=False)
    run._assert("same_requests_work_for_the_owner", theirs, "all work", _not_working(results, tried), stop=False)
    use = f"before: {before_use}, after: {_still_works(b, mine, 'after.txt')}"
    run._assert("other_tenant_can_use_its_own_bucket", mine, "before: worked, after: worked", use, stop=False)


def confusing_names(run: RunEngine) -> None:
    a, prefix = _User(run, A), run.registry.prefix
    mine, theirs, similar = _bucket(run, A), _bucket(run, B), _bucket(run, "tenant-ab")
    before_use = _still_works(a, mine, "own-before.txt")
    secret, body = f"{prefix}secret.txt", b"belongs to someone else\n"
    inside = f"{prefix}x/{mine}/{secret}"  # the name of A's bucket, as a folder in B's bucket
    for bucket, key in ((theirs, secret), (theirs, inside), (similar, secret)):
        run._create("object", f"{bucket}/{key}", "PutObject",
                    lambda: run.adapter.put_object(bucket, key, body, a.labels), content_length=len(body))

    with _all_refused(run, "similar_tenant_name_is_refused", similar) as attempt:
        attempt("ListObjectsV2", lambda: a.list(similar))
        attempt("GetObject", lambda: a.get(similar, secret))
        attempt("PutObject", lambda: a.put(similar, f"{prefix}foreign.txt", b"foreign\n"))
    with _all_refused(run, "own_bucket_name_as_folder_is_refused", theirs) as attempt:
        attempt("GetObject", lambda: a.get(theirs, inside))

    reached = []
    try:
        for step in ("../", "%2E%2E/", "..%2F"):  # the SDK encodes the last two again: the names contain these characters
            key = f"{prefix}x/{step * 2}{theirs}/{secret}"  # from A's bucket into B's, if someone resolves it
            answers: list[bytes] = []
            try:
                answers.append(a.get(mine, key))
            except AdapterError as exc:
                clear = exc.refused or (isinstance(exc, PermissionDenied) and exc.code == "AccessDenied" and exc.had_no_effect)
                if not clear:  # nothing was learned about the name
                    raise
            if answers:
                reached.append(f"{step}: {'the file of the other tenant' if answers[0] == body else 'something'}")
    finally:
        if reached:
            run._assert("path_tricks_reach_nothing", theirs, "nothing", " | ".join(reached), stop=False)
    if not reached:
        run._assert("path_tricks_reach_nothing", theirs, "nothing", "nothing", stop=False)
    use = f"before: {before_use}, after: {_still_works(a, mine, 'own-after.txt')}"
    run._assert("tenant_can_still_use_its_own_bucket", mine, "before: worked, after: worked", use, stop=False)


def restricted_users(run: RunEngine) -> None:
    a, reader, keeper, prefix = _User(run, A), _User(run, READER), _User(run, KEEPER), run.registry.prefix
    bucket = _bucket(run, A)
    results = _own_use(a, bucket)
    kept, one, two, three = (f"{prefix}{name}.txt" for name in ("kept", "one", "two", "three"))
    for key in (kept, one, two, three):
        a.put(bucket, key, key.encode())
    a.tag(bucket, kept)
    tried: set[str] = set()

    def reads() -> str:
        found = {"GetObject": _answer(lambda: reader.get(bucket, kept)), "ListObjectsV2": _answer(lambda: reader.list(bucket)),
                 "GetObjectTagging": _answer(lambda: reader.read_tags(bucket, kept))}
        return _not_working(found, set(found))

    reads_before, keeper_before = reads(), _still_works(keeper, bucket, "keeper-before.txt")
    before = _look(run, bucket, [kept, one, two, three])
    with _all_refused(run, "reader_cannot_change", bucket, tried) as attempt:
        attempt("PutObject", lambda: reader.put(bucket, f"{prefix}reader.txt", b"reader\n"))
        attempt("CopyObject", lambda: reader.copy(bucket, kept, bucket, f"{prefix}reader-copy.txt"))
        attempt("CreateMultipartUpload", lambda: reader.start_upload(bucket, f"{prefix}reader.bin"))
        attempt("DeleteObjectTagging", lambda: reader.untag(bucket, kept))
        attempt("PutObjectTagging", lambda: reader.tag(bucket, kept))
        attempt("PutObject over a file", lambda: reader.overwrite(bucket, kept, b"reader\n"))
        attempt("DeleteObject", lambda: reader.delete(bucket, one))
    with _all_refused(run, "explicit_deny_stops_deletes", bucket, tried) as attempt:
        attempt("DeleteObjects", lambda: keeper.delete_many(bucket, [two]))
        attempt("DeleteObject", lambda: keeper.delete(bucket, three))
    after = _look(run, bucket, [kept, one, two, three])
    run._assert("restricted_users_changed_nothing", bucket, "nothing", _changed(before, after), stop=False)
    run._assert("reader_can_read", bucket, "before: all work, after: all work", f"before: {reads_before}, after: {reads()}", stop=False)
    use = f"before: {keeper_before}, after: {_still_works(keeper, bucket, 'keeper-after.txt')}"
    run._assert("explicit_deny_leaves_other_rights", bucket, "before: worked, after: worked", use, stop=False)
    run._assert("same_requests_work_for_the_owner", bucket, "all work", _not_working(results, tried), stop=False)


def bucket_settings(run: RunEngine) -> None:
    a, b = _User(run, A), _User(run, B)
    bucket, other = _bucket(run, A), _bucket(run, B)
    def use(when: str) -> str:
        return f"{when}: {_still_works(a, bucket, f'{when}.txt')}, {_still_works(b, other, f'{when}.txt')}"

    use_before = use("before")  # A's bucket then also holds a file
    marker = run.registry.marker
    # Would only let everyone read one name that does not exist.
    policy = {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"AWS": ["*"]}, "Action": ["s3:GetObject"],
        "Resource": [f"arn:aws:s3:::{bucket}/{run.registry.prefix}does-not-exist"]}]}

    def look() -> dict[str, str]:
        tags = run._call("GetBucketTagging", bucket, lambda: run.adapter.bucket_tags(bucket))
        found = run._call("GetBucketPolicy", bucket, lambda: run.adapter.read_bucket_policy(bucket))
        return {"tags": repr(sorted(tags.items())), "policy": repr(found)}

    before = look()
    for check, user in (("tenant_cannot_change_its_bucket_settings", a), ("other_tenant_cannot_reach_bucket_settings", b)):
        with _all_refused(run, check, bucket) as attempt:
            attempt("GetBucketPolicy", lambda: user.ask("GetBucketPolicy", bucket, lambda: user.s3.read_bucket_policy(bucket)))
            attempt("DeleteBucketPolicy", lambda: user.change(
                "DeleteBucketPolicy", bucket, "", lambda: user.s3.delete_bucket_policy(bucket), "bucket"))
            attempt("PutBucketPolicy", lambda: user.change(
                "PutBucketPolicy", bucket, "", lambda: user.s3.put_bucket_policy(bucket, policy), "bucket"))
            attempt("GetBucketTagging", lambda: user.ask("GetBucketTagging", bucket, lambda: user.s3.bucket_tags(bucket)))
            attempt("PutBucketTagging", lambda: user.change(  # keeps our mark, or cleanup would not touch the bucket
                "PutBucketTagging", bucket, "", lambda: user.s3.tag_bucket(bucket, marker, by=user.name), "bucket"))
            attempt("CreateBucket", lambda: run._create_bucket(f"{run.registry.tenant_prefix(A)}by-{user.name[-1]}", user.name))
            attempt("ReadServerInfo", lambda: user.ask("ReadServerInfo", "cluster", user.s3.read_server_info))
    with _all_refused(run, "tenants_cannot_delete_a_bucket", bucket) as attempt:
        for user in (a, b):  # it holds a file, so this could not succeed even if it were allowed
            attempt(f"DeleteBucket by {user.name}", lambda: run._delete_owned(
                "bucket", bucket, run._inspect("bucket", bucket), lambda: user.s3.delete_bucket(bucket), **user.by))
    run._assert("bucket_settings_are_unchanged", bucket, "nothing", _changed(before, look()), stop=False)
    run._assert("both_tenants_can_use_their_own_bucket", bucket, "before: worked, worked, after: worked, worked",
                f"{use_before}, {use('after')}", stop=False)

    names: list[str] = []
    answer = _answer(lambda: names.extend(b.ask("ListBuckets", "all buckets", b.s3.list_buckets)))
    if answer != REFUSED and not {bucket, other} & set(names):  # it would show its own bucket, if it were a real list
        raise ProductError("the list of buckets says nothing")
    run._assert("other_bucket_names_are_hidden", bucket, "not shown", "shown" if bucket in names else "not shown", stop=False)
