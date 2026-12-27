"""One-way bucket replication: the steps of its tests, and the cleanup of files that exist on both clusters.

The buckets and the rule are set up by hand and stay (docs/decisions/ADR-0008-fixed-replication-buckets.md).
"Source" is the run's own cluster, "destination" the other one, reached inside ``run.on_peer()``.

Reading or listing a file makes AIStor retry a failed copy. So the steps look at the destination first, and ask the
source for its status only when that is the question.
"""

from __future__ import annotations

import time
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, Callable

from .errors import AdapterError, ProductError, ResourceNotFound, SetupNotAsApproved
from .registry import OwnershipViolation

if TYPE_CHECKING:
    from .engine import RunEngine


COPY_LIMIT_SECONDS = 300.0  # the owner's limit for one file, 2026-12-27
FURTHER_WAIT_SECONDS = 10.0  # before "it did not appear" counts
LARGE = bytes(range(256)) * 400
FINAL = {"DELETE_CONFIRMED", "NOT_CREATED", "NOT_OWNED"}
UNKNOWN = {"CREATE_INTENT", "STATE_UNKNOWN"}
COPIED = {"COMPLETED", "REPLICA"}  # the second if a file came from the other cluster


def wait_for(look: Callable[[], bool], limit: float) -> bool:
    """Ask again, less and less often, until it is so or the time is up. Always asks once more at the end."""
    deadline, pause = time.monotonic() + limit, 0.25
    while not look():
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(pause, left))
        pause = min(pause * 1.5, 10)
    return True


def _side(run: RunEngine, destination: bool) -> Any:
    return run.on_peer() if destination else nullcontext()


def _versions(run: RunEngine, name: str, *, destination: bool = False) -> dict[str, list[str]]:
    bucket, _, key = name.partition("/")
    with _side(run, destination):
        return run._call("ListObjectVersions", name, lambda: run.adapter.list_versions(bucket, key or None))


def _status(run: RunEngine, name: str, version: str, *, destination: bool = False) -> str:
    bucket, _, key = name.partition("/")
    with _side(run, destination):
        return run._call("HeadObjectVersion", name, lambda: run.adapter.replication_status(bucket, key, version))


# -- setup -----------------------------------------------------------------------


def check_setup(run: RunEngine) -> str:
    """The fixed bucket's name, if both sides are exactly as approved and empty. Changes nothing."""
    approved = run.profile["environment"]["replication"]
    bucket = approved["bucket"]
    for destination in (False, True):
        with _side(run, destination):
            adapter = run.adapter
            try:
                tagged = run._call("GetBucketTagging", bucket, lambda: adapter.is_fixed_bucket(bucket))
            except ResourceNotFound:
                tagged = False
            if not tagged:
                raise SetupNotAsApproved("a replication bucket is missing or does not carry its tag")
            if run._call("GetBucketVersioning", bucket, lambda: adapter.versioning(bucket)) != "Enabled":
                raise SetupNotAsApproved("a replication bucket does not keep versions")
            rules = run._call("GetBucketReplication", bucket, lambda: adapter.replication_rules(bucket))
            wanted = [] if destination else [
                {"enabled": True, "all_files": True, "delete_markers": True, "destination": approved["rule_destination"]}]
            if rules != wanted:
                raise SetupNotAsApproved("the replication rules are not the approved ones")
            listed = run._call("ListObjectVersions", bucket, lambda: adapter.list_versions(bucket))
            if listed["files"] or listed["markers"]:
                raise SetupNotAsApproved("a replication bucket is not empty; an earlier run may need to be reconciled")
    return bucket


# -- files on both clusters --------------------------------------------------------


class _File:
    """One name in the fixed bucket. Versions have labels, so that no version ID gets into the report."""

    def __init__(self, run: RunEngine, bucket: str, name: str):
        self.run, self.bucket, self.key = run, bucket, f"{run.registry.prefix}{name}"
        self.label, self.name = name, f"{bucket}/{self.key}"
        self.ids: dict[str, str] = {}
        self.sent: dict[str, tuple[bytes, dict[str, str], dict[str, str]]] = {}

    def put(self, label: str, body: bytes, tags: dict[str, str] | None = None, *, destination: bool = False, **labels: str) -> None:
        run = self.run
        metadata = {**labels, "stage": label, "test-run-id": run.run_id, "avf-ownership-marker": run.registry.marker}
        if not self.ids:
            run._expect_copy(self.name, on_peer=not destination)

        def send() -> None:
            answer.append(run.adapter.put_version(self.bucket, self.key, body, metadata, tags))

        answer: list[str | None] = []
        self.sent[label] = (body, metadata, tags or {})
        with _side(run, destination):
            act = run._change if self.ids else run._create
            act("replicated", self.name, "PutObject", send, content_length=len(body))
        if answer[0] in (None, "null", *self.ids.values()):
            raise ProductError("a write did not get a version of its own")
        self.ids[label] = answer[0]

    def listed(self, *, destination: bool = False) -> str:
        """Labels, the newest first. Files and delete markers are listed apart, so markers come last here."""
        found = _versions(self.run, self.name, destination=destination)
        names = {version: label for label, version in self.ids.items()}
        return ", ".join(names.get(v, "unknown version") for v in found["files"] + found["markers"]) or "nothing"

    def arrives(self, label: str) -> bool:
        """Is this version listed at the destination within the limit? How long it took goes into the evidence."""
        started = time.monotonic()
        there = wait_for(
            lambda: self.ids[label] in _versions(self.run, self.name, destination=True)["files"], COPY_LIMIT_SECONDS)
        self.took("CopyArrived" if there else "CopyNotArrived", started, there)
        return there

    def took(self, what: str, started: float, done: bool = True) -> None:
        self.run._evidence(what, self.name, "SUCCESS" if done else "ERROR", elapsed_ms=round((time.monotonic() - started) * 1000, 3))

    def content(self, label: str) -> bytes | None:
        run = self.run
        with run.on_peer():
            return run._call("GetObjectVersion", self.name, lambda: run.adapter.read_version(self.bucket, self.key, self.ids[label]))["body"]

    def tags(self, label: str) -> dict[str, str]:
        run = self.run
        with run.on_peer():
            return run._call("GetObjectVersionTagging", self.name, lambda: run.adapter.version_tags(self.bucket, self.key, self.ids[label]))


def _wrong(items: list[str], good: str) -> str:
    return " | ".join(items) or good


def _check_arrival(run: RunEngine, where: str, files: list[tuple[_File, str]]) -> list[tuple[_File, str]]:
    """Two checks: late is a failure, but only a copy that the source calls complete and that is not there is lost data."""
    missing = [(file, label) for file, label in files if not file.arrives(label)]
    lost, late = [], []
    for file, label in missing:
        status = _status(run, file.name, file.ids[label])
        # It may have arrived while we asked, so the last word is the destination's.
        if file.ids[label] in _versions(run, file.name, destination=True)["files"]:
            status = "arrived only after the limit"
        late.append(f"{file.label} {label}: {status}")
        if status == "COMPLETED":
            lost.append(f"{file.label} {label}")
    run._assert("completed_copies_are_there", where, "none missing", _wrong(lost, "none missing"), stop=False)
    run._assert("copies_arrive_in_time", where, "all", _wrong(late, "all"), stop=False)
    return [item for item in files if item not in missing]


def _check_contents(run: RunEngine, check: str, where: str, files: list[tuple[_File, str]]) -> None:
    wrong: list[str] = []
    try:
        for file, label in files:
            if file.content(label) != file.sent[label][0]:
                wrong.append(f"{file.label} {label}: other content")
    except Exception:
        if wrong:  # wrong content seen earlier must not get lost with a later connection problem
            run._assert(check, where, "same", _wrong(wrong, "same"), stop=False)
        raise
    run._assert(check, where, "same", _wrong(wrong, "same"), stop=False)


def copy_files(run: RunEngine) -> None:
    bucket = check_setup(run)
    contents = {"small.txt": b"small file\n", "empty.txt": b"", "larger.bin": LARGE}
    files = []
    for name, body in contents.items():
        file = _File(run, bucket, name)
        tags = {"team": "storage", "purpose": "copy test"} if name == "small.txt" else None
        file.put("one", body, tags, color="blue")
        files.append((file, "one"))

    arrived = _check_arrival(run, bucket, files)
    _check_contents(run, "copies_have_the_same_content", bucket, arrived)
    metadata, tags, marks = [], [], []
    for file, label in arrived:
        with run.on_peer():
            found = run._call("HeadObjectVersion", file.name, lambda: run.adapter.version_metadata(file.bucket, file.key, file.ids[label]))
        if found != file.sent[label][1]:
            metadata.append(f"{file.label}: other metadata")
        if file.tags(label) != file.sent[label][2]:
            tags.append(f"{file.label}: other tags")
        if (status := _status(run, file.name, file.ids[label], destination=True)) != "REPLICA":
            marks.append(f"{file.label}: {status}")
    run._assert("copies_have_the_same_metadata", bucket, "same", _wrong(metadata, "same"), stop=False)
    run._assert("copies_have_the_same_tags", bucket, "same", _wrong(tags, "same"), stop=False)
    run._assert("copies_are_marked_as_replicas", bucket, "all", _wrong(marks, "all"), stop=False)

    states: dict[str, str] = {}

    def completed() -> bool:
        states.update({file.label: _status(run, file.name, file.ids[label]) for file, label in files if states.get(file.label) != "COMPLETED"})
        return set(states.values()) == {"COMPLETED"}

    wait_for(completed, COPY_LIMIT_SECONDS)
    run._assert("source_reports_the_copies_as_completed", bucket, "all",
                _wrong([f"{name}: {state}" for name, state in states.items() if state != "COMPLETED"], "all"), stop=False)


def copy_changes(run: RunEngine) -> None:
    bucket = check_setup(run)
    file = _File(run, bucket, "file.txt")

    def becomes(check: str, wanted: str, look: Callable[[], str], *, stop: bool = False) -> None:
        """A state that the destination must reach within the limit."""
        started, seen = time.monotonic(), [""]

        def reached() -> bool:
            seen[0] = look()
            return seen[0] == wanted

        done = wait_for(reached, COPY_LIMIT_SECONDS)
        file.took("ChangeArrived" if done else "ChangeNotArrived", started, done)
        run._assert(check, file.name, wanted, seen[0], stop=stop)

    def at_destination() -> str:
        return file.listed(destination=True)

    for label in ("one", "two", "three"):
        file.put(label, f"content of version {label}\n".encode(), {"state": "first"})
    _check_arrival(run, file.name, [(file, label) for label in file.ids])
    # The rest makes sense only if all versions are there.
    becomes("versions_are_copied_in_order", "three, two, one", at_destination, stop=True)

    run._change("replicated", file.name, "PutObjectVersionTagging",
                lambda: run.adapter.tag_version(bucket, file.key, file.ids["three"], {"state": "second"}))
    becomes("changed_tags_are_copied", "second", lambda: file.tags("three").get("state", "no such tag"))

    run._delete_version(file.name, file.ids["two"], resource_type="replicated")
    becomes("permanent_delete_is_copied", "three, one", at_destination)

    marker = run._delete_version(file.name, resource_type="replicated")
    if not marker["marker"] or not marker["version"]:
        raise ProductError("the delete did not add a delete marker")
    file.ids["delete marker"] = marker["version"]
    becomes("delete_marker_is_copied", "three, one, delete marker", at_destination)
    with run.on_peer():
        answer = run._call("GetObject", file.name, lambda: run.adapter.read_version(bucket, file.key))
    run._assert("copy_is_hidden_too", file.name, 404, answer["status"], stop=False)
    _check_contents(run, "deletes_keep_the_other_copies", file.name, [(file, "one"), (file, "three")])
    run._assert("source_keeps_its_own_versions", file.name, "three, one, delete marker", file.listed(), stop=False)


def one_way_only(run: RunEngine) -> None:
    """A file that must not travel is written first. Only after a later one has travelled, does its absence count."""
    bucket = check_setup(run)
    stays, control = _File(run, bucket, "written-at-destination.txt"), _File(run, bucket, "control.txt")
    stays.put("one", b"written at the destination\n", destination=True)
    control.put("one", b"written at the source\n")
    _check_arrival(run, bucket, [(control, "one")])
    appeared = wait_for(lambda: stays.listed() != "nothing", FURTHER_WAIT_SECONDS)
    run._assert("nothing_is_copied_back", stays.name, "not on the source", "on the source" if appeared else "not on the source", stop=False)
    _check_contents(run, "destination_keeps_its_own_file", stays.name, [(stays, "one")])


# -- cleanup -----------------------------------------------------------------------


def clean_up(run: RunEngine, name: str, settle_seconds: float) -> None:
    """Remove one name from both clusters.

    Deletes travel, and so may copies that are still on their way. So nothing is deleted before every version of the
    source is at the destination. If that does not happen in time, all is left as it is and the result is "unknown".
    """
    records = {side: _record(run, name, side) for side in (False, True)}
    if all(record is None or record["state"] in FINAL for record in records.values()):
        return
    seen = {side: _look(run, name, side) for side in (False, True)}
    for side, observed in seen.items():
        if observed["exists"] and (records[side] is None or not run._ours("replicated", observed)):
            raise OwnershipViolation("remote resource does not carry this run's ownership marker")

    if seen[False]["exists"]:
        if not wait_for(lambda: _all_copied(run, name), COPY_LIMIT_SECONDS):
            with run.on_peer():
                run._mark_unknown(records[True]["resource_id"])
            return
        _delete(run, name, _look(run, name, False), False, also=records[True]["resource_id"])
    # The destination may need a moment to follow. What it still has after that is removed there.
    if not wait_for(lambda: not _any(_versions(run, name, destination=True)), COPY_LIMIT_SECONDS if seen[False]["exists"] else 0):
        left = _look(run, name, True)
        if left["exists"]:  # otherwise it has just gone
            _delete(run, name, left, True)
    for side in (False, True):
        if _any(_versions(run, name, destination=side)):
            raise AdapterError("a version still exists after the delete")
    _conclude(run, name, settle_seconds)


def _any(listed: dict[str, list[str]]) -> bool:
    return bool(listed["files"] or listed["markers"])


def _record(run: RunEngine, name: str, destination: bool) -> dict[str, Any] | None:
    with _side(run, destination):
        return run.registry.records.get(f"{run.cluster['alias']}:replicated:{name}")


def _look(run: RunEngine, name: str, destination: bool) -> dict[str, Any]:
    with _side(run, destination):
        return run._inspect("replicated", name)


def _all_copied(run: RunEngine, name: str) -> bool:
    source, there = _versions(run, name), _versions(run, name, destination=True)
    return (
        set(source["files"]) <= set(there["files"]) and set(source["markers"]) <= set(there["markers"])
        and all(_status(run, name, version) in COPIED for version in source["files"])
    )


def _delete(run: RunEngine, name: str, observed: dict[str, Any], destination: bool, also: str | None = None) -> None:
    """``also``: the record of the other side, which this delete reaches too."""
    resource_id = _record(run, name, destination)["resource_id"]
    with _side(run, destination):
        if also:
            run.registry.set_state(also, "DELETE_INTENT")
        try:
            run._delete_owned(
                "replicated", name, observed, lambda: run.adapter.delete_versions(name, observed["versions"]), cleanup=True)
        except Exception:
            run.registry.set_state(resource_id, "CLEANUP_FAILED")
            raise


def _conclude(run: RunEngine, name: str, settle_seconds: float) -> None:
    """Nothing is left on either side. What each record may claim depends on what could still arrive.

    The buckets stay, so only the settle period can rule out a late write, and one at the source would travel too.
    """
    records = [record for side in (False, True) if (record := _record(run, name, side))]
    waiting = [record["unanswered_change_utc"] for record in records if "unanswered_change_utc" in record]
    # A copy that was only expected is unknown too. That matters only if the write itself had no clear answer.
    if all(record["state"] in UNKNOWN for record in records):
        waiting += [record.get("unknown_since_utc", record["created_at_utc"]) for record in records]
    late = any(run._age_seconds(since) < settle_seconds for since in waiting)
    for record in records:
        state = record["state"]
        if state in FINAL:
            continue
        if state in ("DELETE_INTENT", "CLEANUP_FAILED"):
            new = "DELETE_INTENT" if late else "DELETE_CONFIRMED"
        elif state in UNKNOWN:
            new = "STATE_UNKNOWN" if late else "NOT_CREATED"
        else:  # confirmed once, and this run did not remove it
            new = "MISSING"
        since = {"unknown_since_utc": record.get("unknown_since_utc", record["created_at_utc"])} if new == "STATE_UNKNOWN" else {}
        run.registry.set_state(record["resource_id"], new, **since)
