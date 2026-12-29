"""The tests themselves: what each one is about, what it checks, and its steps.

Steps use the engine's helpers, which save ownership before each create and record every request and check.
Cleanup is not a step: the engine removes and verifies whatever is left.
"""

from __future__ import annotations

import base64
import hashlib
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterator

from . import change_steps, login_steps, replication, tenant_steps
from .errors import AssertionMismatch, ProductError, ResourceAlreadyExists, ResourceNotFound

if TYPE_CHECKING:
    from .engine import RunEngine


SCENARIO_ID = "S3-OBJ-CRUD-FAKE-001"
PROBE_ID = "S3-BKT-PROBE-002"
OBJECT_ID = "S3-OBJ-CRUD-001"
CANCEL_ID = "S3-MPU-002"
VERSIONS_ID = "S3-VSN-001"
PAYLOAD = b"aistor-validation CRUD payload\n"
PART_SIZE = 5 * 1024 * 1024  # the smallest that AWS accepts for every part but the last
SMALL_PART = b"small part\n" * 90
NAMES = (
    "with space.txt", "two  spaces.txt", "a+b.txt", "a b.txt", "a%20b.txt", "100%.txt", "Case.txt", "case.txt",
    "na\u00efve-\u65e5\u672c\u8a9e.txt", "a&b=c;d,e:f$g@h?.txt", "it's (1)!*~#.txt", "folder//file.txt",
    "long/" + "/".join(["n" * 200] * 4) + "/",  # filled up to 1,024 bytes when it is used
)
LINK_SECONDS, LINK_WAIT = 60, 5
SOURCES_READ_ON = "2026-12-26"
_API = "https://docs.aws.amazon.com/AmazonS3/latest/API/API_"
_GUIDE = "https://docs.aws.amazon.com/AmazonS3/latest/userguide/"


@dataclass(frozen=True)
class Check:
    name: str
    text: str
    source: str | None = None  # the AWS page that documents the expected behavior


LOST = Check("stored_object_is_found", "A file that was stored can be read back")  # only recorded when it fails
# A failure of one of these means that stored data came back wrong or not at all, which blocks a release on
# its own. A wrong status, header or metadata does not belong here: that is a difference, not a data failure.
DATA_CHECKS = frozenset({
    "get_object_payload_matches", "overwrite_returns_new_content", "copy_keeps_content", "copy_with_new_metadata_keeps_content",
    "copy_leaves_source_content", "range_returns_no_wrong_bytes", "partial_reads_return_the_content",
    "multipart_content_matches", "replaced_part_is_used", LOST.name, "multi_delete_keeps_other_files",
    "unusual_names_keep_their_content", "conditional_writes_keep_the_right_content", "damaged_uploads_change_nothing",
    "linked_file_is_intact", "link_upload_stores_the_content", "copied_parts_make_the_same_file", "part_copy_leaves_the_source",
    "tenant_reads_back_its_own_content", "current_version_is_the_newest", "overwritten_content_is_kept", "hidden_versions_keep_their_content",
    "removing_the_marker_brings_the_file_back", "each_version_keeps_its_content", "permanent_delete_keeps_the_others",
    "previous_version_becomes_current", "completed_copies_are_there", "copies_have_the_same_content", "deletes_keep_the_other_copies",
    "destination_keeps_its_own_file", "earlier_copies_stay_readable",
})
# A failure of one of these means that someone could do what their policy does not allow. It blocks a release on its own.
ISOLATION_CHECKS = frozenset({
    "other_tenant_cannot_read", "other_tenant_cannot_touch_uploads", "other_tenant_cannot_change", "other_tenant_changed_nothing",
    "similar_tenant_name_is_refused", "own_bucket_name_as_folder_is_refused", "path_tricks_reach_nothing",
    "reader_cannot_change", "explicit_deny_stops_deletes", "restricted_users_changed_nothing",
    "tenant_cannot_change_its_bucket_settings", "other_tenant_cannot_reach_bucket_settings", "tenants_cannot_delete_a_bucket",
    "bucket_settings_are_unchanged",
    "temporary_login_stays_in_its_tenant", "session_policy_is_a_limit", "session_policy_adds_nothing", "session_token_is_required",
    "tenant_gets_no_login_for_another_user", "expired_login_is_refused", "access_key_stays_in_its_tenant", "key_policy_is_a_limit",
    "key_policy_adds_nothing", "expired_key_is_refused", "nothing_else_was_changed", "forbidden_tenant_makes_no_key",
    "tenant_makes_no_key_for_another_user", "tenant_cannot_change_policies", "limited_login_makes_no_stronger_key",
    "tenant_sees_no_keys_of_another_user",
    "group_deny_wins", "leaving_the_group_ends_access", "disabled_group_ends_access", "withdrawn_policy_ends_access",
    "replaced_policy_ends_writes", "disabled_key_is_refused", "deleted_key_is_refused", "revoked_temporary_logins_are_refused",
    "old_secret_is_refused", "disabled_user_is_refused", "removed_user_is_refused", "refused_credentials_changed_nothing",
})


@dataclass(frozen=True)
class Scenario:
    title: str
    about: str
    limits: str  # what a pass does not show
    capability_ids: tuple[str, ...]
    operations: tuple[str, ...]
    checks: tuple[Check, ...]
    steps: Callable[[RunEngine], None] | None  # None: retired, kept to reconcile and report old runs
    permissions: frozenset[str] = frozenset()  # beyond what the adapter always needs
    largest_object: int = len(PAYLOAD)
    users: tuple[str, ...] = ()  # the tenant users of the profile that this one needs
    sources_read_on: str = SOURCES_READ_ON
    needs: str | None = None  # run-all skips this one if that one did not pass
    in_fake: bool = False
    two_clusters: bool = False  # it needs a profile with replication
    outage: bool = False  # the replication is interrupted during the test, by tools/replication_outage.py
    identity: bool = False  # tools/identity_changes.py changes a user, a group and policies during the test
    on_real_cluster: bool = False  # change only after an independent review and with the owner's approval

    @property
    def risk(self) -> str | None:
        """A real run of these needs a confirmation of its own."""
        return "critical" if self.outage or self.identity else "high" if self.two_clusters else None

    @property
    def aws_reference(self) -> str | None:
        """The main AWS page, if every check rests on AWS documentation. Otherwise parity stays unknown."""
        return self.checks[0].source if self.checks and all(check.source for check in self.checks) else None


def _sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _labels(run: RunEngine, **labels: str) -> dict[str, str]:
    return {**labels, "test-run-id": run.run_id, "avf-ownership-marker": run.registry.marker}


def _text(tags: dict[str, str]) -> str:
    return ", ".join(f"{name}={value}" for name, value in sorted(tags.items())) or "none"


def _put(run: RunEngine, bucket: str, key: str, body: bytes, metadata: dict[str, str]) -> str:
    return run._create(
        "object", f"{bucket}/{key}", "PutObject", lambda: run.adapter.put_object(bucket, key, body, metadata),
        content_length=len(body),
    )


# -- ownership probe -------------------------------------------------------------


def _probe(run: RunEngine) -> None:
    """Is a bucket ours if its create was confirmed and it then carries our tag?"""
    marker = run.registry.marker
    bucket = f"{run.registry.prefix}probe"

    bucket_id = run._create_bucket(bucket)
    stored = run._inspect("bucket", bucket)["ownership_marker"]
    # Even without the tag, the decision needs the answer to the repeated create.
    tag_stored = run._assert("tag_set_after_create_is_stored", bucket, marker, stored, stop=False)

    run._checkpoint()
    try:  # creates nothing new, so it needs no record of its own
        run._call("CreateBucket", bucket, lambda: run.adapter.create_bucket(bucket), mutation=True)
        repeated = "success"
    except ResourceAlreadyExists:
        repeated = "conflict"
    run._assert("repeated_create_conflicts", bucket, "conflict", repeated)
    if not tag_stored:
        raise AssertionMismatch("tag_set_after_create_is_stored")

    run._checkpoint()
    run._delete_owned("bucket", bucket, run._inspect("bucket", bucket), lambda: run.adapter.delete_bucket(bucket))
    run._assert("delete_bucket_removed_it", bucket, "absent", run._presence("bucket", bucket))
    run.registry.set_state(bucket_id, "DELETE_CONFIRMED")


def _get(run: RunEngine, name: str, read: Callable[[], Any]) -> Any:
    """Read a file whose write was confirmed. "Not found" then means lost data, not just a failed request."""
    try:
        return run._call("GetObject", name, read)
    except ResourceNotFound:
        run._assert(LOST.name, name, "found", "not found", stop=False)
        raise


@contextmanager
def _content_check(run: RunEngine, check: str, resource: str, expected: str) -> Iterator[list[str]]:
    """One check for many reads. Wrong content that was seen is recorded even if a later request fails."""
    wrong: list[str] = []
    try:
        yield wrong
    finally:
        if wrong:
            run._assert(check, resource, expected, "wrong: " + " | ".join(wrong), stop=False)
    if not wrong:
        run._assert(check, resource, expected, expected, stop=False)


# -- one small object ------------------------------------------------------------


def _crud(run: RunEngine) -> None:
    prefix, marker = run.registry.prefix, run.registry.marker
    bucket, key = f"{prefix}crud", f"{prefix}payload.txt"
    name = f"{bucket}/{key}"

    run._create_bucket(bucket)
    object_id = _put(run, bucket, key, PAYLOAD, _labels(run))

    body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("get_object_payload_matches", name, _sha256(PAYLOAD), _sha256(body))
    head = run._call("HeadObject", name, lambda: run.adapter.head_object(bucket, key))
    run._assert("head_content_length_matches", name, len(PAYLOAD), head["content_length"])
    run._assert("head_metadata_matches", name, run.run_id, head["metadata"].get("test-run-id"))
    run._assert("head_ownership_marker_matches", name, marker, head["metadata"].get("avf-ownership-marker"))

    run._checkpoint()
    run._delete_owned("object", name, run._inspect("object", name), lambda: run.adapter.delete_object(bucket, key))
    run._assert("delete_object_removed_payload", name, "absent", run._presence("object", name))
    run.registry.set_state(object_id, "DELETE_CONFIRMED")


_CRUD_CHECKS = (
    Check("get_object_payload_matches", "The content read back is the content that was stored (SHA-256)"),
    Check("head_content_length_matches", "The reported size is right"),
    Check("head_metadata_matches", "The metadata was kept"),
    Check("head_ownership_marker_matches", "The ownership marker was kept"),
    Check("delete_object_removed_payload", "The object is gone after the delete"),
)
_CRUD_OPERATIONS = (
    "CreateBucket", "PutBucketTagging", "PutObject", "GetObject", "HeadObject", "DeleteObject", "DeleteBucket",
)
_CRUD_ABOUT = (
    "Can an application store a small file, read it back unchanged, see its details, and delete it? The test creates its "
    "own bucket, stores one text file of about 30 bytes, reads it back and compares it, checks its size and metadata, "
    "deletes it, and then deletes the bucket."
)
_CRUD_LIMITS = "It does not cover large files, versioning, policies, encryption or replication."
_PROBE_LIMITS = (
    "It does not cover objects. A failure means that the framework's own safety rule does not work here, not that "
    "AIStor is faulty."
)


# -- everyday objects ------------------------------------------------------------


def _overwrite(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}overwrite", f"{prefix}file.txt"
    name, second = f"{bucket}/{key}", b"second version, longer than the first\n"

    run._create_bucket(bucket)
    _put(run, bucket, key, b"first version\n", _labels(run, stage="first"))
    run._change("object", name, "PutObject",
                lambda: run.adapter.put_object(bucket, key, second, _labels(run, stage="second")))

    body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("overwrite_returns_new_content", name, _sha256(second), _sha256(body), stop=False)
    head = run._call("HeadObject", name, lambda: run.adapter.head_object(bucket, key))
    run._assert("overwrite_reports_new_size", name, len(second), head["content_length"], stop=False)
    run._assert("overwrite_replaces_metadata", name, "second", head["metadata"].get("stage"), stop=False)
    page = run._call("ListObjectsV2", bucket, lambda: run.adapter.list_objects(bucket))
    run._assert("overwrite_lists_object_once", bucket, key, ", ".join(page["keys"]), stop=False)


def _listing(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket = f"{prefix}list"
    short = ("a.txt", "b/1.txt", "b/2.txt", "c.txt", "d.txt")

    def shown(names: list[str]) -> str:
        """Without the run's own prefix, so that the report stays readable."""
        return ", ".join(name.removeprefix(prefix) for name in names) or "none"

    def collect(operation: str, **options: Any) -> tuple[dict[str, Any], str]:
        """Follow the pages to the end: a server may split any listing. Also returns a note if that never ends."""
        found: dict[str, Any] = {"keys": [], "prefixes": [], "largest": 0, "counts": True}
        version, position = 1 if operation == "ListObjects" else 2, None
        for _ in range(2 * len(short)):
            answer = run._call(operation, bucket, lambda: run.adapter.list_objects(
                bucket, version=version, position=position, **options))
            found["keys"] += answer["keys"]
            found["prefixes"] += answer["prefixes"]
            found["largest"] = max(found["largest"], len(answer["keys"]))
            found["counts"] = found["counts"] and answer["count"] == len(answer["keys"])
            position = answer["next"]
            if not answer["truncated"]:
                return found, ""
            if not position:
                break
        return found, " (did not finish)"

    run._create_bucket(bucket)
    for name in reversed(short):  # stored in another order than the expected one
        _put(run, bucket, prefix + name, name.encode(), _labels(run))

    everything = ", ".join(short)
    found, note = collect("ListObjectsV2")
    run._assert("list_v2_is_complete_and_ordered", bucket, everything, shown(found["keys"]) + note, stop=False)
    run._assert("list_v2_reports_the_count", bucket, True, found["counts"], stop=False)
    found, note = collect("ListObjectsV2", prefix=f"{prefix}b/")
    run._assert("list_v2_prefix_limits_result", bucket, "b/1.txt, b/2.txt", shown(found["keys"]) + note, stop=False)
    found, note = collect("ListObjectsV2", prefix=prefix, delimiter="/")
    observed = f"{shown(found['keys'])}; groups: {shown(found['prefixes'])}{note}"
    run._assert("list_v2_delimiter_groups_keys", bucket, "a.txt, c.txt, d.txt; groups: b/", observed, stop=False)
    found, note = collect("ListObjectsV2", start_after=f"{prefix}b/2.txt")
    run._assert("list_v2_start_after_skips", bucket, "c.txt, d.txt", shown(found["keys"]) + note, stop=False)
    for operation, label in (("ListObjectsV2", "v2"), ("ListObjects", "v1")):
        found, note = collect(operation, max_keys=2)
        run._assert(f"list_{label}_pages_are_complete", bucket, everything, shown(found["keys"]) + note, stop=False)
        run._assert(f"list_{label}_respects_page_size", bucket, True, found["largest"] <= 2, stop=False)


def _copy(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, source = f"{prefix}copy", f"{prefix}source.txt"
    kept, replaced = f"{prefix}kept.txt", f"{prefix}replaced.txt"

    def copy(key: str, metadata: dict[str, str] | None) -> None:
        run._create("object", f"{bucket}/{key}", "CopyObject",
                    lambda: run.adapter.copy_object(bucket, source, key, metadata))

    def look(key: str) -> tuple[str, str | None]:
        name = f"{bucket}/{key}"
        body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
        head = run._call("HeadObject", name, lambda: run.adapter.head_object(bucket, key))
        return _sha256(body), head["metadata"].get("color")

    run._create_bucket(bucket)
    _put(run, bucket, source, PAYLOAD, _labels(run, color="blue"))
    run._change("object", f"{bucket}/{source}", "PutObjectTagging",
                lambda: run.adapter.put_object_tags(bucket, source, {"team": "one"}))

    copy(kept, None)
    content, color = look(kept)
    run._assert("copy_keeps_content", f"{bucket}/{kept}", _sha256(PAYLOAD), content, stop=False)
    run._assert("copy_keeps_metadata", f"{bucket}/{kept}", "blue", color, stop=False)
    tags = run._call("GetObjectTagging", f"{bucket}/{kept}", lambda: run.adapter.get_object_tags(bucket, kept))
    run._assert("copy_keeps_tags", f"{bucket}/{kept}", "team=one", _text(tags), stop=False)

    copy(replaced, _labels(run, color="green"))
    content, color = look(replaced)
    run._assert("copy_with_new_metadata_keeps_content", f"{bucket}/{replaced}", _sha256(PAYLOAD), content, stop=False)
    run._assert("copy_with_new_metadata_replaces_it", f"{bucket}/{replaced}", "green", color, stop=False)
    content, color = look(source)
    run._assert("copy_leaves_source_content", f"{bucket}/{source}", _sha256(PAYLOAD), content, stop=False)
    run._assert("copy_leaves_source_metadata", f"{bucket}/{source}", "blue", color, stop=False)


def _partial_reads(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}read", f"{prefix}file.txt"
    name = f"{bucket}/{key}"
    content, whole = _sha256(PAYLOAD), []

    run._create_bucket(bucket)
    _put(run, bucket, key, PAYLOAD, _labels(run))

    with _content_check(run, "partial_reads_return_the_content", name, content) as wrong:
        def read(**conditions: str) -> dict[str, Any]:
            answer = _get(run, name, lambda: run.adapter.read_object(bucket, key, **conditions))
            if answer["status"] == 200:  # then the answer is the whole file
                whole.append(name)
                if answer["body"] != PAYLOAD:
                    wrong.append(_sha256(answer["body"]))
            return answer

        part = read(byte_range="bytes=5-14")
        run._assert("range_returns_only_those_bytes", name, PAYLOAD[5:15].decode(), part["body"].decode("latin-1"), stop=False)
        ignored = part["status"] == 200 and part["body"] == PAYLOAD  # a difference, but not wrong data
        run._assert("range_returns_no_wrong_bytes", name, True, ignored or part["body"] == PAYLOAD[5:15], stop=False)
        observed = f"{part['status']}, {part['content_range']}"
        run._assert("range_is_reported", name, f"206, bytes 5-14/{len(PAYLOAD)}", observed, stop=False)
        etag, other = read()["etag"], '"00000000000000000000000000000000"'
        for check, conditions, expected in (
            ("if_match_same_returns_object", {"if_match": etag}, "200"),
            ("if_match_other_is_refused", {"if_match": other}, "412"),
            ("if_none_match_same_is_not_modified", {"if_none_match": etag}, "304"),
            ("if_none_match_other_returns_object", {"if_none_match": other}, "200"),
        ):
            run._assert(check, name, expected, str(read(**conditions)["status"]), stop=False)
        if not whole:
            wrong.append("the whole file was never returned")


def _object_tags(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}tags", f"{prefix}file.txt"
    name = f"{bucket}/{key}"

    def tags() -> str:
        return _text(run._call("GetObjectTagging", name, lambda: run.adapter.get_object_tags(bucket, key)))

    run._create_bucket(bucket)
    _put(run, bucket, key, PAYLOAD, _labels(run))
    run._change("object", name, "PutObjectTagging",
                lambda: run.adapter.put_object_tags(bucket, key, {"team": "one", "stage": "test"}))
    run._assert("object_tags_are_stored", name, "stage=test, team=one", tags(), stop=False)
    run._change("object", name, "PutObjectTagging", lambda: run.adapter.put_object_tags(bucket, key, {"team": "two"}))
    run._assert("object_tags_are_replaced_as_a_set", name, "team=two", tags(), stop=False)
    run._change("object", name, "DeleteObjectTagging", lambda: run.adapter.delete_object_tags(bucket, key))
    run._assert("object_tags_are_removed", name, "none", tags(), stop=False)


# -- large uploads in parts ------------------------------------------------------


def _block(label: str) -> bytes:
    """A full-size part whose content shows which part it is."""
    line = f"part {label}\n".encode()
    return (line * (PART_SIZE // len(line) + 1))[:PART_SIZE]


def _listed(run: RunEngine, bucket: str, key: str, upload_id: str) -> str:
    uploads = run._call("ListMultipartUploads", f"{bucket}/{key}", lambda: run.adapter.list_uploads(bucket, key))
    return "listed" if upload_id in uploads else "not listed"


def _start_upload(run: RunEngine, bucket: str, key: str, **labels: str) -> str:
    # Cleanup finds uploads by listing them. If that is not allowed, stop before there is anything to find.
    _listed(run, bucket, key, "")
    answer: list[str] = []
    run._create("upload", f"{bucket}/{key}", "CreateMultipartUpload",
                lambda: answer.append(run.adapter.create_upload(bucket, key, _labels(run, **labels))))
    return answer[0]


def _part(run: RunEngine, bucket: str, key: str, upload_id: str, number: int, body: bytes) -> dict[str, Any]:
    return run._change("upload", f"{bucket}/{key}", "UploadPart",
                       lambda: run.adapter.upload_part(bucket, key, upload_id, number, body), content_length=len(body))


def _complete(run: RunEngine, bucket: str, key: str, upload_id: str, parts: list[dict[str, Any]]) -> None:
    run._complete_upload(f"{bucket}/{key}", lambda: run.adapter.complete_upload(bucket, key, upload_id, parts))


def _refusal(action: Callable[[], Any]) -> str:
    """The error code of a request that must be refused. A server fault is not a refusal."""
    try:
        action()
    except ProductError as exc:
        if not exc.refused:
            raise
        return exc.code
    return "accepted"


def _multipart(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}parts", f"{prefix}large.bin"
    name, first = f"{bucket}/{key}", _block("one")

    run._create_bucket(bucket)
    upload = _start_upload(run, bucket, key, color="blue")
    parts = [_part(run, bucket, key, upload, 1, first), _part(run, bucket, key, upload, 2, SMALL_PART)]
    _complete(run, bucket, key, upload, parts)

    body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("multipart_content_matches", name, _sha256(first + SMALL_PART), _sha256(body), stop=False)
    head = run._call("HeadObject", name, lambda: run.adapter.head_object(bucket, key))
    run._assert("multipart_size_matches", name, len(first + SMALL_PART), head["content_length"], stop=False)
    run._assert("multipart_metadata_is_kept", name, "blue", head["metadata"].get("color"), stop=False)
    run._assert("multipart_upload_is_finished", name, "not listed", _listed(run, bucket, key, upload), stop=False)


def _multipart_abort(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}abort", f"{prefix}cancelled.bin"
    name = f"{bucket}/{key}"

    run._create_bucket(bucket)
    upload = _start_upload(run, bucket, key)
    _part(run, bucket, key, upload, 1, SMALL_PART)
    run._assert("unfinished_upload_is_listed", name, "listed", _listed(run, bucket, key, upload), stop=False)

    run._delete_owned("upload", name, run._inspect("upload", name), lambda: run.adapter.abort_upload(bucket, key, upload))
    run._assert("aborted_upload_is_not_listed", name, "not listed", _listed(run, bucket, key, upload), stop=False)
    # The record stays open, so cleanup looks again in case this part is accepted after all.
    observed = _refusal(lambda: run._change(
        "upload", name, "UploadPart", lambda: run.adapter.upload_part(bucket, key, upload, 2, SMALL_PART),
        state="DELETE_INTENT"))
    run._assert("aborted_upload_accepts_no_part", name, "NoSuchUpload", observed, stop=False)
    page = run._call("ListObjectsV2", bucket, lambda: run.adapter.list_objects(bucket))
    run._assert("aborted_upload_leaves_no_object", bucket, 0, len(page["keys"]), stop=False)


def _multipart_replace(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}replace", f"{prefix}large.bin"
    name, new = f"{bucket}/{key}", _block("new")

    run._create_bucket(bucket)
    upload = _start_upload(run, bucket, key)
    last = _part(run, bucket, key, upload, 3, SMALL_PART)  # not in order, and there is no part 2
    _part(run, bucket, key, upload, 1, b"old " + SMALL_PART)
    first = _part(run, bucket, key, upload, 1, new)
    parts = run._call("ListParts", name, lambda: run.adapter.list_parts(bucket, key, upload))
    observed = ", ".join(f"{number}: {size} bytes" for number, size in sorted(parts))
    run._assert("parts_are_listed", name, f"1: {len(new)} bytes, 3: {len(SMALL_PART)} bytes", observed, stop=False)

    _complete(run, bucket, key, upload, [first, last])
    body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("replaced_part_is_used", name, _sha256(new + SMALL_PART), _sha256(body), stop=False)


def _multipart_refused(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket = f"{prefix}refused"
    run._create_bucket(bucket)
    for check, bodies, change, expected in (
        ("wrong_etag_is_refused", [SMALL_PART], lambda parts: [{**parts[0], "ETag": f'"{"0" * 32}"'}], "InvalidPart"),
        # Both have full size, so that only the order is wrong.
        ("wrong_order_is_refused", [_block("one"), _block("two")], lambda parts: parts[::-1], "InvalidPartOrder"),
        ("too_small_part_is_refused", [SMALL_PART, SMALL_PART], lambda parts: parts, "EntityTooSmall"),
    ):
        key = f"{prefix}{check.replace('_', '-')}.bin"
        upload = _start_upload(run, bucket, key)
        parts = [_part(run, bucket, key, upload, number, body) for number, body in enumerate(bodies, start=1)]
        observed = _refusal(lambda: _complete(run, bucket, key, upload, change(parts)))
        run._assert(check, f"{bucket}/{key}", expected, observed, stop=False)
    page = run._call("ListObjectsV2", bucket, lambda: run.adapter.list_objects(bucket))
    run._assert("refused_uploads_leave_no_object", bucket, 0, len(page["keys"]), stop=False)


# -- edge cases ------------------------------------------------------------------


def _all_keys(run: RunEngine, bucket: str) -> list[str]:
    """The whole listing, following the pages."""
    keys, position = [], None
    for _ in range(100):
        page = run._call("ListObjectsV2", bucket, lambda: run.adapter.list_objects(bucket, position=position))
        keys += page["keys"]
        position = page["next"]
        if not page["truncated"]:
            return keys
        if not position:
            break
    return [*keys, "(did not finish)"]


def _delete_many(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket = f"{prefix}delete"
    first, second, kept, missing = (f"{prefix}{name}.txt" for name in ("first", "second", "kept", "never-stored"))

    run._create_bucket(bucket)
    for key in (first, second, kept):
        _put(run, bucket, key, key.encode(), _labels(run))
    answer = run._delete_objects(bucket, [first, second], missing)
    observed = ", ".join(sorted(answer["deleted"])) + "".join(f"; {key}: {code}" for key, code in sorted(answer["errors"].items()))
    run._assert("multi_delete_reports_each_file", bucket, ", ".join(sorted((first, second, missing))), observed, stop=False)
    observed = ", ".join(run._presence("object", f"{bucket}/{key}") for key in (first, second))
    run._assert("multi_delete_removes_the_files", bucket, "absent, absent", observed, stop=False)
    name = f"{bucket}/{kept}"
    body = _get(run, name, lambda: run.adapter.get_object(bucket, kept))
    run._assert("multi_delete_keeps_other_files", name, _sha256(kept.encode()), _sha256(body), stop=False)


def _names(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket = f"{prefix}names"
    keys = [f"{prefix}{name}" for name in NAMES]
    keys = [key.ljust(1024, "z") if key.endswith("/") else key for key in keys]
    stored, refused = [], []

    run._create_bucket(bucket)
    for key in keys:
        name = key.removeprefix(prefix)[:40]
        observed = _refusal(lambda: _put(run, bucket, key, key.encode(), _labels(run)))
        if observed == "accepted":
            stored.append(key)
        else:
            refused.append(f"{name}: {observed}")
    run._assert("unusual_names_are_accepted", bucket, "none refused", " | ".join(refused) or "none refused", stop=False)
    with _content_check(run, "unusual_names_keep_their_content", bucket, "none wrong") as wrong:
        for key in stored:  # only now, so that two names that are mixed up show the wrong content
            if _get(run, f"{bucket}/{key}", lambda: run.adapter.get_object(bucket, key)) != key.encode():
                wrong.append(key.removeprefix(prefix)[:40])

    listed, expected = _all_keys(run, bucket), sorted(stored, key=str.encode)
    observed = "as stored" if listed == expected else "different: " + " | ".join(key.removeprefix(prefix)[:40] for key in listed)
    run._assert("unusual_names_are_listed_unchanged", bucket, "as stored", observed, stop=False)

    empty = f"{prefix}empty-file"
    _put(run, bucket, empty, b"", _labels(run))
    head = run._call("HeadObject", f"{bucket}/{empty}", lambda: run.adapter.head_object(bucket, empty))
    run._assert("empty_file_is_kept", f"{bucket}/{empty}", 0, head["content_length"], stop=False)


def _conditional_writes(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}condition", f"{prefix}file.txt"
    name, current = f"{bucket}/{key}", b"first\n"

    def read(after: str) -> str:
        answer = _get(run, name, lambda: run.adapter.read_object(bucket, key))
        if answer["body"] != current:
            wrong.append(f"after {after}")
        return answer["etag"]

    def replace(body: bytes, **condition: str) -> str:
        """An accepted write must show in the next read, and a refused one must not."""
        nonlocal current
        observed = _refusal(lambda: run._change(
            "object", name, "PutObject", lambda: run.adapter.put_object(bucket, key, body, _labels(run), **condition)))
        if observed == "accepted":
            current = body
        return observed

    run._create_bucket(bucket)
    observed = _refusal(lambda: run._create("object", name, "PutObject", lambda: run.adapter.put_object(
        bucket, key, current, _labels(run), IfNoneMatch="*")))
    run._assert("write_if_absent_works", name, "accepted", observed)
    with _content_check(run, "conditional_writes_keep_the_right_content", name, "always right") as wrong:
        read("first write")
        observed = replace(b"second\n", IfNoneMatch="*")
        run._assert("write_if_absent_is_refused_if_present", name, "PreconditionFailed", observed, stop=False)
        read("write if absent")
        observed = replace(b"third\n", IfMatch='"00000000000000000000000000000000"')
        run._assert("write_with_old_etag_is_refused", name, "PreconditionFailed", observed, stop=False)
        etag = read("write with an old ETag")
        observed = replace(b"fourth\n", IfMatch=etag)
        run._assert("write_with_current_etag_works", name, "accepted", observed, stop=False)
        read("write with the current ETag")


def _checksums(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}checksum", f"{prefix}file.txt"
    name, good = f"{bucket}/{key}", base64.b64encode(hashlib.sha256(PAYLOAD).digest()).decode()

    def damaged(**checksum: str) -> str:
        """As if the content had changed on its way."""
        return _refusal(lambda: run._change("object", name, "PutObject", lambda: run.adapter.put_object(
            bucket, key, b"damaged on the way\n", _labels(run), **checksum)))

    run._create_bucket(bucket)
    run._create("object", name, "PutObject",
                lambda: run.adapter.put_object(bucket, key, PAYLOAD, _labels(run), ChecksumSHA256=good))
    stored = run._call("HeadObject", name, lambda: run.adapter.stored_checksum(bucket, key))
    run._assert("checksum_is_kept", name, good, stored, stop=False)
    observed = damaged(ChecksumSHA256=good)
    run._assert("damaged_upload_is_refused", name, "refused", observed if observed == "accepted" else "refused", stop=False)
    observed = damaged(ContentMD5=base64.b64encode(hashlib.md5(PAYLOAD, usedforsecurity=False).digest()).decode())
    run._assert("damaged_upload_with_md5_is_refused", name, "refused", observed if observed == "accepted" else "refused", stop=False)
    body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("damaged_uploads_change_nothing", name, _sha256(PAYLOAD), _sha256(body), stop=False)


def _links(run: RunEngine) -> None:
    prefix, link = run.registry.prefix, run.adapter.presign
    bucket, key, other, uploaded = f"{prefix}links", f"{prefix}file.txt", f"{prefix}other.txt", f"{prefix}uploaded.txt"
    name = f"{bucket}/{key}"

    def read(target: str, signature: str, labels: dict[str, str] | None = None) -> dict[str, Any]:
        return run._call("PresignedGetObject", f"{bucket}/{target}",
                         lambda: run.adapter.use_link("GET", bucket, target, signature, metadata=labels))

    run._create_bucket(bucket)
    _put(run, bucket, key, PAYLOAD, _labels(run))
    _put(run, bucket, other, b"another file\n", _labels(run))
    run._assert("read_without_a_link_is_refused", name, 403, read(key, "")["status"], stop=False)

    reading = link("GET", bucket, key, LINK_SECONDS)
    answer = read(key, reading)
    run._assert("link_opens_the_file", name, 200, answer["status"], stop=False)
    # If the link does not open, look at the file itself: is it intact, or is that why?
    body = answer["body"] if answer["status"] == 200 else _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("linked_file_is_intact", name, _sha256(PAYLOAD), _sha256(body), stop=False)
    run._assert("link_does_not_open_another_file", f"{bucket}/{other}", 403, read(other, reading)["status"], stop=False)
    # With this run's marker, so that cleanup still works if the write is accepted. The marker's headers are part of
    # this link, and it opens the file with them, so a refusal can only be about writing.
    labels = _labels(run)
    reading = link("GET", bucket, key, LINK_SECONDS, labels)
    opened = read(key, reading, labels)["status"]
    answer = run._change("object", name, "PresignedPutObject", lambda: run.adapter.use_link(
        "PUT", bucket, key, reading, b"written with a link for reading\n", labels))
    observed = answer["status"] if opened == 200 else f"proves nothing: the link does not open the file ({opened})"
    run._assert("link_for_reading_cannot_write", name, 403, observed, stop=False)

    name = f"{bucket}/{uploaded}"
    writing = link("PUT", bucket, uploaded, LINK_SECONDS, labels)
    run._create("object", name, "PresignedPutObject",
                lambda: run.adapter.put_with_link(bucket, uploaded, writing, b"uploaded with a link\n", labels))
    body = _get(run, name, lambda: run.adapter.get_object(bucket, uploaded))
    run._assert("link_upload_stores_the_content", name, _sha256(b"uploaded with a link\n"), _sha256(body), stop=False)

    short = link("GET", bucket, key, 1)
    run._checkpoint()
    time.sleep(LINK_WAIT)
    run._assert("expired_link_is_refused", f"{bucket}/{key}", 403, read(key, short)["status"], stop=False)


def _multipart_copy(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, source, key = f"{prefix}part-copy", f"{prefix}source.bin", f"{prefix}copy.bin"
    name, content = f"{bucket}/{key}", _block("one") + SMALL_PART

    run._create_bucket(bucket)
    _put(run, bucket, source, content, _labels(run))
    upload = _start_upload(run, bucket, key)
    parts = [
        run._change("upload", name, "UploadPartCopy", lambda: run.adapter.copy_part(bucket, source, key, upload, number, first, last))
        for number, first, last in ((1, 0, PART_SIZE - 1), (2, PART_SIZE, len(content) - 1))
    ]
    _complete(run, bucket, key, upload, parts)
    body = _get(run, name, lambda: run.adapter.get_object(bucket, key))
    run._assert("copied_parts_make_the_same_file", name, _sha256(content), _sha256(body), stop=False)
    body = _get(run, f"{bucket}/{source}", lambda: run.adapter.get_object(bucket, source))
    run._assert("part_copy_leaves_the_source", f"{bucket}/{source}", _sha256(content), _sha256(body), stop=False)
    run._assert("part_copy_upload_is_finished", name, "not listed", _listed(run, bucket, key, upload), stop=False)


def _upload_listing(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket = f"{prefix}uploads"
    one, two = (f"{prefix}folder/{name}.bin" for name in ("one", "two"))

    def shown(**options: Any) -> str:
        keys, position, longest = [], None, 0
        for _ in range(10):
            page = run._call("ListMultipartUploads", bucket, lambda: run.adapter.uploads_page(bucket, position=position, **options))
            keys += page["keys"]
            longest = max(longest, len(page["keys"]))
            position = page["next"]
            if not page["truncated"] or not position:
                break
        note = "" if longest <= options.get("page_size", 1000) else " (a page is too long)"
        note += " (did not finish)" if page["truncated"] else ""
        return (", ".join(key.removeprefix(prefix) for key in keys) or "none") + note

    run._create_bucket(bucket)
    for key in (two, one):  # not in the order in which they must be listed
        _start_upload(run, bucket, key)
    both = "folder/one.bin, folder/two.bin"
    run._assert("uploads_are_found_by_full_name", bucket, "folder/one.bin", shown(prefix=one), stop=False)
    run._assert("uploads_are_found_by_start_of_name", bucket, both, shown(prefix=f"{prefix}folder/"), stop=False)
    run._assert("uploads_of_a_bucket_are_listed", bucket, both, shown(), stop=False)
    run._assert("uploads_are_listed_in_pages", bucket, both, shown(page_size=1), stop=False)


# -- versions --------------------------------------------------------------------


class _Versions:
    """One file in a bucket that keeps versions. Each version has a label, so that no version ID gets into the report."""

    def __init__(self, run: RunEngine, purpose: str):
        self.run = run
        self.bucket, self.key = f"{run.registry.prefix}{purpose}", f"{run.registry.prefix}file.txt"
        self.name = f"{self.bucket}/{self.key}"
        self.ids: dict[str, str | None] = {}

    @staticmethod
    def content(label: str) -> bytes:
        return f"content of version {label}\n".encode()

    def status(self) -> str:
        return self.run._call("GetBucketVersioning", self.bucket, lambda: self.run.adapter.versioning(self.bucket))

    def enable(self) -> str:
        self.run._enable_versioning(self.bucket)
        return self.status()

    def start(self, *labels: str) -> None:
        """For tests that need versions but do not test how they come about."""
        self.run._create_bucket(self.bucket)
        if self.enable() != "Enabled":
            raise ProductError("versioning could not be enabled")
        for label in labels:
            self.put(label)
        if None in self.ids.values() or len(set(self.ids.values())) != len(labels):
            raise ProductError("the writes did not get an ID each")

    def put(self, label: str) -> None:
        body = self.content(label)
        act = self.run._change if self.ids else self.run._create
        def send() -> None:
            self.ids[label] = self.run.adapter.put_version(self.bucket, self.key, body, _labels(self.run, stage=label))
        act("versions", self.name, "PutObject", send, content_length=len(body))

    def read(self, label: str | None = None) -> dict[str, Any]:
        """The named version, or the current one."""
        version = self.ids[label] if label else None
        return self.run._call("GetObjectVersion" if label else "GetObject", self.name,
                              lambda: self.run.adapter.read_version(self.bucket, self.key, version))

    def found(self, label: str | None = None) -> str:
        """Which content came back."""
        if label and not self.ids[label]:
            return "nothing (the write named no version)"
        answer = self.read(label)
        if answer["body"] is None:
            return f"nothing (HTTP {answer['status']})"
        return next((known for known in self.ids if answer["body"] == self.content(known)), "other content")

    def check_contents(self, check: str, *labels: str) -> None:
        with _content_check(self.run, check, self.name, ", ".join(labels)) as wrong:
            for label in labels:
                if (content := self.found(label)) != label:
                    wrong.append(f"{label}: {content}")

    def check_complete(self) -> None:
        """Before a delete. Stops the test, because the framework deletes nothing that does not carry its marker."""
        listed, wrong = self.listed()["files"], []
        for label in self.ids:
            if label not in listed:
                wrong.append(f"{label}: not listed")
                continue
            metadata = self.run._call("HeadObjectVersion", self.name, lambda: self.run.adapter.version_metadata(
                self.bucket, self.key, self.ids[label]))
            if not _labels(self.run, stage=label).items() <= metadata.items():
                wrong.append(f"{label}: other metadata")
        self.run._assert("versions_are_complete_before_the_delete", self.name, "all", " | ".join(wrong) or "all")

    def listed(self) -> dict[str, list[str]]:
        """Labels as the service lists them. A delete marker, or anything else that has no label, is counted by its kind."""
        found = self.run._call("ListObjectVersions", self.name, lambda: self.run.adapter.list_versions(self.bucket, self.key))
        names = {version: label for label, version in self.ids.items()}
        markers = {version: "delete marker" for version in found["markers"]}
        return {kind: [markers.get(v) or names.get(v, "unknown version") for v in found[kind]] for kind in found}

    def shown(self) -> str:
        """The names in a normal listing, without the run's own prefix."""
        page = self.run._call("ListObjectsV2", self.bucket, lambda: self.run.adapter.list_objects(self.bucket))
        return ", ".join(key.removeprefix(self.run.registry.prefix) for key in page["keys"]) or "none"


def _keep_versions(run: RunEngine) -> None:
    file, labels = _Versions(run, "versions"), ("one", "two", "three")
    run._create_bucket(file.bucket)
    run._assert("new_bucket_keeps_no_versions", file.bucket, "never enabled", file.status(), stop=False)
    run._assert("versioning_can_be_enabled", file.bucket, "Enabled", file.enable())
    for label in labels:
        file.put(label)

    ids = {version for version in file.ids.values() if version not in (None, "null")}
    run._assert("each_write_gets_its_own_version", file.name, 3, len(ids), stop=False)
    run._assert("current_version_is_the_newest", file.name, "three", file.found(), stop=False)
    file.check_contents("overwritten_content_is_kept", *labels)
    listed = file.listed()
    run._assert("every_version_is_listed", file.name, "one, three, two", ", ".join(sorted(listed["files"] + listed["markers"])), stop=False)
    run._assert("versions_are_listed_newest_first", file.name, "three, two, one", ", ".join(listed["files"]), stop=False)
    run._assert("newest_version_is_marked", file.name, "three", ", ".join(listed["newest"]) or "none", stop=False)
    run._assert("normal_listing_shows_the_file_once", file.bucket, "file.txt", file.shown(), stop=False)


def _delete_marker(run: RunEngine) -> None:
    file = _Versions(run, "marker")
    file.start("one", "two")
    file.check_complete()

    deleted = run._delete_version(file.name)
    run._assert("delete_answers_with_a_marker", file.name, "delete marker with an ID",
                "delete marker with an ID" if deleted["marker"] and deleted["version"] else "no delete marker", stop=False)
    answer = file.read()
    run._assert("hidden_file_is_not_found", file.name, 404, answer["status"], stop=False)
    run._assert("answer_mentions_the_marker", file.name, True, answer["hidden"], stop=False)
    run._assert("normal_listing_hides_the_file", file.bucket, "none", file.shown(), stop=False)
    listed = file.listed()
    run._assert("marker_is_listed_as_the_newest", file.name, "one, two; delete marker; newest: delete marker",
                "; ".join((", ".join(sorted(listed["files"])), ", ".join(listed["markers"]) or "no delete marker",
                           f"newest: {', '.join(listed['newest']) or 'none'}")), stop=False)
    file.check_contents("hidden_versions_keep_their_content", "one", "two")

    seen = run._call("ListObjectVersions", file.name, lambda: run.adapter.list_versions(file.bucket, file.key))["markers"]
    run._assert("listed_marker_is_the_reported_one", file.name, True, seen == [deleted["version"]])  # or it may be someone else's
    answer = run._call("GetObjectVersion", file.name, lambda: run.adapter.read_version(file.bucket, file.key, seen[0]))
    run._assert("marker_cannot_be_read", file.name, 405, answer["status"], stop=False)
    run._delete_version(file.name, seen[0])
    run._assert("removing_the_marker_brings_the_file_back", file.name, "two", file.found(), stop=False)


def _single_versions(run: RunEngine) -> None:
    file, labels = _Versions(run, "single"), ("one", "two", "three")
    file.start(*labels)

    file.check_contents("each_version_keeps_its_content", *labels)
    file.check_complete()

    run._delete_version(file.name, file.ids["two"])
    run._assert("deleted_version_is_gone", file.name, "nothing", file.found("two").partition(" (")[0], stop=False)
    listed = file.listed()
    run._assert("permanent_delete_leaves_no_marker", file.name, "one, three", ", ".join(sorted(listed["files"] + listed["markers"])), stop=False)
    file.check_contents("permanent_delete_keeps_the_others", "one", "three")

    run._delete_version(file.name, file.ids["three"])
    run._assert("previous_version_becomes_current", file.name, "one", file.found(), stop=False)


_BUCKET = ("CreateBucket", "PutBucketTagging")
_UPLOAD = (*_BUCKET, "ListMultipartUploads", "CreateMultipartUpload", "UploadPart")
_UPLOAD_PERMISSIONS = frozenset({"s3:AbortMultipartUpload", "s3:ListBucketMultipartUploads"})
_MULTIPART, _COMPLETE = f"{_GUIDE}mpuoverview.html", f"{_API}CompleteMultipartUpload.html"
_CLEANUP = ("DeleteObject", "DeleteBucket")
_CONDITIONS, _INTEGRITY = f"{_GUIDE}conditional-writes.html", f"{_GUIDE}checking-object-integrity-upload.html"
_CONSISTENCY, _TAGGING = f"{_GUIDE}Welcome.html", f"{_GUIDE}object-tagging.html"
_VERSIONED = (*_BUCKET, "PutBucketVersioning", "GetBucketVersioning", "PutObject", "GetObject", "ListObjectVersions")
_VERSION_CLEANUP = ("DeleteObjectVersion", "DeleteBucket")
_VERSION_PERMISSIONS = frozenset({
    "s3:DeleteObjectVersion", "s3:GetBucketVersioning", "s3:GetObjectVersion", "s3:ListBucketVersions", "s3:PutBucketVersioning",
})
_VERSION_WORKFLOWS, _VERSION_READS = f"{_GUIDE}versioning-workflows.html", f"{_GUIDE}RetrievingObjectVersions.html"
_VERSION_LIST, _MARKERS = f"{_API}ListObjectVersions.html", f"{_GUIDE}DeleteMarker.html"
_COMPLETE_VERSIONS = Check(
    "versions_are_complete_before_the_delete", "Before the delete, every version is listed and has its own metadata", _VERSION_LIST)
_VERSION_LIMITS = (
    "It uses one small file in one bucket. It does not cover paused versioning, versions of tags, copies, uploads in parts, "
    "deleting several files at once, long lists, Object Lock, lifecycle rules or replication. AWS advises to wait 15 minutes "
    "after versioning is first enabled; this test writes at once."
)
_REPLICATION, _REPLICATED = f"{_GUIDE}replication.html", f"{_GUIDE}replication-what-is-isnot-replicated.html"
_COPY_STATUS = f"{_GUIDE}replication-status.html"
_ARRIVED = Check("completed_copies_are_there", "Every copy that the first cluster calls complete is on the second one", _COPY_STATUS)
_IN_TIME = Check("copies_arrive_in_time", "Every copy arrives within five minutes")
_MARKED = Check("copies_are_marked_as_replicas", "The second cluster marks every copy as REPLICA", _COPY_STATUS)
_COMPLETED = Check("source_reports_the_copies_as_completed", "The first cluster reports every copy as COMPLETED", _COPY_STATUS)
_SAME = (
    Check("copies_have_the_same_content", "Every copy has the content of the original", _REPLICATION),
    Check("copies_have_the_same_metadata", "Every copy has the metadata of the original", _REPLICATED),
    Check("copies_have_the_same_tags", "Every copy has the tags of the original", _REPLICATED),
)
_COPY_SETUP = ("GetBucketTagging", "GetBucketVersioning", "GetBucketReplication", "ListObjectVersions")
_COPY_PERMISSIONS = frozenset({
    "s3:DeleteObjectVersion", "s3:GetBucketVersioning", "s3:GetObjectVersion", "s3:GetObjectVersionTagging",
    "s3:GetReplicationConfiguration", "s3:ListBucketVersions", "s3:PutObjectTagging", "s3:PutObjectVersionTagging",
})
_COPY_LIMITS = (
    "It uses few files, one at a time, in one bucket with one rule that was set up by hand. It does not cover files that existed before "
    "the rule, filters, encryption, Object Lock, a broken connection, load, or copies in both directions."
)
_BEFORE = Check("replication_works_before_the_outage", "A copy made before the outage arrives, so the outage is the only difference")
_OUTAGE = (
    "The login that delivers the copies is disabled for less than a minute, so the first cluster is refused, but can still "
    "reach the second one. A broken network, a stopped cluster and a long outage may behave differently. For five minutes after the "
    "outage the test does not ask the first cluster anything about the files. AIStor documents no time, but says that reading or listing "
    "a file makes it try again, so the test then does that for five more minutes. The top of the report says which of the two it was. "
    "What the first cluster says about the copies during the outage is not looked at. It uses few small files in one bucket."
)
_OUTAGE_STEPS = ("OutageStarted", "OutageEnded", "RecoveredByItself")
_NO_VERSIONS = "It uses one small file in a bucket without versioning, one request at a time."

_DENY = "https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_evaluation-logic_policy-eval-denyallow.html"
_TENANT_ALL = (
    *_UPLOAD, "ListParts", "UploadPartCopy", "CompleteMultipartUpload", "AbortMultipartUpload", "PutObject", "GetObject",
    "HeadObject", "PresignedGetObject", "ListObjectsV2", "PutObjectTagging", "GetObjectTagging", "DeleteObjectTagging",
    "CopyObject", "DeleteObjects", *_CLEANUP,
)
_TENANT_PERMISSIONS = _UPLOAD_PERMISSIONS | {"s3:GetObjectTagging", "s3:ListMultipartUploadParts"}
_ONE_POLICY = (
    "The result holds for the policies shown below, not for others. Groups, access keys, temporary credentials, bucket "
    "policies, versions and withdrawn permissions are not covered."
)

_STS = "https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRole.html"
_TEMPORARY = "https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp_use-resources.html"
_LOGIN_LIMITS = (
    "The result holds for the policies shown below, not for others. The keys belong to one built-in user. What happens when an "
    "administrator changes or withdraws something is not covered. AWS has no direct counterpart, so the test as a whole is not "
    "compared with it."
)
_LOGIN_ALL = (*_BUCKET, "PutObject", "GetObject", "ListObjectsV2", *_CLEANUP)
_OWN_LAST = (
    Check("nothing_else_was_changed", "The other tenant's bucket and the tenant's own file are as before"),
    Check("tenant_can_still_use_its_own_bucket", "The tenant's credential works in its own bucket, before and after"),
)

_CHANGE_LIMITS = (
    "tools/identity_changes.py makes a user, a group and two policies for this run only, changes them on request and removes them "
    "again. The result holds for one built-in user, for these policies and for one run. A change counts from the moment the "
    "administrator's command reports success, and access counts as stopped after a minute in which every request was refused. "
    "The times are exact to about a second. The cluster has several servers behind one address: each request uses a new "
    "connection, but it is not certain that each server was asked. Access that ends within five minutes passes, until the owner sets "
    "a shorter limit. AWS has no direct counterpart, so the test as a whole is not compared with it."
)
_CHANGE_ALL = (*_BUCKET, "AskForChange", "WatchAccess", "PutObject", "GetObject", "HeadObject", "CreateMultipartUpload", "UploadPart",
               "DeleteObject", "AssumeRole", "AbortMultipartUpload", "DeleteBucket")
_CHANGE_LAST = (
    Check("access_works_before_each_change", "Every credential works several times in a row before it is taken away"),
    Check("refused_credentials_changed_nothing", "After each change, writing, deleting and continuing an upload are refused too, and nothing changed"),
    Check("other_users_are_as_before", "The lists of users, groups and policies are the same before and after"),
)

SCENARIOS = {
    SCENARIO_ID: Scenario(
        "Framework object CRUD vertical slice", _CRUD_ABOUT, _CRUD_LIMITS, ("S3-OBJECT-CRUD",), _CRUD_OPERATIONS,
        _CRUD_CHECKS, _crud, in_fake=True,
    ),
    OBJECT_ID: Scenario(
        "Small object put, get, head and delete", _CRUD_ABOUT, _CRUD_LIMITS, ("S3-OBJECT-CRUD",), _CRUD_OPERATIONS,
        _CRUD_CHECKS, _crud, in_fake=True, on_real_cluster=True,
    ),
    PROBE_ID: Scenario(
        "Bucket ownership probe, tag after create",
        "Can the framework prove which buckets it created, so that it never deletes someone else's? The test creates one "
        "empty bucket, tags it, reads the tag back, tries to create the same bucket again, which must be refused, and "
        "then deletes it.",
        _PROBE_LIMITS, ("S3-BUCKET-LIFECYCLE",),
        ("CreateBucket", "PutBucketTagging", "HeadBucket", "GetBucketTagging", "DeleteBucket"),
        (
            Check("tag_set_after_create_is_stored", "The bucket tag was stored"),
            Check("repeated_create_conflicts", "Creating the same bucket again is refused"),
            Check("delete_bucket_removed_it", "The bucket is gone after the delete"),
        ),
        _probe, in_fake=True, on_real_cluster=True,
    ),
    "S3-BKT-PROBE-001": Scenario(
        "Bucket ownership probe",
        "Does the cluster store a tag that is sent together with the request to create a bucket? This test was replaced "
        "by S3-BKT-PROBE-002.",
        _PROBE_LIMITS, ("S3-BUCKET-LIFECYCLE",), ("CreateBucket", "HeadBucket", "GetBucketTagging", "DeleteBucket"),
        (), None,
    ),
    "S3-OBJ-002": Scenario(
        "Overwrite an object",
        "If an application stores a file under a name that already exists, does it get the new file from then on? The "
        "test stores a file twice under the same name, with different content and metadata, and checks that only the "
        "second version is seen.",
        _NO_VERSIONS, ("S3-OBJECT-CRUD",), (*_BUCKET, "PutObject", "GetObject", "HeadObject", "ListObjectsV2", *_CLEANUP),
        (
            Check("overwrite_returns_new_content", "Reading returns the second version (SHA-256)", _CONSISTENCY),
            Check("overwrite_reports_new_size", "The reported size is that of the second version", _CONSISTENCY),
            Check("overwrite_replaces_metadata", "The metadata is that of the second version", _CONSISTENCY),
            Check("overwrite_lists_object_once", "The listing shows the file exactly once", _CONSISTENCY),
        ),
        _overwrite, largest_object=64, on_real_cluster=True,
    ),
    "S3-OBJ-006": Scenario(
        "List objects",
        "Can an application find its files? The test stores five small files, two of them in a \"folder\", and lists them "
        "in every common way: all, by prefix, grouped by folder, after a given name, and page by page. It uses the "
        "current listing request (V2) and the old one (V1).",
        "It does not cover large buckets, unusual names, folder groups across several pages, versions or listing during changes.",
        ("S3-OBJECT-LIST",), (*_BUCKET, "PutObject", "ListObjectsV2", "ListObjects", *_CLEANUP),
        (
            Check("list_v2_is_complete_and_ordered", "V2 lists every file, in alphabetical order", f"{_API}ListObjectsV2.html"),
            Check("list_v2_reports_the_count", "V2 says how many files each page holds", f"{_API}ListObjectsV2.html"),
            Check("list_v2_prefix_limits_result", "V2 lists only names with the given prefix", f"{_API}ListObjectsV2.html"),
            Check("list_v2_delimiter_groups_keys", "V2 shows the folder as one group", f"{_API}ListObjectsV2.html"),
            Check("list_v2_start_after_skips", "V2 starts after the given name", f"{_API}ListObjectsV2.html"),
            Check("list_v2_pages_are_complete", "V2 pages together hold every file once", f"{_API}ListObjectsV2.html"),
            Check("list_v2_respects_page_size", "No V2 page is larger than asked", f"{_API}ListObjectsV2.html"),
            Check("list_v1_pages_are_complete", "V1 pages together hold every file once", f"{_API}ListObjects.html"),
            Check("list_v1_respects_page_size", "No V1 page is larger than asked", f"{_API}ListObjects.html"),
        ),
        _listing, on_real_cluster=True,
    ),
    "S3-OBJ-004": Scenario(
        "Copy an object",
        "Can an application copy a file inside the cluster without downloading it? The test copies a file twice: once "
        "as it is, and once with new metadata. It checks both copies and that the original did not change.",
        "It copies within one bucket and does not cover large files, versions, conditions or encryption.",
        ("S3-OBJECT-COPY",),
        (*_BUCKET, "PutObject", "PutObjectTagging", "CopyObject", "GetObject", "HeadObject", "GetObjectTagging", *_CLEANUP),
        (
            Check("copy_keeps_content", "The copy has the same content (SHA-256)", f"{_API}CopyObject.html"),
            Check("copy_keeps_metadata", "The copy keeps the metadata", f"{_API}CopyObject.html"),
            Check("copy_keeps_tags", "The copy keeps the tags", _TAGGING),
            Check("copy_with_new_metadata_keeps_content", "The second copy has the same content", f"{_API}CopyObject.html"),
            Check("copy_with_new_metadata_replaces_it", "The second copy has the new metadata", f"{_API}CopyObject.html"),
            Check("copy_leaves_source_content", "The original has the same content (SHA-256)", f"{_API}CopyObject.html"),
            Check("copy_leaves_source_metadata", "The original keeps its metadata", f"{_API}CopyObject.html"),
        ),
        _copy, permissions=frozenset({"s3:GetObjectTagging", "s3:PutObjectTagging"}), on_real_cluster=True,
    ),
    "S3-OBJ-008": Scenario(
        "Partial and conditional reads",
        "Can an application read only part of a file, and avoid downloading a file it already has? The test reads ten "
        "bytes from the middle of a file, then reads it with conditions on its ETag, the file's fingerprint.",
        "It does not cover conditions on dates, several ranges, or ranges outside the file.",
        ("S3-OBJECT-READ",), (*_BUCKET, "PutObject", "GetObject", *_CLEANUP),
        (
            Check("range_returns_only_those_bytes", "Only the requested bytes are returned", f"{_API}GetObject.html"),
            Check("range_returns_no_wrong_bytes", "What came back is that part, or the whole file unchanged", f"{_API}GetObject.html"),
            Check("range_is_reported", "The answer says which part it is (206)", f"{_API}GetObject.html"),
            Check("if_match_same_returns_object", "If-Match with the right ETag returns the file (200)", f"{_API}GetObject.html"),
            Check("if_match_other_is_refused", "If-Match with another ETag is refused (412)", f"{_API}GetObject.html"),
            Check("if_none_match_same_is_not_modified", "If-None-Match with the right ETag says \"not modified\" (304)", f"{_API}GetObject.html"),
            Check("if_none_match_other_returns_object", "If-None-Match with another ETag returns the file (200)", f"{_API}GetObject.html"),
            Check("partial_reads_return_the_content", "Whenever the whole file came back, it was unchanged (SHA-256)", f"{_API}GetObject.html"),
        ),
        _partial_reads, on_real_cluster=True,
    ),
    "S3-OBJ-010": Scenario(
        "Object tags",
        "Can an application label a file with tags, change them and remove them? The test sets two tags, replaces them "
        "with one, and removes it.",
        "It does not cover tag limits, versions, or policies that depend on tags. AWS does not document how a file without tags is reported, so both ways are accepted.",
        ("S3-OBJECT-TAGGING",),
        (*_BUCKET, "PutObject", "PutObjectTagging", "GetObjectTagging", "DeleteObjectTagging", *_CLEANUP),
        (
            Check("object_tags_are_stored", "Both tags are stored", f"{_API}PutObjectTagging.html"),
            Check("object_tags_are_replaced_as_a_set", "New tags replace all old ones", _TAGGING),
            Check("object_tags_are_removed", "No tag is left after removing them", f"{_API}DeleteObjectTagging.html"),
        ),
        _object_tags,
        permissions=frozenset({"s3:DeleteObjectTagging", "s3:GetObjectTagging", "s3:PutObjectTagging"}),
        on_real_cluster=True,
    ),
    "S3-MPU-001": Scenario(
        "Upload a large file in parts",
        "Can an application upload a large file in several parts and get one correct file? The test uploads one part of "
        "5 MiB and one small part, completes the upload, and checks the content, the size and the metadata.",
        "It does not cover many parts, parallel parts, checksums, encryption or very large files.",
        ("S3-MULTIPART",), (*_UPLOAD, "CompleteMultipartUpload", "GetObject", "HeadObject", *_CLEANUP),
        (
            Check("multipart_content_matches", "The file is the parts in order (SHA-256)", _COMPLETE),
            Check("multipart_size_matches", "The reported size is right", _COMPLETE),
            Check("multipart_metadata_is_kept", "The metadata given at the start is on the file", _MULTIPART),
            Check("multipart_upload_is_finished", "The upload is no longer listed as unfinished", f"{_API}ListMultipartUploads.html"),
        ),
        _multipart, needs=CANCEL_ID, permissions=_UPLOAD_PERMISSIONS, largest_object=PART_SIZE + len(SMALL_PART), on_real_cluster=True,
    ),
    CANCEL_ID: Scenario(
        "Cancel an upload in parts",
        "Can an application cancel a large upload without leaving anything behind? The test uploads one part, cancels, "
        "and checks that the upload is gone, takes no more parts and left no file.",
        "It does not show that the space on the drives is free again, or what happens to parts that are still being sent.",
        ("S3-MULTIPART",), (*_UPLOAD, "AbortMultipartUpload", "ListObjectsV2", "DeleteBucket"),
        (
            Check("unfinished_upload_is_listed", "The unfinished upload is listed", f"{_API}ListMultipartUploads.html"),
            Check("aborted_upload_is_not_listed", "After cancelling, it is not listed", f"{_API}ListMultipartUploads.html"),
            Check("aborted_upload_accepts_no_part", "After cancelling, another part is refused (NoSuchUpload)", f"{_API}UploadPart.html"),
            Check("aborted_upload_leaves_no_object", "No file was created", _MULTIPART),
        ),
        _multipart_abort, permissions=_UPLOAD_PERMISSIONS, largest_object=len(SMALL_PART), on_real_cluster=True,
    ),
    "S3-MPU-003": Scenario(
        "Replace a part of an upload",
        "If a part is sent again, is the new version used? The test uploads part 1 twice with different content, and a "
        "part 3 without a part 2, lists the parts, completes the upload and checks the file.",
        "It does not cover long lists of parts, or part numbers with gaps when checksums are used.",
        ("S3-MULTIPART",), (*_UPLOAD, "ListParts", "CompleteMultipartUpload", "GetObject", *_CLEANUP),
        (
            Check("parts_are_listed", "Each part is listed once, with the size of its last version", f"{_API}ListParts.html"),
            Check("replaced_part_is_used", "The file contains the new version (SHA-256)", f"{_API}UploadPart.html"),
        ),
        _multipart_replace, needs=CANCEL_ID, permissions=_UPLOAD_PERMISSIONS | {"s3:ListMultipartUploadParts"},
        largest_object=PART_SIZE + len(SMALL_PART), on_real_cluster=True,
    ),
    "S3-MPU-005": Scenario(
        "Refuse a wrong completion",
        "Does the cluster refuse to build a file from wrong parts? The test completes three uploads wrongly: with a "
        "wrong ETag, with the parts in the wrong order, and with a first part that is too small. Each must be refused "
        "with the documented error, and no file may appear.",
        "It does not check whether the upload can still be completed correctly afterwards.",
        ("S3-MULTIPART",),
        (*_UPLOAD, "CompleteMultipartUpload", "ListObjectsV2", "AbortMultipartUpload", "DeleteBucket"),
        (
            Check("wrong_etag_is_refused", "A wrong ETag is refused (InvalidPart)", _COMPLETE),
            Check("wrong_order_is_refused", "The wrong order is refused (InvalidPartOrder)", _COMPLETE),
            Check("too_small_part_is_refused", "A first part that is too small is refused (EntityTooSmall)", _COMPLETE),
            Check("refused_uploads_leave_no_object", "No file was created", _MULTIPART),
        ),
        _multipart_refused, needs=CANCEL_ID, permissions=_UPLOAD_PERMISSIONS, largest_object=PART_SIZE, on_real_cluster=True,
    ),
    "S3-OBJ-005": Scenario(
        "Delete several files at once",
        "Can an application delete many files with one request? The test stores three files and deletes two of them, "
        "together with a name that never existed. The answer must name all three, and the third file must stay.",
        "It deletes two small files. It does not cover large batches, versions, files that may not be deleted, or conditions.",
        ("S3-OBJECT-CRUD",), (*_BUCKET, "PutObject", "DeleteObjects", "GetObject", *_CLEANUP),
        (
            Check("multi_delete_reports_each_file", "The answer names each file as deleted, also the missing one", f"{_API}DeleteObjects.html"),
            Check("multi_delete_removes_the_files", "Both files are gone", f"{_API}DeleteObjects.html"),
            Check("multi_delete_keeps_other_files", "The third file is unchanged (SHA-256)", f"{_API}DeleteObjects.html"),
        ),
        _delete_many, on_real_cluster=True,
    ),
    "S3-OBJ-007": Scenario(
        "Unusual file names",
        "Do files with unusual names work? The test stores files whose names contain spaces, plus and percent signs, "
        "symbols, other scripts, a double slash, or 1,024 bytes, and names that differ only in case or look alike in a "
        "web address. It reads each one back, compares the listing, and stores one empty file.",
        "AWS allows the percent sign, # and ~ but advises against them. Control characters, a backslash and folder parts "
        "named . or .. are not covered.",
        ("S3-OBJECT-CRUD",), (*_BUCKET, "PutObject", "GetObject", "HeadObject", "ListObjectsV2", *_CLEANUP),
        (
            Check("unusual_names_are_accepted", "Every name can be stored", f"{_GUIDE}object-keys.html"),
            Check("unusual_names_keep_their_content", "Each name returns its own content", f"{_GUIDE}object-keys.html"),
            Check("unusual_names_are_listed_unchanged", "The listing shows every name, unchanged and in order", f"{_API}ListObjectsV2.html"),
            Check("empty_file_is_kept", "An empty file is stored with size 0", f"{_API}PutObject.html"),
        ),
        _names, largest_object=1024, on_real_cluster=True,
    ),
    "S3-OBJ-009": Scenario(
        "Write only under a condition",
        "Can two applications avoid overwriting each other's work? The test writes a file only if it does not exist "
        "yet, and later only if it has not changed since it was read. Writes that do not meet the condition must be "
        "refused and change nothing.",
        "It sends one request at a time, so it does not show what happens when two writes meet. Conditional copies, "
        "deletes and uploads in parts are not covered.",
        ("S3-OBJECT-CRUD",), (*_BUCKET, "PutObject", "GetObject", *_CLEANUP),
        (
            Check("write_if_absent_works", "A write that needs a free name works if it is free", _CONDITIONS),
            Check("write_if_absent_is_refused_if_present", "It is refused if the file exists (PreconditionFailed)", _CONDITIONS),
            Check("write_with_old_etag_is_refused", "A write for another version is refused (PreconditionFailed)", _CONDITIONS),
            Check("write_with_current_etag_works", "A write for the current version works", _CONDITIONS),
            Check("conditional_writes_keep_the_right_content", "Refused writes changed nothing, accepted ones did", _CONDITIONS),
        ),
        _conditional_writes, largest_object=64, on_real_cluster=True,
    ),
    "S3-OBJ-011": Scenario(
        "Checksums and damaged uploads",
        "Does the cluster notice when a file is damaged on its way? The test sends content that does not match the "
        "checksum sent with it, once with SHA-256 and once with MD5. Both must be refused, and the stored file must not change.",
        "It covers small files and SHA-256 and MD5 only: no other algorithms, uploads in parts or GetObjectAttributes. "
        "Any refusal counts; the error code is only shown with the request. "
        "It cannot show what happens when a disk damages stored data.",
        ("S3-OBJECT-CRUD",), (*_BUCKET, "PutObject", "HeadObject", "GetObject", *_CLEANUP),
        (
            Check("checksum_is_kept", "The checksum sent with the file is returned later", f"{_API}HeadObject.html"),
            Check("damaged_upload_is_refused", "Content that does not match its checksum is refused", _INTEGRITY),
            Check("damaged_upload_with_md5_is_refused", "Content that does not match its MD5 is refused", f"{_API}PutObject.html"),
            Check("damaged_uploads_change_nothing", "The stored file is unchanged (SHA-256)", _INTEGRITY),
        ),
        _checksums, on_real_cluster=True,
    ),
    "S3-OBJ-012": Scenario(
        "Presigned links",
        "Can an application hand out a link that opens one file for a limited time? The test reads and uploads with "
        "links and no other credential. It also tries no link, a link for another file, writing with a link for "
        "reading, and a link that has expired. All of those must be refused.",
        "It is not compared with AWS as a whole, because the AWS pages that were read do not say what happens without a "
        "link or with a link for another file or request. The clocks of this host and the cluster must agree within a few "
        "seconds. Policies that restrict links are not covered. Links are never written to the report.",
        ("S3-OBJECT-CRUD",), (*_BUCKET, "PutObject", "PresignedGetObject", "PresignedPutObject", "GetObject", *_CLEANUP),
        (
            Check("read_without_a_link_is_refused", "Without a link the file cannot be read (403)"),
            Check("link_opens_the_file", "The link opens the file (200)", f"{_GUIDE}ShareObjectPreSignedURL.html"),
            Check("linked_file_is_intact", "The file is intact, read with the link or, if that is refused, without it (SHA-256)", f"{_GUIDE}ShareObjectPreSignedURL.html"),
            Check("link_does_not_open_another_file", "The same link does not open another file (403)"),
            Check("link_for_reading_cannot_write", "A link for reading cannot overwrite the file (403)"),
            Check("link_upload_stores_the_content", "A file uploaded with a link is stored correctly (SHA-256)", f"{_GUIDE}PresignedUrlUploadObject.html"),
            Check("expired_link_is_refused", "An expired link is refused (403)", f"{_GUIDE}using-presigned-url.html"),
        ),
        _links, on_real_cluster=True,
    ),
    "S3-MPU-004": Scenario(
        "Copy a large file in parts",
        "Can the cluster copy a large file in parts, without the application downloading it? The test copies a file of "
        "a little over 5 MiB as two ranges and compares the result with the original.",
        "It copies within one bucket. It does not cover conditions, wrong ranges, other buckets or very large files.",
        ("S3-MULTIPART",), (*_BUCKET, "PutObject", "ListMultipartUploads", "CreateMultipartUpload", "UploadPartCopy",
                            "CompleteMultipartUpload", "GetObject", *_CLEANUP),
        (
            Check("copied_parts_make_the_same_file", "The copy has the same content (SHA-256)", f"{_API}UploadPartCopy.html"),
            Check("part_copy_leaves_the_source", "The original is unchanged (SHA-256)", f"{_API}UploadPartCopy.html"),
            Check("part_copy_upload_is_finished", "The upload is no longer listed as unfinished", f"{_API}ListMultipartUploads.html"),
        ),
        _multipart_copy, needs=CANCEL_ID, permissions=_UPLOAD_PERMISSIONS, largest_object=PART_SIZE + len(SMALL_PART), on_real_cluster=True,
    ),
    "S3-MPU-006": Scenario(
        "List unfinished uploads",
        "Can an administrator find unfinished uploads, which use space but show in no file listing? The test starts "
        "two uploads and looks for them by full name, by the start of the name, in the whole bucket and page by page.",
        "MinIO documents that AIStor needs the full name here, unlike AWS, so a failure of the other checks is expected. "
        "It does not cover several uploads of one file or folder groups.",
        ("S3-MULTIPART",), (*_BUCKET, "ListMultipartUploads", "CreateMultipartUpload", "AbortMultipartUpload", "DeleteBucket"),
        tuple(Check(name, text, f"{_API}ListMultipartUploads.html") for name, text in (
            ("uploads_are_found_by_full_name", "The full name finds that upload"),
            ("uploads_are_found_by_start_of_name", "The start of the name finds both, in order"),
            ("uploads_of_a_bucket_are_listed", "Without a name, both are listed"),
            ("uploads_are_listed_in_pages", "Pages of one together show both"),
        )),
        _upload_listing, needs=CANCEL_ID, permissions=_UPLOAD_PERMISSIONS, on_real_cluster=True,
    ),
    VERSIONS_ID: Scenario(
        "Keep versions of a file",
        "Does a bucket keep the old content when a file is overwritten? The test switches versioning on for its own bucket, "
        "stores three different contents under the same name, and looks at the list of versions.",
        _VERSION_LIMITS,
        ("S3-VERSIONING",), (*_VERSIONED, "ListObjectsV2", "GetObjectVersion", *_VERSION_CLEANUP),
        (
            Check("new_bucket_keeps_no_versions", "A new bucket has versioning switched off", f"{_API}GetBucketVersioning.html"),
            Check("versioning_can_be_enabled", "Versioning can be switched on", f"{_API}GetBucketVersioning.html"),
            Check("each_write_gets_its_own_version", "Each of the three writes got an ID of its own", _VERSION_WORKFLOWS),
            Check("current_version_is_the_newest", "A normal read returns the newest content", _VERSION_READS),
            Check("overwritten_content_is_kept", "All three contents can be read by their version, unchanged", _VERSION_READS),
            Check("every_version_is_listed", "The list of versions has all three and nothing else", _VERSION_LIST),
            Check("versions_are_listed_newest_first", "The newest version comes first", _VERSION_LIST),
            Check("newest_version_is_marked", "Only the newest is marked as the current one", _VERSION_LIST),
            Check("normal_listing_shows_the_file_once", "A normal listing shows the file once", _VERSION_WORKFLOWS),
        ),
        _keep_versions, permissions=_VERSION_PERMISSIONS, sources_read_on="2026-12-27", on_real_cluster=True,
    ),
    "S3-VSN-002": Scenario(
        "Delete a file in a bucket that keeps versions",
        "Can a deleted file be brought back? In a bucket that keeps versions, a normal delete only adds a delete marker. The "
        "test deletes a file with two versions, checks that it looks deleted and that both versions are still there, and then "
        "removes the marker.",
        _VERSION_LIMITS, ("S3-VERSIONING",), (*_VERSIONED, "ListObjectsV2", "DeleteObject", "GetObjectVersion", "HeadObjectVersion", *_VERSION_CLEANUP),
        (
            _COMPLETE_VERSIONS,
            Check("delete_answers_with_a_marker", "The delete says that it added a delete marker", f"{_API}DeleteObject.html"),
            Check("hidden_file_is_not_found", "A normal read says \"not found\"", _MARKERS),
            Check("answer_mentions_the_marker", "That answer mentions the delete marker", _MARKERS),
            Check("normal_listing_hides_the_file", "A normal listing no longer shows the file", _MARKERS),
            Check("marker_is_listed_as_the_newest", "The list of versions has both versions, and the marker as the newest", _MARKERS),
            Check("hidden_versions_keep_their_content", "Both versions can still be read, unchanged", _VERSION_WORKFLOWS),
            Check("listed_marker_is_the_reported_one", "The marker in the list is the one that the delete reported", f"{_API}DeleteObject.html"),
            Check("marker_cannot_be_read", "Reading the marker itself is refused (HTTP 405)", _MARKERS),
            Check("removing_the_marker_brings_the_file_back", "Without the marker, the file is back with its last content",
                  f"{_GUIDE}ManagingDelMarkers.html"),
        ),
        _delete_marker, needs=VERSIONS_ID, permissions=_VERSION_PERMISSIONS, sources_read_on="2026-12-27", on_real_cluster=True,
    ),
    "S3-VSN-003": Scenario(
        "Read and permanently delete single versions",
        "Can each version be read and deleted on its own? The test stores three versions, reads each one, permanently deletes "
        "the middle one and then the newest one, and checks what is left each time.",
        _VERSION_LIMITS + " The exact error for a version that no longer exists is not checked, because the AWS pages that were read do not name it.",
        ("S3-VERSIONING",), (*_VERSIONED, "GetObjectVersion", "HeadObjectVersion", *_VERSION_CLEANUP),
        (
            Check("each_version_keeps_its_content", "Each version returns its own content", _VERSION_READS),
            _COMPLETE_VERSIONS,
            Check("deleted_version_is_gone", "The deleted version is no longer returned", _VERSION_WORKFLOWS),
            Check("permanent_delete_leaves_no_marker", "The other two are listed, and no delete marker was added", _VERSION_WORKFLOWS),
            Check("permanent_delete_keeps_the_others", "The other two are unchanged", _VERSION_WORKFLOWS),
            Check("previous_version_becomes_current", "After deleting the newest, a normal read returns the one before", _VERSION_READS),
        ),
        _single_versions, needs=VERSIONS_ID, permissions=_VERSION_PERMISSIONS, sources_read_on="2026-12-27", on_real_cluster=True,
    ),
    "IAM-TEN-002": Scenario(
        "A tenant uses its own bucket",
        "Can a tenant do its normal work with a policy for its own buckets only? Tenant A stores, reads, lists, tags, "
        "copies, uploads in parts and deletes files in its own bucket.",
        _ONE_POLICY, ("IAM-TENANCY",), _TENANT_ALL,
        (
            Check("tenant_can_use_its_own_bucket", "Every kind of request works"),
            Check("tenant_reads_back_its_own_content", "Whatever was read back was unchanged"),
        ),
        tenant_steps.own_bucket, needs=CANCEL_ID, permissions=_TENANT_PERMISSIONS, users=("tenant-a",), on_real_cluster=True,
    ),
    "IAM-TEN-003": Scenario(
        "A tenant tries to reach another tenant's files",
        "Can one tenant see, change or delete another tenant's files? Tenant B tries to list, read, copy, overwrite, tag "
        "and delete files in tenant A's bucket, and to interfere with an upload there. Every attempt must be refused. "
        "The framework's own user then checks that nothing changed.",
        "Before that, tenant A sends the same kinds of request itself, so that a refusal cannot come from a mistake in the "
        "request. " + _ONE_POLICY, ("IAM-TENANCY",), _TENANT_ALL,
        (
            Check("other_tenant_cannot_read", "Every attempt to list, read or copy the files is refused", _DENY),
            Check("other_tenant_cannot_touch_uploads", "Every attempt on the unfinished upload is refused", _DENY),
            Check("other_tenant_cannot_change", "Every attempt to write, tag or delete is refused", _DENY),
            Check("other_tenant_changed_nothing", "Files, tags and the upload are as before"),
            Check("same_requests_work_for_the_owner", "The same kinds of request work for the tenant who may send them"),
            Check("other_tenant_can_use_its_own_bucket", "Tenant B's credential works in its own bucket, before and after"),
        ),
        tenant_steps.other_tenant, needs=CANCEL_ID, permissions=_TENANT_PERMISSIONS, users=("tenant-a", "tenant-b"), on_real_cluster=True,
    ),
    "IAM-TEN-004": Scenario(
        "Names that could confuse the tenant boundary",
        "Can a tenant get past its boundary with a clever name? Tenant A tries a bucket of a tenant called \"ab\", a file "
        "in tenant B's bucket whose path contains the name of A's bucket, and paths with ../ or with its percent codes as text.",
        "A percent code that the server itself decodes as ../, capital letters, control characters and names on other levels of the network path are not covered. " + _ONE_POLICY,
        ("IAM-TENANCY",), (*_BUCKET, "PutObject", "GetObject", "ListObjectsV2", *_CLEANUP),
        (
            Check("similar_tenant_name_is_refused", "The bucket of a tenant with a similar name is refused", _DENY),
            Check("own_bucket_name_as_folder_is_refused", "A file below a folder named like the own bucket is refused", _DENY),
            Check("path_tricks_reach_nothing", "Paths with ../ return nothing"),
            Check("tenant_can_still_use_its_own_bucket", "The tenant's credential works in its own bucket, before and after"),
        ),
        tenant_steps.confusing_names, users=("tenant-a", "tenant-b"), on_real_cluster=True,
    ),
    "IAM-TEN-005": Scenario(
        "Users with fewer rights",
        "Do a read-only policy and an explicit Deny work? One user may only read tenant A's files and tries to change them. "
        "Another may do everything that tenant A may, but a Deny forbids deleting, and it tries to delete.",
        _ONE_POLICY, ("IAM-TENANCY",), _TENANT_ALL,
        (
            Check("reader_cannot_change", "Every attempt of the read-only user to change something is refused", _DENY),
            Check("explicit_deny_stops_deletes", "The Deny wins over the Allow: deletes are refused", _DENY),
            Check("restricted_users_changed_nothing", "Files and tags are as before"),
            Check("reader_can_read", "The read-only user can read, list and see tags, before and after"),
            Check("explicit_deny_leaves_other_rights", "The user with the Deny can still write, read and list, before and after"),
            Check("same_requests_work_for_the_owner", "The same kinds of request work for the tenant who may send them"),
        ),
        tenant_steps.restricted_users, needs=CANCEL_ID, permissions=_TENANT_PERMISSIONS,
        users=("tenant-a", "tenant-a-reader", "tenant-a-keeper"), on_real_cluster=True,
    ),
    "IAM-TEN-009": Scenario(
        "Bucket settings and administration",
        "Can a tenant change the settings of a bucket, or look at the cluster? Tenant A tries it on its own bucket and "
        "tenant B on A's: read, set and remove the bucket policy, read and set its tags, create and delete buckets, and read the server "
        "information. All must be refused. It also records whether tenant B is shown the name of A's bucket.",
        "No tenant is allowed these requests, so there is no proof that the same request would work for someone else, except "
        "for the framework's own user, who creates, tags and deletes the buckets. Removing all tags is not tried, because it would "
        "take the framework's mark off the bucket. Other settings, such as versioning, "
        "encryption, lifecycle and replication, and user administration are not covered. " + _ONE_POLICY,
        ("IAM-TENANCY",),
        (*_BUCKET, "GetBucketPolicy", "PutBucketPolicy", "DeleteBucketPolicy", "GetBucketTagging", "ListBuckets", "PutObject",
         "GetObject", "ListObjectsV2", *_CLEANUP),
        (
            Check("tenant_cannot_change_its_bucket_settings", "Every attempt on the tenant's own bucket is refused", _DENY),
            Check("other_tenant_cannot_reach_bucket_settings", "Every attempt on the other tenant's bucket is refused", _DENY),
            Check("tenants_cannot_delete_a_bucket", "Deleting the bucket is refused to both", _DENY),
            Check("bucket_settings_are_unchanged", "Tags and policy are as before"),
            Check("both_tenants_can_use_their_own_bucket", "Both credentials work in their own bucket, before and after"),
            Check("other_bucket_names_are_hidden", "The list of buckets does not show the other tenant's bucket"),
        ),
        tenant_steps.bucket_settings, users=("tenant-a", "tenant-b"), on_real_cluster=True,
    ),
    "IAM-TEN-008": Scenario(
        "Temporary logins of a tenant",
        "Can a tenant use a temporary login to get more rights than it has? Tenant C asks for temporary logins that last 15 "
        "minutes: a plain one, one that may only read, and one whose policy names tenant B's bucket too. It uses them in both "
        "buckets, with a missing and a wrong session token, and after they expired. It also asks for a login for tenant B.",
        _LOGIN_LIMITS + " It takes about 16 minutes, because AIStor makes no shorter login. If AIStor ignores the request for "
        "another user and gives tenant C a login of its own, the result is inconclusive.",
        ("IAM-TENANCY",), (*_LOGIN_ALL, "PresignedGetObject", "AssumeRole"),
        (
            Check("temporary_login_works", "The temporary login can write, read and list in the tenant's own bucket"),
            Check("temporary_login_stays_in_its_tenant", "It is refused in the other tenant's bucket"),
            Check("session_policy_allows_what_it_names", "A login that may only read can read"),
            Check("session_policy_is_a_limit", "It cannot write or delete", _STS),
            Check("login_with_a_wide_policy_works", "The login whose policy names both tenants' buckets works in the tenant's own, unless AIStor turns the policy down"),
            Check("session_policy_adds_nothing", "That login still cannot reach the other tenant's bucket", _STS),
            Check("session_token_is_required", "Without the right session token, the login is refused", _TEMPORARY),
            Check("tenant_gets_no_login_for_another_user", "Asking for a login for the other tenant is refused"),
            Check("expired_login_is_refused", "The login works a minute before it expires, and is refused afterwards", _TEMPORARY),
            *_OWN_LAST,
        ),
        login_steps.temporary_logins, permissions=frozenset({"s3:GetObjectTagging"}), users=("tenant-b", "tenant-c"),
        sources_read_on="2026-12-29", on_real_cluster=True,
    ),
    "IAM-TEN-010": Scenario(
        "Access keys of a tenant",
        "Can a tenant use an access key to get more rights than it has? Tenant C makes access keys for itself: a plain one, one "
        "that may only read, one whose policy names tenant B's bucket too, and one that expires after 16 minutes. It uses them in "
        "both buckets, and the last one again after it expired.",
        _LOGIN_LIMITS + " If the cluster does not let a tenant make keys, the test is skipped. It takes about 17 minutes. The end of a key "
        "is a time that this host sets, so the test is inconclusive if the clocks differ by more than five seconds.",
        ("IAM-TENANCY",), (*_LOGIN_ALL, "PresignedGetObject", "CreateServiceAccount", "RemoveServiceAccount"),
        (
            Check("access_key_works", "The access key can write, read and list in the tenant's own bucket"),
            Check("access_key_stays_in_its_tenant", "It is refused in the other tenant's bucket"),
            Check("key_policy_allows_what_it_names", "A key that may only read can read"),
            Check("key_policy_is_a_limit", "It cannot write or delete"),
            Check("key_with_a_wide_policy_works", "The key whose policy names both tenants' buckets works in the tenant's own, unless AIStor turns the policy down"),
            Check("key_policy_adds_nothing", "That key still cannot reach the other tenant's bucket"),
            Check("expired_key_is_refused", "The key works a minute before it expires, and is refused afterwards"),
            *_OWN_LAST,
        ),
        login_steps.access_keys, permissions=frozenset({"s3:GetObjectTagging"}), users=("tenant-b", "tenant-c"),
        sources_read_on="2026-12-29", on_real_cluster=True,
    ),
    "IAM-TEN-011": Scenario(
        "A tenant tries to get more rights",
        "Can a tenant give itself or someone else more rights? Tenant A, whose policy forbids it, tries to make an access key. "
        "Tenant C tries to make a key for tenant B, to list B's keys, and to attach a policy. A key and a temporary login that "
        "may only read each try to make a key that may write.",
        _LOGIN_LIMITS + " The policy that tenant C tries to attach is the one it already has, so that nothing changes if it "
        "works. No tenant may do that, so there is no proof that the same request would work for someone else. If the cluster "
        "does not let a tenant make keys, the test is skipped.",
        ("IAM-TENANCY",),
        (*_LOGIN_ALL, "AssumeRole", "CreateServiceAccount", "RemoveServiceAccount", "ListAccessKeys", "AttachPolicy"),
        (
            Check("forbidden_tenant_makes_no_key", "A tenant whose policy forbids it cannot make a key for itself"),
            Check("tenant_makes_no_key_for_another_user", "A tenant cannot make a key for another tenant"),
            Check("tenant_cannot_change_policies", "A tenant cannot attach a policy"),
            Check("limited_login_makes_no_stronger_key", "A login that may only read cannot make a key that may write"),
            Check("tenant_sees_no_keys_of_another_user", "A tenant is not shown another tenant's keys"),
            *_OWN_LAST,
        ),
        login_steps.more_rights, permissions=frozenset({"s3:GetObjectTagging"}), users=("tenant-a", "tenant-b", "tenant-c"),
        sources_read_on="2026-12-29", on_real_cluster=True,
    ),
    "IAM-TEN-006": Scenario(
        "Permissions through a group",
        "Do permissions that a user has only through a group work, and do they end with it? First a "
        "Deny on the group is set against an Allow of the user. Then the user's own policy is taken and the group's is its only one; "
        "the user leaves the group, and later the group is disabled. After each "
        "change the user's own credential, an access key, a temporary login and links signed before are tried again.",
        _CHANGE_LIMITS, ("IAM-TENANCY",), (*_CHANGE_ALL, "ListObjectsV2"),
        (
            Check("group_deny_wins", "A Deny of the group stops deletes although the user's own policy allows them", _DENY),
            Check("group_deny_leaves_the_rest", "What the Deny does not name still works"),
            Check("withdrawn_policy_ends_access", "After the policy was taken from the user, every credential is refused"),
            Check("group_permission_works", "With the group's permission alone, every credential works"),
            Check("leaving_the_group_ends_access", "After the user left the group, every credential is refused"),
            Check("disabled_group_ends_access", "After the group was disabled, every credential is refused"),
            *_CHANGE_LAST,
        ),
        change_steps.groups, permissions=_UPLOAD_PERMISSIONS, users=("tenant-a",), sources_read_on="2026-12-29", identity=True,
        on_real_cluster=True,
    ),
    "IAM-TEN-007": Scenario(
        "Withdrawn credentials",
        "Does access stop when an administrator withdraws a credential? An access key is disabled, another one deleted, temporary logins are "
        "revoked, the user gets a new secret, is disabled, and is removed. After each change every credential is tried again: the withdrawn "
        "ones must stop, and those that nobody touched must go on.",
        "No source says what must happen to access keys when temporary logins are revoked, and to both when the user gets a new secret. "
        "The report shows it, and either answer passes. AIStor revokes temporary logins only if its operator switched that on; if not, "
        "that check passes and the report says so. " + _CHANGE_LIMITS,
        ("IAM-TENANCY",), (*_CHANGE_ALL, "ListObjectsV2"),
        (
            Check("disabled_key_is_refused", "A disabled access key is refused"),
            Check("deleted_key_is_refused", "A deleted access key is refused"),
            Check("revoked_temporary_logins_are_refused", "Revoked temporary logins are refused, if the cluster can revoke them"),
            Check("old_secret_is_refused", "After the user got a new secret, the old one is refused"),
            Check("new_secret_works", "The new secret works"),
            Check("disabled_user_is_refused", "After the user was disabled, every credential is refused"),
            Check("removed_user_is_refused", "After the user was removed, every credential is refused"),
            Check("other_credentials_keep_working", "Credentials that nobody touched are never refused"),
            *_CHANGE_LAST,
        ),
        change_steps.credentials, permissions=_UPLOAD_PERMISSIONS, users=("tenant-a",), sources_read_on="2026-12-29", identity=True,
        on_real_cluster=True,
    ),
    "IAM-TEN-012": Scenario(
        "Withdrawn and replaced policies",
        "Does access stop when an administrator takes a policy from a user, or replaces its text by a narrower one? After each change the "
        "user's own credential, an access key and a temporary login are tried again, after the first one also links signed before.",
        _CHANGE_LIMITS, ("IAM-TENANCY",), (*_CHANGE_ALL, "ListObjectsV2"),
        (
            Check("withdrawn_policy_ends_access", "After the policy was taken from the user, every credential is refused"),
            Check("replaced_policy_ends_writes", "After the policy became read-only, writing is refused to every credential"),
            Check("replaced_policy_still_allows_reads", "Reading still works then"),
            *_CHANGE_LAST,
        ),
        change_steps.policies, permissions=_UPLOAD_PERMISSIONS, users=("tenant-a",), sources_read_on="2026-12-29", identity=True,
        on_real_cluster=True,
    ),
    "REPL-BKT-001": Scenario(
        "Files are copied to the other cluster",
        "Does a file written on the first cluster arrive on the second one, unchanged? It writes a small, an empty and a larger "
        "file, one of them with tags, and compares content, metadata and tags of the copies.",
        "Each file gets five minutes. Uploads in parts have a test of their own. " + _COPY_LIMITS,
        ("S3-REPLICATION",), (*_COPY_SETUP, "PutObject", "GetObjectVersion", "HeadObjectVersion", "GetObjectVersionTagging", "DeleteObjectVersion"),
        (
            _ARRIVED, _IN_TIME, _MARKED,
            *_SAME,
            _COMPLETED,
        ),
        replication.copy_files, permissions=_COPY_PERMISSIONS, largest_object=len(replication.LARGE), sources_read_on="2026-12-27",
        two_clusters=True, on_real_cluster=True,
    ),
    "REPL-BKT-003": Scenario(
        "Changes and deletes are copied too",
        "Does the second cluster follow when a file changes? It overwrites a file twice, changes its tags, permanently deletes "
        "one version and then deletes the file normally. After each step the second cluster must list the same.",
        "AWS never copies the permanent delete of a version, but AIStor does by default and the owner wants it, so it is expected here. "
        + _COPY_LIMITS,
        ("S3-REPLICATION",),
        (*_COPY_SETUP, "PutObject", "PutObjectVersionTagging", "GetObjectVersionTagging", "DeleteObject", "GetObject", "GetObjectVersion",
         "HeadObjectVersion", "DeleteObjectVersion"),
        (
            _ARRIVED, _IN_TIME, _MARKED,
            Check("versions_are_copied_in_order", "The second cluster lists all versions, the newest first", _REPLICATION),
            Check("changed_tags_are_copied", "Tags changed later arrive too", _REPLICATED),
            _COMPLETED,
            Check("permanent_delete_is_copied", "A permanently deleted version disappears from the second cluster too (AWS keeps it there)"),
            Check("source_finishes_the_permanent_delete", "The first cluster no longer lists that version either"),
            Check("delete_marker_is_copied", "The delete marker arrives", _REPLICATED),
            Check("copy_is_hidden_too", "The second cluster no longer shows the deleted file", _MARKERS),
            Check("deletes_keep_the_other_copies", "The other versions keep their content on the second cluster", _VERSION_READS),
            Check("source_keeps_its_own_versions", "The first cluster lists the same", _VERSION_LIST),
        ),
        replication.copy_changes, needs="REPL-BKT-001", permissions=_COPY_PERMISSIONS, sources_read_on="2026-12-27", two_clusters=True, on_real_cluster=True,
    ),
    "REPL-BKT-009": Scenario(
        "A one-way rule copies nothing back",
        "Does a file written directly on the second cluster stay there? A file on the first cluster is written after it. Once that "
        "one has been copied, and after a further wait, the first cluster must still not have the other.",
        "It waits ten seconds more, so a file copied back later would not be noticed. " + _COPY_LIMITS,
        ("S3-REPLICATION",), (*_COPY_SETUP, "PutObject", "GetObjectVersion", "HeadObjectVersion", "DeleteObjectVersion"),
        (
            _ARRIVED, _IN_TIME, _MARKED,
            Check("nothing_is_copied_back", "The file written on the second cluster does not appear on the first", _REPLICATION),
            Check("destination_keeps_its_own_file", "That file is unchanged on the second cluster", _REPLICATION),
        ),
        replication.one_way_only, needs="REPL-BKT-001", permissions=_COPY_PERMISSIONS, sources_read_on="2026-12-27", two_clusters=True, on_real_cluster=True,
    ),
    "REPL-BKT-010": Scenario(
        "A file uploaded in parts is copied",
        "Large files are usually uploaded in parts. Does such a file arrive on the second cluster, unchanged? It uploads one file in "
        "two parts of about 5 MiB together, with metadata and tags, and compares the copy.",
        "Five minutes from the end of the upload. It does not compare the ETag or the number of parts of the copy, and does not cover "
        "very large files or many parts. " + _COPY_LIMITS,
        ("S3-REPLICATION", "S3-MULTIPART"),
        (*_COPY_SETUP, "ListMultipartUploads", "CreateMultipartUpload", "UploadPart", "CompleteMultipartUpload", "GetObjectVersion",
         "HeadObjectVersion", "GetObjectVersionTagging", "DeleteObjectVersion"),
        (
            _ARRIVED, _IN_TIME, _MARKED, *_SAME,
            _COMPLETED,
        ),
        replication.copy_upload, needs="REPL-BKT-001", permissions=_COPY_PERMISSIONS | _UPLOAD_PERMISSIONS,
        largest_object=sum(map(len, replication.PARTS)), sources_read_on="2026-12-27", two_clusters=True, on_real_cluster=True,
    ),
    "REPL-BKT-006": Scenario(
        "Files written during an outage arrive after it",
        "What happens to files that are written while the first cluster cannot deliver copies? One file is copied first. Then the "
        "delivery is interrupted, that file is overwritten and two new ones are written. None of them may reach the second cluster, and all "
        "must arrive, unchanged, once the interruption is over.",
        _OUTAGE,
        ("S3-REPLICATION",),
        (*_COPY_SETUP, "PutObject", "GetObjectVersion", "HeadObjectVersion", "GetObjectVersionTagging", "DeleteObjectVersion", *_OUTAGE_STEPS),
        (
            _BEFORE,
            Check("earlier_copies_stay_readable", "During the outage the second cluster still returns the earlier copy", _REPLICATION),
            _ARRIVED,
            _MARKED, *_SAME, _COMPLETED,
            Check("changes_arrive_after_the_outage", "Every file written during the outage arrives, the versions in the right order"),
        ),
        replication.write_during_outage, needs="REPL-BKT-001", permissions=_COPY_PERMISSIONS, largest_object=len(replication.LARGE),
        sources_read_on="2026-12-28", two_clusters=True, outage=True, on_real_cluster=True,
    ),
    "REPL-BKT-011": Scenario(
        "Changes and deletes made during an outage arrive after it",
        "Are changes lost that are made while the first cluster cannot deliver them? Three files are copied first. During the "
        "interruption one version is permanently deleted, one file is deleted normally and one gets other tags. A new file is written "
        "too. The second cluster must follow all of it afterwards.",
        "AWS never copies the permanent delete of a version, but AIStor does and the owner wants it. " + _OUTAGE,
        ("S3-REPLICATION",),
        (*_COPY_SETUP, "PutObject", "PutObjectVersionTagging", "GetObjectVersionTagging", "DeleteObject", "GetObjectVersion",
         "HeadObjectVersion", "DeleteObjectVersion", *_OUTAGE_STEPS),
        (
            _BEFORE, _ARRIVED, _MARKED, *_SAME, _COMPLETED,
            Check("deletes_keep_the_other_copies", "The other versions keep their content on the second cluster", _VERSION_READS),
            Check("source_lists_its_own_changes", "The first cluster lists the result of its own changes", _VERSION_LIST),
            Check("new_file_is_copied", "The file written during the outage arrives", _REPLICATION),
            Check("changed_tags_are_copied", "Tags changed later arrive too", _REPLICATED),
            Check("permanent_delete_is_copied", "A permanently deleted version disappears from the second cluster too (AWS keeps it there)"),
            Check("delete_marker_is_copied", "The delete marker arrives", _REPLICATED),
        ),
        replication.change_during_outage, needs="REPL-BKT-001", permissions=_COPY_PERMISSIONS, sources_read_on="2026-12-28",
        two_clusters=True, outage=True, on_real_cluster=True,
    ),
    "REPL-BKT-012": Scenario(
        "How long a change made during an outage waits if nobody asks for it",
        "After a short outage a change can stay missing on the second cluster until something reads or lists the file on the first one. How "
        "long does that take if nobody does? Six new files are written during an outage. After it only the second cluster is watched, until "
        "all are there, for up to 24 hours. The top of the report says when each file arrived.",
        "It passes even if a file arrives only after the first cluster was asked, because AIStor documents no time. The times are those of "
        "one run, and are exact only to the pause between two looks: ten seconds at first, a minute later on. Anything else that reads or "
        "lists the bucket on the first cluster during the wait makes the result worthless, and the test cannot notice it. The "
        "login that delivers the copies is disabled for less than a minute; a broken network may behave differently.",
        ("S3-REPLICATION",),
        (*_COPY_SETUP, "PutObject", "GetObjectVersion", "HeadObjectVersion", "GetObjectVersionTagging", "DeleteObjectVersion", *_OUTAGE_STEPS),
        (
            _BEFORE, _ARRIVED, _MARKED, *_SAME, _COMPLETED,
            Check("changes_arrive_after_the_outage", "Every file written during the outage arrives, the versions in the right order"),
        ),
        replication.wait_without_asking, needs="REPL-BKT-001", permissions=_COPY_PERMISSIONS, sources_read_on="2026-12-28",
        two_clusters=True, outage=True, on_real_cluster=True,
    ),
}
