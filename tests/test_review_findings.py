"""One test per defect found by the hostile review of 6ec759e, plus checks that no test covered."""

import copy
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from aistor_validation import atomicio, runner
from aistor_validation.atomicio import content_sha256
from aistor_validation.config import ProfileError, validate_profile
from aistor_validation.engine import RunConflict
from aistor_validation.errors import ResourceAlreadyExists
from aistor_validation.evidence import EvidenceError, sanitize
from aistor_validation.package import PackageError, file_sha256, verify_package
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.registry import OwnershipViolation
from aistor_validation.reporting import is_clean_pass
from tests.test_fake_execution import (
    PROFILE, RUN_ID, TemporaryDirectoryTestCase, fake, new_engine, read_json, states,
)


class ConflictTests(TemporaryDirectoryTestCase):
    """H1: a conflict may be our own create whose first answer was lost."""

    def conflict(self, stored):
        adapter = fake()

        def create(name):
            adapter.buckets[name] = engine.registry.marker if stored == "ours" else stored
            raise ResourceAlreadyExists("conflict")

        engine = new_engine(self.dir, adapter)
        with patch.object(adapter, "create_bucket", create):
            result = engine.run()
        return adapter, engine, result

    def test_our_own_bucket_is_cleaned(self):
        adapter, engine, result = self.conflict("ours")
        self.assertEqual((result["reason"], result["cleanup_outcome"]), ("resource_name_conflict", "SUCCEEDED"))
        self.assertEqual((adapter.buckets, states(engine)["bucket"]), ({}, "DELETE_CONFIRMED"))

    def test_foreign_bucket_is_left_alone(self):
        adapter, engine, result = self.conflict("someone-else")
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("NOT_REQUIRED", "NOT_OWNED"))
        self.assertEqual(len(adapter.buckets), 1)

    def test_unmarked_bucket_is_left_alone_and_reported(self):
        adapter, engine, result = self.conflict(None)
        self.assertEqual((result["cleanup_outcome"], states(engine)["bucket"]), ("UNKNOWN", "STATE_UNKNOWN"))
        self.assertEqual(len(adapter.buckets), 1)
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(0)[0], "UNKNOWN")


class DamagedRunTests(TemporaryDirectoryTestCase):
    """H2 and D2: reconcile must never turn damaged or missing evidence into a clean pass."""

    def uncleaned(self, **faults):
        adapter = fake(product_error={"DeleteBucket"}, **faults)
        engine = new_engine(self.dir, adapter)
        engine.run()
        adapter.faults.product_error.clear()
        self.assertEqual(engine.state["cleanup_outcome"], "FAILED")
        return adapter, engine.output_dir

    def reconcile(self, adapter):
        outcome, _ = new_engine(self.dir, adapter).reconcile_and_cleanup()
        report = read_json(self.dir / RUN_ID / "run.json")
        verify_package(self.dir / RUN_ID, file_sha256(self.dir / RUN_ID / "manifest.json"))
        return outcome, report["clean_pass"], report["run"]["evidence_status"]

    def test_intact_run_can_still_become_clean(self):
        adapter, _ = self.uncleaned()
        self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", True, "COMPLETE"))

    def test_damaged_files_still_allow_cleanup_but_never_a_clean_pass(self):
        def truncate(directory):
            document = read_json(directory / "evidence.json")
            document["records"] = document["records"][:1]
            (directory / "evidence.json").write_text(json.dumps(document), encoding="utf-8")

        changes = {
            "evidence missing": lambda d: (d / "evidence.json").unlink(),
            "evidence cut": truncate,
            "evidence unreadable": lambda d: (d / "evidence.json").write_text("{", encoding="utf-8"),
            "report edited": lambda d: (d / "report.html").write_text("edited", encoding="utf-8"),
            "extra file": lambda d: (d / "extra.txt").write_text("x", encoding="utf-8"),
            "manifest and evidence missing": lambda d: [(d / n).unlink() for n in ("manifest.json", "evidence.json")],
            "manifest missing, evidence cut": lambda d: ((d / "manifest.json").unlink(), truncate(d)),
            "only recovery files kept": lambda d: [
                (d / n).unlink() for n in ("manifest.json", "evidence.json", "run.json", "report.html")],
        }
        root = self.dir
        for label, change in changes.items():
            with self.subTest(label=label):
                self.dir = root / label.replace(" ", "-").replace(",", "")
                adapter, directory = self.uncleaned()
                change(directory)
                self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", False, "INCOMPLETE"))
                self.assertEqual(adapter.buckets, {})

    def test_damaged_evidence_is_kept_for_inspection(self):
        adapter, directory = self.uncleaned()
        (directory / "evidence.json").write_text("{damaged", encoding="utf-8")
        self.reconcile(adapter)
        self.assertEqual((directory / "damaged-evidence-1.json").read_text(encoding="utf-8"), "{damaged")

    def test_incomplete_evidence_stays_incomplete(self):
        adapter, directory = self.uncleaned()
        (directory / "evidence.json").unlink()
        adapter.faults.product_error.add("DeleteBucket")
        self.assertEqual(self.reconcile(adapter), ("FAILED", False, "INCOMPLETE"))
        adapter.faults.product_error.clear()
        self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", False, "INCOMPLETE"))

    def test_edited_state_is_refused_before_anything_changes(self):
        adapter, directory = self.uncleaned(corrupt={"body"})
        original = (directory / "run-state.json").read_text(encoding="utf-8")
        for key, value in (("observed_test_outcome", "PASS"), ("reason", None), ("run_status", "COMPLETED "), ("stage", "RUNNING")):
            with self.subTest(key=key):
                document = json.loads(original)
                document[key] = value
                if value is None:
                    del document[key]
                (directory / "run-state.json").write_text(json.dumps(document), encoding="utf-8")
                before = {p.name: p.read_bytes() for p in directory.iterdir()}
                with self.assertRaises(RunConflict):
                    new_engine(self.dir, adapter).reconcile_and_cleanup()
                self.assertEqual({p.name: p.read_bytes() for p in directory.iterdir()}, before)
        (directory / "run-state.json").write_text(original, encoding="utf-8")
        self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", False, "COMPLETE"))  # it really failed

    def test_inconsistent_state_is_refused_even_with_a_valid_digest(self):
        adapter, directory = self.uncleaned()
        document = read_json(directory / "run-state.json")
        document.pop("content_sha256")
        document["run_status"] = None  # but its stage is COMPLETED
        (directory / "run-state.json").write_text(
            json.dumps({**document, "content_sha256": content_sha256(document)}), encoding="utf-8")
        with self.assertRaises(RunConflict):
            new_engine(self.dir, adapter).reconcile_and_cleanup()

    def test_settled_run_without_a_manifest_is_rebuilt_not_blessed(self):
        adapter = fake()
        engine = new_engine(self.dir, adapter)
        engine.run()
        (engine.output_dir / "manifest.json").unlink()
        (engine.output_dir / "report.html").write_text("edited", encoding="utf-8")
        self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", True, "COMPLETE"))
        self.assertNotIn("edited", (engine.output_dir / "report.html").read_text(encoding="utf-8"))
        for name in ("manifest.json", "evidence.json"):
            (engine.output_dir / name).unlink()
        self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", False, "INCOMPLETE"))

    def test_crash_while_retiring_the_manifest_is_not_damage(self):
        adapter, _ = self.uncleaned()
        with patch("aistor_validation.engine.durable_unlink", side_effect=SimulatedInterruption):
            with self.assertRaises(SimulatedInterruption):
                new_engine(self.dir, adapter).reconcile_and_cleanup()
        self.assertEqual(self.reconcile(adapter), ("SUCCEEDED", True, "COMPLETE"))

    def test_clean_pass_needs_every_assertion(self):
        run = {"run_status": "COMPLETED", "observed_test_outcome": "PASS", "cleanup_outcome": "SUCCEEDED",
               "evidence_status": "COMPLETE", "assertions": [{"passed": True}, {"passed": True}]}
        self.assertTrue(is_clean_pass(run))
        for assertions in ([], [{"passed": True}, {"passed": False}]):
            self.assertFalse(is_clean_pass({**run, "assertions": assertions}))

    def test_evidence_of_another_run_is_refused(self):
        engine = new_engine(self.dir)
        engine.run()
        other = new_engine(self.dir, run_id="other")
        other.evidence.path = engine.evidence.path
        with self.assertRaises(EvidenceError):
            other.evidence.load()


class DeletionTests(TemporaryDirectoryTestCase):
    """M1 and L1."""

    def test_scenario_never_deletes_an_object_with_another_marker(self):
        for moment in ("stored wrong", "replaced after head"):
            with self.subTest(moment=moment), tempfile.TemporaryDirectory() as directory:
                adapter = fake()
                original = {"put": adapter.put_object, "head": adapter.head_object}

                def put(bucket, key, body, metadata):
                    original["put"](bucket, key, body, {**metadata, "avf-ownership-marker": "WRONG"})

                def head(bucket, key):
                    answer = original["head"](bucket, key)
                    adapter.objects[(bucket, key)] = (b"theirs", {"avf-ownership-marker": "WRONG"})
                    return answer

                replaced = ("put_object", put) if moment == "stored wrong" else ("head_object", head)
                with patch.object(adapter, *replaced):
                    result = new_engine(directory, adapter).run()
                self.assertNotEqual(result["observed_test_outcome"], "PASS")
                self.assertEqual(result["cleanup_outcome"], "FAILED")
                self.assertEqual(len(adapter.objects), 1)
                self.assertNotIn("DeleteObject", adapter.operations)

    def test_missing_resource_that_reappears_is_cleaned(self):
        adapter = fake()
        original = adapter.inspect_resource
        with patch.object(adapter, "inspect_resource", lambda kind, name:
                          {"exists": False, "ownership_marker": None} if kind == "bucket" else original(kind, name)):
            engine = new_engine(self.dir, adapter)
            self.assertEqual(engine.run()["cleanup_outcome"], "UNKNOWN")
            again = new_engine(self.dir, adapter)  # still absent: nobody proved that we deleted it
            self.assertEqual(again.reconcile_and_cleanup(), ("UNKNOWN", []))
        self.assertEqual(states(again)["bucket"], "MISSING")
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.assertEqual(adapter.buckets, {})

    def test_registry_refuses_another_cluster(self):
        engine = new_engine(self.dir)
        engine.run()
        record = engine.registry.ordered_records()[0]
        with self.assertRaises(OwnershipViolation):
            engine.registry.assert_owned(cluster_alias=record["cluster_alias"], cluster_identity="another",
                                         resource_type=record["resource_type"], name=record["name"])

    def test_a_skipped_assertion_is_not_a_pass(self):
        engine = new_engine(self.dir)
        original = engine._assert
        with patch.object(engine, "_assert", lambda name, *rest: name.startswith("head_") or original(name, *rest)):
            result = engine.run()
        self.assertEqual((result["observed_test_outcome"], result["reason"]), ("ERROR", "required_assertions_incomplete"))


class ExportTests(TemporaryDirectoryTestCase):
    """M2, L5 and untested package checks."""

    def setUp(self):
        super().setUp()
        self.runs, self.away = self.dir / "runs", self.dir / "away"
        self.engine = new_engine(self.runs)
        self.engine.run()
        self.digest = file_sha256(self.engine.output_dir / "manifest.json")

    def test_export_never_writes_into_run_directories(self):
        other = new_engine(self.runs, run_id="two")
        other.run()
        digest = file_sha256(other.output_dir / "manifest.json")
        elsewhere = new_engine(self.dir / "elsewhere", run_id="three")
        elsewhere.run()
        for destination in (other.output_dir, self.runs, self.runs / "new", self.runs / ".cluster-locks",
                            elsewhere.output_dir, elsewhere.output_dir / "deep/er"):
            with self.subTest(destination=str(destination.relative_to(self.dir))), self.assertRaises(PackageError):
                self.engine.export(destination)
        verify_package(other.output_dir, digest)
        self.engine.export(self.away)

    def test_export_refuses_an_occupied_destination(self):
        for make in (lambda p: p.mkdir(), lambda p: p.symlink_to(self.dir / "nowhere")):
            with tempfile.TemporaryDirectory() as directory:
                make(Path(directory) / RUN_ID)
                with self.assertRaises(PackageError):
                    self.engine.export(Path(directory))

    def test_package_directory_may_not_be_a_link(self):
        link = self.dir / "link"
        link.symlink_to(self.engine.output_dir)
        with self.assertRaises(PackageError):
            verify_package(link, self.digest)

    def test_manifest_with_an_extra_field_or_odd_name_is_refused(self):
        path = self.engine.output_dir / "manifest.json"
        original = path.read_text(encoding="utf-8")
        path.write_text(json.dumps({**json.loads(original), "extra": 1}), encoding="utf-8")
        with self.assertRaises(PackageError):
            verify_package(self.engine.output_dir, file_sha256(path))
        path.write_text(original, encoding="utf-8")
        (self.engine.output_dir / "odd name").write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(PackageError, "unexpected file"):
            verify_package(self.engine.output_dir, self.digest)

    def test_existing_run_directory_is_refused(self):
        (self.runs / "open").mkdir(mode=0o777)
        (self.runs / "linked").symlink_to(self.engine.output_dir)
        for run_id in ("open", "linked"):
            adapter = fake()
            with self.subTest(run_id=run_id), self.assertRaises(RunConflict):
                new_engine(self.runs, adapter, run_id=run_id).run()
            self.assertEqual(adapter.operations, [])
        with self.assertRaises(RunConflict):
            new_engine(self.runs, run_id="linked").reconcile_and_cleanup()
        (self.dir / "other").mkdir()
        (self.dir / "other" / RUN_ID).symlink_to(self.engine.output_dir)  # same run ID, through a link
        with self.assertRaises(RunConflict):
            new_engine(self.dir / "other").reconcile_and_cleanup()


class FileSafetyTests(TemporaryDirectoryTestCase):
    def test_lock_file_may_not_be_a_link(self):
        directory = self.dir / "locks"
        with runner.cluster_locks(["a"], directory):
            pass
        lock = next(directory.iterdir())
        lock.unlink()
        lock.symlink_to(self.dir / "target")
        with self.assertRaises(runner.RunnerRefused):
            with runner.cluster_locks(["a"], directory):
                self.fail("must not start")
        self.assertFalse((self.dir / "target").exists())

    def test_copy_never_overwrites(self):
        (self.dir / "a").write_text("new", encoding="utf-8")
        (self.dir / "b").write_text("old", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            atomicio.durable_copy(self.dir / "a", self.dir / "b")
        self.assertEqual((self.dir / "b").read_text(encoding="utf-8"), "old")

    def test_file_is_synced_before_it_is_published(self):
        events = []
        real_sync, real_replace = os.fsync, os.replace
        with patch.object(atomicio.os, "fsync", lambda fd: (events.append("sync"), real_sync(fd))), \
                patch.object(atomicio.os, "replace", lambda a, b: (events.append("replace"), real_replace(a, b))):
            atomicio.atomic_write_text(self.dir / "a", "x")
        self.assertEqual(events, ["sync", "replace", "sync"])


class RedactionTests(TemporaryDirectoryTestCase):
    """M3, L2 and L3."""

    def test_recognizable_credentials_in_text(self):
        for text in (
            "https://h/a https://u:hunter2@h2/b",
            "https://h/p?x=1 password=hunter2",
            "https://h/p?x=1;X-Amz-Signature=hunter2",
            "https://h/p?next=https%3A%2F%2Fu%3Ahunter2%40h2%2Fb",
            "https://h/p?next=https%3A%2F%2Fh2%2Fb%3FX-Amz-Signature%3Dhunter2",
            "<SecretAccessKey>hunter2</SecretAccessKey>",
            '<ns:SessionToken a="b">\nhunter2</ns:SessionToken>',
            '{\\"password\\": \\"hunter2\\"}',
            '{"password": "a\\"hunter2"}',
            "{'password': 'my, hunter2'}",
            "password=ab,hunter2",
            "password: my hunter2",
            "-----BEGIN RSA PRIVATE KEY-----\nabc\nhunter2\n-----END RSA PRIVATE KEY-----",
            "-----BEGIN PRIVATE KEY-----\nhunter2",
        ):
            with self.subTest(text=text):
                clean = sanitize(text)
                self.assertNotIn("hunter2", clean)
                self.assertEqual(sanitize(clean), clean)

    def test_text_around_a_secret_survives(self):
        for text, expected in (
            ("token=hunter2; region=us-east-1", "token=[REDACTED]; region=us-east-1"),
            ("see https://h/a?part=1 and https://h/b", "see https://h/a?part=1 and https://h/b"),
            ('{"password": "hunter2", "part": 1}', '{"password": "[REDACTED]", "part": 1}'),
            ("<Code>InvalidToken</Code>", "<Code>InvalidToken</Code>"),
        ):
            with self.subTest(text=text):
                self.assertEqual(sanitize(text), expected)

    def test_lists_of_names_and_colliding_keys_are_not_corrupted(self):
        for key in ("missing_permissions", "required_permissions", "cleanup_errors"):
            value = {key: ["iam:CreateAccessKey", "iam:ListUsers"]}
            self.assertEqual(sanitize(value), value)
        self.assertEqual(sanitize(["X-Amz-Security-Token", "hunter2"])[1], "[REDACTED]")
        self.assertEqual(len(sanitize({"k-aaa": 1, "k-bbb": 2}, ("aaa", "bbb"))), 2)

    def test_alias_that_would_be_redacted_is_refused_early(self):
        for alias in ("token-cluster-a", "my-secret"):
            profile = copy.deepcopy(PROFILE)
            profile["environment"]["clusters"][0]["alias"] = alias
            with self.subTest(alias=alias), self.assertRaises(ProfileError):
                validate_profile(profile)

    def test_known_secrets_reach_neither_state_nor_reports(self):
        secret = PROFILE["test_identity_alias"]  # a value the engine itself writes to both
        engine = new_engine(self.dir, known_secrets=(secret,))
        engine.run()
        for path in engine.output_dir.iterdir():
            self.assertNotIn(secret, path.read_text(encoding="utf-8"), path.name)
        for name in ("run-state.json", "run.json", "report.html"):
            self.assertIn("[REDACTED]", (engine.output_dir / name).read_text(encoding="utf-8"), name)
