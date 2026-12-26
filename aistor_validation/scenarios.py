"""The tests themselves: what each one is about, what it checks, and its steps.

Steps use the engine's helpers, which save ownership before each create and record every request and check.
Cleanup is not a step: the engine removes and verifies whatever is left.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from .errors import AssertionMismatch, ResourceAlreadyExists

if TYPE_CHECKING:
    from .engine import RunEngine


SCENARIO_ID = "S3-OBJ-CRUD-FAKE-001"
PROBE_ID = "S3-BKT-PROBE-002"
OBJECT_ID = "S3-OBJ-CRUD-001"
PAYLOAD = b"aistor-validation CRUD payload\n"
SOURCES_READ_ON = "2026-12-26"
_API = "https://docs.aws.amazon.com/AmazonS3/latest/API/API_"
_GUIDE = "https://docs.aws.amazon.com/AmazonS3/latest/userguide/"


@dataclass(frozen=True)
class Check:
    name: str
    text: str
    source: str | None = None  # the AWS page that documents the expected behavior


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
    in_fake: bool = False
    on_real_cluster: bool = False  # change only after an independent review and with the owner's approval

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


# -- one small object ------------------------------------------------------------


def _crud(run: RunEngine) -> None:
    prefix, marker = run.registry.prefix, run.registry.marker
    bucket, key = f"{prefix}crud", f"{prefix}payload.txt"
    name = f"{bucket}/{key}"

    run._create_bucket(bucket)
    object_id = _put(run, bucket, key, PAYLOAD, _labels(run))

    body = run._call("GetObject", name, lambda: run.adapter.get_object(bucket, key))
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

    body = run._call("GetObject", name, lambda: run.adapter.get_object(bucket, key))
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
        body = run._call("GetObject", name, lambda: run.adapter.get_object(bucket, key))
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
    unchanged = f"{_sha256(PAYLOAD)} blue"
    run._assert("copy_leaves_source_unchanged", f"{bucket}/{source}", unchanged, f"{content} {color}", stop=False)


def _partial_reads(run: RunEngine) -> None:
    prefix = run.registry.prefix
    bucket, key = f"{prefix}read", f"{prefix}file.txt"
    name = f"{bucket}/{key}"

    def read(**conditions: str) -> dict[str, Any]:
        return run._call("GetObject", name, lambda: run.adapter.read_object(bucket, key, **conditions))

    run._create_bucket(bucket)
    _put(run, bucket, key, PAYLOAD, _labels(run))

    part = read(byte_range="bytes=5-14")
    run._assert("range_returns_only_those_bytes", name, PAYLOAD[5:15].decode(), part["body"].decode("latin-1"), stop=False)
    observed = f"{part['status']}, {part['content_range']}"
    run._assert("range_is_reported", name, f"206, bytes 5-14/{len(PAYLOAD)}", observed, stop=False)
    etag, other = read()["etag"], '"00000000000000000000000000000000"'
    whole = f"200, {_sha256(PAYLOAD)}"
    for check, conditions, expected in (
        ("if_match_same_returns_object", {"if_match": etag}, whole),
        ("if_match_other_is_refused", {"if_match": other}, "412"),
        ("if_none_match_same_is_not_modified", {"if_none_match": etag}, "304"),
        ("if_none_match_other_returns_object", {"if_none_match": other}, whole),
    ):
        answer = read(**conditions)
        observed = f"{answer['status']}, {_sha256(answer['body'])}" if answer["status"] == 200 else str(answer["status"])
        run._assert(check, name, expected, observed, stop=False)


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


_BUCKET = ("CreateBucket", "PutBucketTagging")
_CLEANUP = ("DeleteObject", "DeleteBucket")
_CONSISTENCY, _TAGGING = f"{_GUIDE}Welcome.html", f"{_GUIDE}object-tagging.html"
_NO_VERSIONS = "It uses one small file in a bucket without versioning, one request at a time."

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
            Check("copy_leaves_source_unchanged", "The original is unchanged (SHA-256 and metadata)", f"{_API}CopyObject.html"),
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
            Check("range_is_reported", "The answer says which part it is (206)", f"{_API}GetObject.html"),
            Check("if_match_same_returns_object", "If-Match with the right ETag returns the file (status and SHA-256)", f"{_API}GetObject.html"),
            Check("if_match_other_is_refused", "If-Match with another ETag is refused (412)", f"{_API}GetObject.html"),
            Check("if_none_match_same_is_not_modified", "If-None-Match with the right ETag says \"not modified\" (304)", f"{_API}GetObject.html"),
            Check("if_none_match_other_returns_object", "If-None-Match with another ETag returns the file (status and SHA-256)", f"{_API}GetObject.html"),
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
}
