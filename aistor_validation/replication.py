"""One-way bucket replication: the steps of its tests, and the cleanup of files that exist on both clusters.

The buckets and the rule are set up by hand and stay (docs/decisions/ADR-0008-fixed-replication-buckets.md).
"Source" is the run's own cluster, "destination" the other one, reached inside ``run.on_peer()``.

Reading or listing a file makes AIStor retry a failed copy. So the steps look at the destination first, and ask the
source for its status only when that is the question.
"""

from __future__ import annotations

import time
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Callable, Iterator

from .errors import AdapterError, AssertionMismatch, ProductError, ResourceNotFound, SetupNotAsApproved
from .outage import OutageNotAsPlanned
from .registry import OwnershipViolation

if TYPE_CHECKING:
    from .engine import RunEngine


COPY_LIMIT_SECONDS = 300.0  # the owner's limit for one file, 2026-12-27
FURTHER_WAIT_SECONDS = 10.0  # before "it did not appear" counts
WATCH_SECONDS = 24 * 3600.0  # how long the longest test waits for a change that nobody asks for
NO_ANSWER_SECONDS = 1800.0  # so long without one good answer ends that wait
LAST_LOOK_SECONDS = 300.0  # if the look at its end fails, it is repeated for so long
OUTAGE_SETTLE_SECONDS = 5.0  # until every server has heard of the interruption
TOLERANCE_SECONDS = 1.0  # for the answer to the look at the limit itself
LARGE = bytes(range(256)) * 400
PARTS = (bytes(range(256)) * 20480, b"small part\n" * 90)  # AWS accepts no part under 5 MiB but the last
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


def watch(run: RunEngine, look: Callable[[], bool], limit: float) -> bool:
    """Like wait_for, but for hours: a request to stop is noticed at once, and a while without good answers ends nothing.

    A restart of the other cluster can bring any kind of error, so all are treated alike.
    """
    started = good = time.monotonic()
    end, pause = started + limit, 0.25
    while True:
        began = time.monotonic()
        try:
            if look():
                return True
            good = time.monotonic()
            if began >= end:
                return False
        except AdapterError:
            now = time.monotonic()
            if now >= good + NO_ANSWER_SECONDS or now >= end + LAST_LOOK_SECONDS:
                raise
        now = time.monotonic()
        until = min(now + pause, end) if now < end else now + pause
        while (left := until - time.monotonic()) > 0:
            run._checkpoint()
            time.sleep(min(left, 1))
        pause = min(pause * 1.5, 10 if now < started + 600 else 60)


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
                {"enabled": True, "all_files": True, "delete_markers": True, "permanent_deletes": True, "other_target": False,
                 "destination": approved["rule_destination"]}]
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
        self.written: dict[str, float] = {}  # just before the request, so that measured times are never too short

    def put(self, label: str, body: bytes, tags: dict[str, str] | None = None, *, destination: bool = False, **labels: str) -> None:
        run = self.run
        metadata = self._note(label, body, tags, labels)
        if not self.ids:
            run._expect_copy(self.name, on_peer=not destination)

        def send() -> None:
            self.written[label] = time.monotonic()
            answer.append(run.adapter.put_version(self.bucket, self.key, body, metadata, tags))

        answer: list[str | None] = []
        with _side(run, destination):
            act = run._change if self.ids else run._create
            act("replicated", self.name, "PutObject", send, content_length=len(body))
        self._keep(label, answer[0])

    def put_in_parts(self, label: str, parts: tuple[bytes, ...], tags: dict[str, str] | None = None, **labels: str) -> None:
        """The first and only version of a file, at the source. Nothing is copied before the upload is completed."""
        run = self.run
        metadata = self._note(label, b"".join(parts), tags, labels)
        # Cleanup finds uploads by listing them. If that is not allowed, stop before there is anything to find.
        if run._call("ListMultipartUploads", self.name, lambda: run.adapter.list_uploads(self.bucket, self.key)):
            raise OwnershipViolation("there is an unfinished upload of this name already")
        upload: list[str] = []
        sent: list[dict[str, Any]] = []
        answer: list[str | None] = []
        run._create("upload", self.name, "CreateMultipartUpload",
                    lambda: upload.append(run.adapter.create_upload(self.bucket, self.key, metadata, tags)))
        for number, part in enumerate(parts, start=1):
            run._change("upload", self.name, "UploadPart",
                        lambda: sent.append(run.adapter.upload_part(self.bucket, self.key, upload[0], number, part)), content_length=len(part))
        run._expect_copy(self.name, on_peer=True)

        def complete() -> None:
            self.written[label] = time.monotonic()
            answer.append(run.adapter.complete_version(self.bucket, self.key, upload[0], sent))

        run._complete_upload(self.name, complete, into="replicated")
        self._keep(label, answer[0])

    def _note(self, label: str, body: bytes, tags: dict[str, str] | None, labels: dict[str, str]) -> dict[str, str]:
        run = self.run
        metadata = {**labels, "stage": label, "test-run-id": run.run_id, "avf-ownership-marker": run.registry.marker}
        self.sent[label] = (body, metadata, tags or {})
        return metadata

    def _keep(self, label: str, version: str | None) -> None:
        if version in (None, "null", *self.ids.values()):
            raise ProductError("a write did not get a version of its own")
        self.ids[label] = version

    def listed(self, *, destination: bool = False) -> str:
        """Labels, the newest first. Files and delete markers are listed apart, so markers come last here."""
        found = _versions(self.run, self.name, destination=destination)
        names = {version: label for label, version in self.ids.items()}
        return ", ".join(names.get(v, "unknown version") for v in found["files"] + found["markers"]) or "nothing"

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


def _wait_for_copies(run: RunEngine, files: list[tuple[_File, str]], seen: dict[tuple[_File, str], float | None]) -> None:
    """Look for all of them in turn, each until its own limit, and once more then. ``seen`` gets how many seconds after
    its write each was first seen, or None. The caller owns it, so that it survives a failed request."""
    waiting, pause = list(files), 0.25
    while waiting:
        for item in list(waiting):
            file, label = item
            began, written = time.monotonic(), file.written[label]
            there = file.ids[label] in _versions(run, file.name, destination=True)["files"]
            if there:
                seen[item] = time.monotonic() - written
            if there or began >= written + COPY_LIMIT_SECONDS:
                seen.setdefault(item, None)
                file.took("CopyArrived" if there else "CopyNotArrived", written, there)
                waiting.remove(item)
        if waiting:
            left = min(file.written[label] for file, label in waiting) + COPY_LIMIT_SECONDS - time.monotonic()
            time.sleep(max(0.0, min(pause, left)))
            pause = min(pause * 1.5, 10)


@contextmanager
def _kept(run: RunEngine, where: str, good: str, **found: list[str]) -> Iterator[None]:
    """What was already seen to be wrong must not get lost with a later connection problem. ``found``: check and list."""
    try:
        yield
    except Exception:
        for check, wrong in found.items():
            _compared(run, check, where, good, wrong, False)
        raise


def _check_arrival(run: RunEngine, where: str, files: list[tuple[_File, str]]) -> list[tuple[_File, str]]:
    """The copies that are there, late ones too. Late is a failure, but only a copy that the source calls complete and
    that is not there is lost data. A copy counts only with its mark: without it, the answer could be the source's."""
    seen: dict[tuple[_File, str], float | None] = {}
    lost, late, there = [], [], []
    with _kept(run, where, "none missing", completed_copies_are_there=lost), _kept(run, where, "all", copies_arrive_in_time=late):
        try:
            _wait_for_copies(run, files, seen)
        except Exception:
            late += [f"{file.label} {label}: not in time" for (file, label), after in seen.items() if after is None or _too_late(after)]
            raise
        for item in files:
            file, label = item
            after = seen[item]
            if after is not None:
                there.append(item)
                if _too_late(after):
                    late.append(f"{file.label} {label}: first seen after {after:.1f} seconds")
                continue
            late.append(f"{file.label} {label}: not in time")  # whatever the next answers are
            status = _status(run, file.name, file.ids[label])
            # It may have arrived while we asked, so the last word is the destination's.
            if file.ids[label] in _versions(run, file.name, destination=True)["files"]:
                there.append(item)
                status = "arrived only after the limit"
            elif status == "COMPLETED":
                lost.append(f"{file.label} {label}")
            late[-1] = f"{file.label} {label}: {status}"
    run._assert("completed_copies_are_there", where, "none missing", _wrong(lost, "none missing"), stop=False)
    run._assert("copies_arrive_in_time", where, "all", _wrong(late, "all"), stop=False)
    _check_marks(run, where, there, complete=len(there) == len(files))
    return there


def _check_marks(run: RunEngine, where: str, there: list[tuple[_File, str]], *, complete: bool) -> None:
    marks: list[str] = []
    with _kept(run, where, "all", copies_are_marked_as_replicas=marks):
        for file, label in there:
            if (status := _status(run, file.name, file.ids[label], destination=True)) != "REPLICA":
                marks.append(f"{file.label} {label}: {status}")
    _compared(run, "copies_are_marked_as_replicas", where, "all", marks, complete)


def _too_late(seconds: float) -> bool:
    """The answer to a look that began at the limit itself still counts, but only for a moment."""
    return seconds > COPY_LIMIT_SECONDS + TOLERANCE_SECONDS


def _compared(run: RunEngine, check: str, where: str, good: str, wrong: list[str], complete: bool) -> None:
    """If a copy is missing, the others cannot make a check pass. It is then left out, not failed: late is not lost."""
    if wrong or complete:
        run._assert(check, where, good, _wrong(wrong, good), stop=False)


def _check_contents(run: RunEngine, check: str, where: str, files: list[tuple[_File, str]], *, complete: bool = True) -> None:
    wrong: list[str] = []
    with _kept(run, where, "same", **{check: wrong}):
        for file, label in files:
            if file.content(label) != file.sent[label][0]:
                wrong.append(f"{file.label} {label}: other content")
    _compared(run, check, where, "same", wrong, complete)


def _check_completed(run: RunEngine, where: str, files: list[tuple[_File, str]], *, stop: bool = False) -> None:
    states: dict[tuple[_File, str], str] = {}

    def completed() -> bool:
        states.update({item: _status(run, item[0].name, item[0].ids[item[1]]) for item in files if states.get(item) != "COMPLETED"})
        return set(states.values()) == {"COMPLETED"}

    wait_for(completed, COPY_LIMIT_SECONDS)
    run._assert("source_reports_the_copies_as_completed", where, "all",
                _wrong([f"{file.label} {label}: {state}" for (file, label), state in states.items() if state != "COMPLETED"], "all"), stop=stop)


def copy_files(run: RunEngine) -> None:
    bucket = check_setup(run)
    contents = {"small.txt": b"small file\n", "empty.txt": b"", "larger.bin": LARGE}
    files = []
    for name, body in contents.items():
        file = _File(run, bucket, name)
        tags = {"team": "storage", "purpose": "copy test"} if name == "small.txt" else None
        file.put("one", body, tags, color="blue")
        files.append((file, "one"))
    _check_copies(run, bucket, files)


def copy_upload(run: RunEngine) -> None:
    bucket = check_setup(run)
    file = _File(run, bucket, "in-parts.bin")
    file.put_in_parts("one", PARTS, {"team": "storage", "purpose": "copy test"}, color="blue")
    _check_copies(run, bucket, [(file, "one")])


def _check_copies(run: RunEngine, bucket: str, files: list[tuple[_File, str]]) -> None:
    arrived = _check_arrival(run, bucket, files)
    _compare_copies(run, bucket, files, arrived)
    if len(arrived) != len(files):
        raise AssertionMismatch("copies_arrive_in_time")


def _compare_copies(run: RunEngine, bucket: str, files: list[tuple[_File, str]], arrived: list[tuple[_File, str]]) -> None:
    complete = len(arrived) == len(files)
    _check_contents(run, "copies_have_the_same_content", bucket, arrived, complete=complete)
    metadata, tags = [], []
    with _kept(run, bucket, "same", copies_have_the_same_metadata=metadata, copies_have_the_same_tags=tags):
        for file, label in arrived:
            with run.on_peer():
                found = run._call("HeadObjectVersion", file.name, lambda: run.adapter.version_metadata(file.bucket, file.key, file.ids[label]))
            if found != file.sent[label][1]:
                metadata.append(f"{file.label}: other metadata")
            if file.tags(label) != file.sent[label][2]:
                tags.append(f"{file.label}: other tags")
    _compared(run, "copies_have_the_same_metadata", bucket, "same", metadata, complete)
    _compared(run, "copies_have_the_same_tags", bucket, "same", tags, complete)
    _check_completed(run, bucket, files)


def copy_changes(run: RunEngine) -> None:
    bucket = check_setup(run)
    file = _File(run, bucket, "file.txt")

    def becomes(check: str, wanted: str, look: Callable[[], str], started: float, *, stop: bool = False) -> None:
        """A state that the destination must reach within the limit, which starts just before the change."""
        seen = [""]

        def reached() -> bool:
            seen[0] = look()
            return seen[0] == wanted

        done = wait_for(reached, started + COPY_LIMIT_SECONDS - time.monotonic())
        after = time.monotonic() - started
        file.took("ChangeArrived" if done else "ChangeNotArrived", started, done)
        if done and _too_late(after):
            seen[0] += f" (first seen after {after:.1f} seconds)"
        run._assert(check, file.name, wanted, seen[0], stop=stop)

    def at_destination() -> str:
        return file.listed(destination=True)

    for label in ("one", "two", "three"):
        file.put(label, f"content of version {label}\n".encode(), {"state": "first"})
    _check_arrival(run, file.name, [(file, label) for label in file.ids])
    # The rest makes sense only if all versions are there. Whether they came in time was just checked.
    becomes("versions_are_copied_in_order", "three, two, one", at_destination, time.monotonic(), stop=True)

    started = time.monotonic()
    run._change("replicated", file.name, "PutObjectVersionTagging",
                lambda: run.adapter.tag_version(bucket, file.key, file.ids["three"], {"state": "second"}))
    becomes("changed_tags_are_copied", "second", lambda: file.tags("three").get("state", "no such tag"), started)

    # Deletes travel. So the source must be done with the copies before the first one.
    _check_completed(run, file.name, [(file, label) for label in file.ids], stop=True)
    started = time.monotonic()
    run._delete_version(file.name, file.ids["two"], resource_type="replicated")
    becomes("permanent_delete_is_copied", "three, one", at_destination, started)
    # The source may go on listing it until its delete was copied, without answering for it. The next delete looks at each
    # version, so it must wait. The time starts here, or a slow second cluster would be blamed on the source as well.
    becomes("source_finishes_the_permanent_delete", "three, one", file.listed, time.monotonic(), stop=True)

    started = time.monotonic()
    marker = run._delete_version(file.name, resource_type="replicated")
    if not marker["marker"] or not marker["version"]:
        raise ProductError("the delete did not add a delete marker")
    file.ids["delete marker"] = marker["version"]
    becomes("delete_marker_is_copied", "three, one, delete marker", at_destination, started)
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
    complete = bool(_check_arrival(run, bucket, [(control, "one")]))
    appeared = wait_for(lambda: stays.listed() != "nothing", FURTHER_WAIT_SECONDS)
    _compared(run, "nothing_is_copied_back", stays.name, "not on the source", ["on the source"] if appeared else [], complete)
    _check_contents(run, "destination_keeps_its_own_file", stays.name, [(stays, "one")])
    if not complete:
        raise AssertionMismatch("copies_arrive_in_time")


# -- an interrupted replication ------------------------------------------------------


@dataclass
class _Change:
    """One change made during the outage: how the destination looks to us before and after it has arrived."""

    check: str
    label: str
    look: Callable[[], str]
    before: str
    after: str
    seen: str = "not looked at"
    missing_after: float | None = None  # seconds since the end of the outage: when it was last found missing,
    seen_after: float | None = None  # and when it was first found
    asked: bool = False  # the source had been asked about the files by then

    def arrived(self, started: float, asked: bool) -> bool:
        if self.seen != self.after:  # _look_once_more notices if it goes back
            began = time.monotonic()
            self.seen = self.look()
            if self.seen == self.after:
                self.seen_after, self.asked = round(time.monotonic() - started, 1), asked
            else:
                self.missing_after = round(began - started, 1)
        return self.seen == self.after


@contextmanager
def _outage(run: RunEngine) -> Iterator[None]:
    """However the block ends, the end of the interruption is asked for. What went wrong first stays the result."""
    try:
        run.outage.begin()
        run._evidence("OutageStarted", "replication", "SUCCESS")
        time.sleep(OUTAGE_SETTLE_SECONDS)
        yield
    except BaseException as exc:
        with suppress(OutageNotAsPlanned):
            run.outage.end(wait=isinstance(exc, Exception))  # an interrupted run stops at once
        raise
    run.outage.end()
    run._evidence("OutageEnded", "replication", "SUCCESS")


def _copied_first(run: RunEngine, where: str, files: list[tuple[_File, str]]) -> None:
    seen: dict[tuple[_File, str], float | None] = {}
    _wait_for_copies(run, files, seen)
    missing = [f"{file.label} {label}" for (file, label), after in seen.items() if after is None]
    if not missing and not wait_for(lambda: all(_status(run, f.name, f.ids[label]) == "COMPLETED" for f, label in files), COPY_LIMIT_SECONDS):
        missing.append("the source does not call every copy complete")
    run._assert("replication_works_before_the_outage", where, "yes", _wrong(missing, "yes"))
    if max(after for after in seen.values() if after is not None) > FURTHER_WAIT_SECONDS / 3:
        raise OutageNotAsPlanned("copies are so slow now that their absence during the interruption would prove nothing")


def _nothing_gets_through(changes: list[_Change]) -> None:
    """Otherwise the test would prove nothing. The source is not asked, because that would make it try again."""
    if wait_for(lambda: any(change.look() != change.before for change in changes), FURTHER_WAIT_SECONDS):
        raise OutageNotAsPlanned("a change was copied during the interruption")


def _only_called_complete(run: RunEngine, file: _File, label: str) -> bool:
    """The destination is asked last, because the copy may arrive between the two questions."""
    return (_status(run, file.name, file.ids[label]) == "COMPLETED"
            and file.ids[label] not in _versions(run, file.name, destination=True)["files"])


def _recover(run: RunEngine, where: str, changes: list[_Change], files: list[tuple[_File, str]],
             wait: Callable[[Callable[[], bool]], bool] | None = None) -> None:
    """First only watch the destination. Then ask the source too, as a client would, which makes AIStor try again."""
    started = time.monotonic()

    def note() -> None:
        run._persist_state(replication_arrivals=[
            {"change": c.label, "missing_after_seconds": c.missing_after, "seen_after_seconds": c.seen_after, "asked": c.asked} for c in changes
        ])

    def arrived(asked: bool = False) -> bool:
        try:
            return all([change.arrived(started, asked) for change in changes])  # a list, so that each is looked at
        finally:
            note()  # every time, because the run may be killed long before the end

    def asked_and_arrived() -> bool:
        for name in {file.name for file, _ in files}:
            _versions(run, name)
        for file, label in files:
            _status(run, file.name, file.ids[label])
        return arrived(asked=True)

    lost: list[str] = []
    alone = wait(arrived) if wait else wait_for(arrived, COPY_LIMIT_SECONDS)
    recovery = "BY_ITSELF" if alone else "INCOMPLETE"
    run._evidence("RecoveredByItself", where, "SUCCESS" if recovery == "BY_ITSELF" else "ERROR",
                  elapsed_ms=round((time.monotonic() - started) * 1000, 3))
    run._persist_state(replication_recovery=recovery)
    if recovery == "INCOMPLETE":
        if wait_for(asked_and_arrived, COPY_LIMIT_SECONDS):
            run._persist_state(replication_recovery="AFTER_ASKING")
        else:
            lost += [f"{file.label} {label}" for file, label in files if _only_called_complete(run, file, label)]
    run._assert("completed_copies_are_there", where, "none missing", _wrong(lost, "none missing"), stop=False)


def write_during_outage(run: RunEngine) -> None:
    bucket = check_setup(run)
    old, new, large = (_File(run, bucket, name) for name in ("before.txt", "during.txt", "larger.bin"))
    old.put("one", b"written before the outage\n", color="blue")
    _copied_first(run, bucket, [(old, "one")])
    with _outage(run):
        old.put("two", b"overwritten during the outage\n", {"team": "storage"}, color="red")
        new.put("one", b"written during the outage\n", {"purpose": "outage test"}, color="green")
        large.put("one", LARGE)
        files = [(old, "two"), (new, "one"), (large, "one")]
        changes = [
            _Change("", file.label, partial(file.listed, destination=True), before, after)
            for file, before, after in ((old, "one", "two, one"), (new, "nothing", "one"), (large, "nothing", "one"))
        ]
        _nothing_gets_through(changes)
        _check_contents(run, "earlier_copies_stay_readable", bucket, [(old, "one")])
    _recover(run, bucket, changes, files)
    _all_arrived(run, bucket, changes, files)


def _all_arrived(run: RunEngine, bucket: str, changes: list[_Change], files: list[tuple[_File, str]]) -> None:
    _compare_with_marks(run, bucket, files, [item for item, change in zip(files, changes, strict=True) if change.seen == change.after])
    _look_once_more(changes)
    missing = [f"{change.label}: {change.seen}" for change in changes if change.seen != change.after]
    run._assert("changes_arrive_after_the_outage", bucket, "all", _wrong(missing, "all"))


def wait_without_asking(run: RunEngine) -> None:
    """How long does a change wait if nobody asks the source for it? In earlier runs the first one waited longest."""
    bucket = check_setup(run)
    before = _File(run, bucket, "before.txt")
    before.put("one", b"written before the outage\n")
    _copied_first(run, bucket, [(before, "one")])
    with _outage(run):
        files = [(_File(run, bucket, f"change-{number}.txt"), "one") for number in range(1, 7)]
        for file, label in files:
            file.put(label, f"{file.label}, written during the outage\n".encode())
        changes = [_Change("", file.label, partial(file.listed, destination=True), "nothing", "one") for file, _ in files]
        _nothing_gets_through(changes)
    _recover(run, bucket, changes, files, lambda look: watch(run, look, WATCH_SECONDS))
    _all_arrived(run, bucket, changes, files)


def _compare_with_marks(run: RunEngine, bucket: str, files: list[tuple[_File, str]], arrived: list[tuple[_File, str]]) -> None:
    _check_marks(run, bucket, arrived, complete=len(arrived) == len(files))
    _compare_copies(run, bucket, files, arrived)


def _look_once_more(changes: list[_Change]) -> None:
    """What had arrived must still be so. What was too late stays too late."""
    for change in changes:
        if change.seen == change.after:
            change.seen = change.look()


def change_during_outage(run: RunEngine) -> None:
    bucket = check_setup(run)
    shorter, hidden, tagged, new = (_File(run, bucket, name) for name in ("versions.txt", "deleted.txt", "tagged.txt", "during.txt"))
    for file, label in (first := [(shorter, "one"), (shorter, "two"), (hidden, "one"), (tagged, "one")]):
        file.put(label, f"{file.label} {label}\n".encode(), {"state": "first"})
    _copied_first(run, bucket, first)
    with _outage(run):
        new.put("one", b"written during the outage\n", {"purpose": "outage test"}, color="green")
        run._change("replicated", tagged.name, "PutObjectVersionTagging",
                    lambda: run.adapter.tag_version(bucket, tagged.key, tagged.ids["one"], {"state": "second"}))
        run._delete_version(shorter.name, shorter.ids["one"], resource_type="replicated")
        marker = run._delete_version(hidden.name, resource_type="replicated")
        if not marker["marker"] or not marker["version"]:
            raise ProductError("the delete did not add a delete marker")
        hidden.ids["delete marker"] = marker["version"]
        changes = [
            _Change("new_file_is_copied", new.label, partial(new.listed, destination=True), "nothing", "one"),
            _Change("changed_tags_are_copied", tagged.label, lambda: tagged.tags("one").get("state", "no such tag"), "first", "second"),
            _Change("permanent_delete_is_copied", shorter.label, partial(shorter.listed, destination=True), "two, one", "two"),
            _Change("delete_marker_is_copied", hidden.label, partial(hidden.listed, destination=True), "one", "one, delete marker"),
        ]
        _nothing_gets_through(changes)
    _recover(run, bucket, changes, [(new, "one"), (tagged, "one"), (shorter, "two"), (hidden, "one")])
    _compare_with_marks(run, bucket, [(new, "one")], [(new, "one")] if changes[0].seen == changes[0].after else [])
    _check_contents(run, "deletes_keep_the_other_copies", bucket, [(shorter, "two"), (hidden, "one"), (tagged, "one")])
    # The source may list the deleted version until its delete was copied.
    wanted = "two; one, delete marker"
    seen = [""]

    def as_wanted() -> bool:
        seen[0] = f"{shorter.listed()}; {hidden.listed()}"
        return seen[0] == wanted

    wait_for(as_wanted, COPY_LIMIT_SECONDS)
    run._assert("source_lists_its_own_changes", bucket, wanted, seen[0], stop=False)
    _look_once_more(changes)
    for change in changes:
        run._assert(change.check, bucket, change.after, change.seen, stop=False)
    if any(change.seen != change.after for change in changes):
        raise AssertionMismatch("a change did not arrive")


# -- cleanup -----------------------------------------------------------------------


def clean_up(run: RunEngine, name: str, settle_seconds: float) -> None:
    """Remove one name from both clusters.

    Deletes travel, and so may copies that are still on their way. So nothing is deleted before every version of the
    source is at the destination. If that does not happen in time, all is left as it is and the result is "unknown".
    """
    records = {side: _record(run, name, side) for side in (False, True)}
    if all(record is None or record["state"] in FINAL for record in records.values()):
        return
    _abort_upload(run, name, settle_seconds)
    seen = {False: _look_when_settled(run, name), True: _look(run, name, True)}
    for side, observed in seen.items():
        if observed["exists"] and (records[side] is None or not run._ours("replicated", observed)):
            raise OwnershipViolation("remote resource does not carry this run's ownership marker")

    if seen[False]["exists"]:
        observed = seen[False]
        unclear: list[ProductError] = []

        def ready() -> bool:
            """The look that the delete relies on must show nothing but what was just found to be copied."""
            nonlocal observed
            unclear.clear()
            try:
                if (copied := _all_copied(run, name)) is None:
                    return False
                observed = _look(run, name, False)
            except ProductError as exc:  # see _look_when_settled
                unclear.append(exc)
                return False
            # Someone else's version is never copied for us; _delete refuses it.
            return set(observed["versions"]) <= copied or not run._ours("replicated", observed)

        if not wait_for(ready, COPY_LIMIT_SECONDS):
            if unclear:
                raise unclear[0]
            with run.on_peer():
                run._mark_unknown(records[True]["resource_id"])
            return
        if observed["exists"]:  # otherwise someone else removed it while we waited
            _delete(run, name, observed, False, also=records[True]["resource_id"])
    # The destination may need a moment to follow. What it still has after that is removed there.
    if not wait_for(lambda: not _any(_versions(run, name, destination=True)), COPY_LIMIT_SECONDS if seen[False]["exists"] else 0):
        _refuse_while_receiving(run, name)
        left = _look(run, name, True)
        # After that look: if the source still has a version, or has it again, its copy must stay. Without it, no later
        # reconcile could tell whether all copies have arrived.
        if _any(_versions(run, name)):
            raise AdapterError("the source still has a version, so the copies are kept")
        if left["exists"]:  # otherwise it has just gone
            _delete(run, name, left, True)
    # So may the source: it can go on listing a version until its delete was copied.
    for side in (False, True):
        if not wait_for(lambda: not _any(_versions(run, name, destination=side)), COPY_LIMIT_SECONDS if seen[side]["exists"] else 0):
            raise AdapterError("a version still exists after the delete")
    _refuse_while_receiving(run, name)
    _conclude(run, name, settle_seconds)


def _look_when_settled(run: RunEngine, name: str) -> dict[str, Any]:
    """While a permanent delete is being copied, the source may list the version and yet not answer for it."""
    found: list[dict[str, Any]] = []
    wrong: list[ProductError] = []

    def settled() -> bool:
        wrong.clear()
        try:
            found.append(_look(run, name, False))
        except ProductError as exc:
            wrong.append(exc)
        return bool(found)

    if not wait_for(settled, COPY_LIMIT_SECONDS):
        raise wrong[0]
    return found[0]


def _upload(run: RunEngine, name: str) -> dict[str, Any] | None:
    return run.registry.records.get(f"{run.cluster['alias']}:upload:{name}")


def _abort_upload(run: RunEngine, name: str, settle_seconds: float) -> None:
    """First of all: an upload that is still open could become a new version, and that one would be copied."""
    record = _upload(run, name)
    if record and record["state"] not in FINAL and run._inspect("upload", name)["exists"]:
        run._cleanup_resource(record, settle_seconds)


def _receiving(run: RunEngine, name: str) -> bool:
    """Is a copy still being sent in parts? Only for files that were uploaded in parts themselves."""
    return bool(_upload(run, name)) and _look(run, name, True, "upload")["exists"]


def _refuse_while_receiving(run: RunEngine, name: str) -> None:
    if _receiving(run, name):
        raise AdapterError("the second cluster still has an unfinished upload of the copy")


def _any(listed: dict[str, list[str]]) -> bool:
    return bool(listed["files"] or listed["markers"])


def _record(run: RunEngine, name: str, destination: bool) -> dict[str, Any] | None:
    with _side(run, destination):
        return run.registry.records.get(f"{run.cluster['alias']}:replicated:{name}")


def _look(run: RunEngine, name: str, destination: bool, resource_type: str = "replicated") -> dict[str, Any]:
    with _side(run, destination):
        return run._inspect(resource_type, name)


def _all_copied(run: RunEngine, name: str) -> set[str] | None:
    """The versions of the source, if every one of them has been copied."""
    if _receiving(run, name):
        return None
    source, there = _versions(run, name), _versions(run, name, destination=True)
    copied = (
        set(source["files"]) <= set(there["files"]) and set(source["markers"]) <= set(there["markers"])
        and all(_status(run, name, version) in COPIED for version in source["files"])
    )
    return {*source["files"], *source["markers"]} if copied else None


def _delete(run: RunEngine, name: str, observed: dict[str, Any], destination: bool, also: str | None = None) -> None:
    """``also``: the record of the other side, which this delete reaches too."""
    if not run._ours("replicated", observed):  # before any state says that a delete was sent
        raise OwnershipViolation("remote resource does not carry this run's ownership marker")
    resource_id = _record(run, name, destination)["resource_id"]
    before = {each: run.registry.records[each]["state"] for each in (resource_id, also) if each}
    done: list[str] = []

    def delete_each() -> None:
        for version in observed["versions"]:
            run.adapter.delete_versions(name, [version])
            done.append(version)

    with _side(run, destination):
        if also:
            run.registry.set_state(also, "DELETE_INTENT")
        try:
            run._delete_owned("replicated", name, observed, delete_each, cleanup=True)
        except Exception as exc:
            if not done and isinstance(exc, AdapterError) and exc.had_no_effect:
                for each, state in before.items():  # never sent, or refused: if the file goes now, it was not us
                    run.registry.set_state(each, state)
            else:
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
