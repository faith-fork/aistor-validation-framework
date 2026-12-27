"""Differences from AWS that the owner has accepted, so that they do not hold up every release comparison.

Only the owner adds an entry, and only for a result seen on a real cluster and explained. An entry covers one check and
the exact results listed. Anything else still counts, and a check that passed before the upgrade is still a regression.
This file is part of the framework version: after a change, take a new first run.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Known:
    observed: str  # exactly what the check recorded
    meaning: str
    source: str  # MinIO's own documentation
    seen_on: str  # AIStor release
    accepted_on: str


_NAMES = "https://docs.min.io/aistor/reference/aistor-server/extended-name-mode/"
_UPLOADS = "https://docs.min.io/aistor/developers/s3-api-compatibility/"
_SEEN = {"seen_on": "2026-09-19T17:05:25Z", "accepted_on": "2026-12-27"}

KNOWN = {
    ("S3-OBJ-007", "unusual_names_are_accepted"): Known(
        "folder//file.txt: XMinioInvalidObjectName",
        "AIStor refuses a double slash in a file name. MinIO documents that it rejects names that may cause filesystem "
        "conflicts, but does not name the double slash for the default mode.", _NAMES, **_SEEN),
    ("S3-MPU-006", "uploads_are_found_by_start_of_name"): Known(
        "none", "AIStor finds an unfinished upload only by its full file name, as MinIO documents.", _UPLOADS, **_SEEN),
    ("S3-MPU-006", "uploads_of_a_bucket_are_listed"): Known(
        "folder/two.bin, folder/one.bin",
        "AIStor lists all unfinished uploads of a bucket, but not in the order of their names. MinIO does not document the "
        "order.", _UPLOADS, **_SEEN),
    ("S3-MPU-006", "uploads_are_listed_in_pages"): Known(
        "folder/two.bin, folder/one.bin (a page is too long)",
        "AIStor ignores the page size when it lists the unfinished uploads of a bucket. MinIO does not document this.",
        _UPLOADS, **_SEEN),
}


def known(scenario_id: str, check: dict[str, Any]) -> Known | None:
    entry = KNOWN.get((scenario_id, check["name"]))
    return entry if entry and entry.observed == check["observed"] else None


def fails_only_as_known(run: dict[str, Any]) -> bool:
    """Whether a run made every check, cleaned up, and failed in no other way than the accepted ones."""
    failed = run["failed_checks"]
    return (
        run["run_status"] == "COMPLETED" and run["cleanup_outcome"] == "SUCCEEDED"
        and run["observed_test_outcome"] == "FAIL" and run["reason"] == "assertion_failed"
        and run["checks_passed"] + len({check["name"] for check in failed}) == run["checks_planned"]
        and bool(failed) and all(known(run["scenario_id"], check) for check in failed)
    )


def note(scenario_id: str, check: dict[str, Any]) -> str:
    entry = known(scenario_id, check)
    return f"{entry.meaning} Seen on release {entry.seen_on}. Accepted on {entry.accepted_on}. See {entry.source}" if entry else "no"
