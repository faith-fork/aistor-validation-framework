"""Cancellation, one runner per cluster, evidence packages and secret-free terminal output."""

import copy
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from aistor_validation import engine as engine_module
from aistor_validation import cli, runner
from aistor_validation.config import ProfileError, profile_content_sha256, validate_profile
from aistor_validation.engine import InvalidRunId, RunConflict
from aistor_validation.errors import AdapterError
from aistor_validation.fake_s3 import FakeS3Adapter, PersistentFakeS3Adapter, SimulatedInterruption
from aistor_validation.package import PackageError, export_package, file_sha256, verify_package
from tests.schema_check import errors
from tests.test_fake_execution import (
    PROFILE,
    PROFILE_PATH,
    ROOT,
    RUN_ID,
    RUN_V2,
    TemporaryDirectoryTestCase,
    fake,
    new_engine,
    read_json,
    states,
)


IDENTITY = PROFILE["environment"]["clusters"][0]["expected_identity"]


class SafetyTestCase(TemporaryDirectoryTestCase):
    def setUp(self):
        super().setUp()
        outside = tempfile.TemporaryDirectory()  # exports may not go into the output directory
        self.addCleanup(outside.cleanup)
        self.exports = Path(outside.name) / "exports"

    def cli(self, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main([str(argument) for argument in arguments])
        return code, json.loads(stdout.getvalue()), stdout.getvalue() + stderr.getvalue()

    def run_cli(self, *extra, command="run"):
        return self.cli(command, "--profile", PROFILE_PATH, "--output-dir", self.dir, "--run-id", "a", *extra)


class CancellationTests(SafetyTestCase):
    def setUp(self):
        super().setUp()
        # A shell ignores SIGINT for background jobs; do not depend on how the tests were started.
        for number, handler in (
            (signal.SIGINT, signal.default_int_handler),
            (signal.SIGTERM, signal.SIG_DFL),
            (signal.SIGHUP, signal.SIG_DFL),
        ):
            self.addCleanup(signal.signal, number, signal.signal(number, handler))

    def hook(self, operation, action):
        """Run ``action`` inside one fake request, as a signal arriving mid-request would."""
        original = getattr(FakeS3Adapter, operation)

        def wrapped(adapter, *arguments):
            action()
            return original(adapter, *arguments)

        return patch.object(PersistentFakeS3Adapter, operation, wrapped)

    def test_cancel_during_each_operation_cleans_up(self):
        # Requests the scenario itself may have sent by then; cleanup requests are marked separately.
        sent = {
            "create_bucket": {"CreateBucket", "PutBucketTagging"},
            "tag_bucket": {"CreateBucket", "PutBucketTagging"},
            "put_object": {"CreateBucket", "PutBucketTagging", "PutObject"},
            "get_object": {"CreateBucket", "PutBucketTagging", "PutObject", "GetObject"},
            "head_object": {"CreateBucket", "PutBucketTagging", "PutObject", "GetObject", "HeadObject"},
            "delete_object": {"CreateBucket", "PutBucketTagging", "PutObject", "GetObject", "HeadObject", "DeleteObject"},
        }
        for operation, expected in sent.items():
            with self.subTest(operation=operation):
                adapter = fake()
                engine = new_engine(self.dir, adapter, run_id=operation.replace("_", "-"))
                original = getattr(adapter, operation)

                def cancelling(*arguments):
                    engine.request_cancel()
                    return original(*arguments)

                with patch.object(adapter, operation, cancelling):
                    result = engine.run()
                self.assertEqual(
                    (result["run_status"], result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                    ("CANCELLED", "INCONCLUSIVE", "run_cancelled", "SUCCEEDED"),
                )
                self.assertEqual((adapter.buckets, adapter.objects), ({}, {}))
                self.assertNotIn("STATE_UNKNOWN", states(engine).values())
                report = read_json(engine.output_dir / "run.json")
                self.assertEqual((errors(report, RUN_V2), report["clean_pass"]), ([], False))
                scenario = {e["operation"] for e in report["evidence"] if not e.get("cleanup")}
                self.assertEqual(scenario - {"Assertion", "InspectBucket", "InspectObject"}, expected)

    def test_cancel_before_the_scenario_skips_it_without_requests(self):
        adapter = fake()
        engine = new_engine(self.dir, adapter)
        engine.request_cancel()
        result = engine.run()
        self.assertEqual((result["run_status"], result["observed_test_outcome"], result["reason"]),
                         ("CANCELLED", "SKIPPED", "run_cancelled"))
        self.assertEqual(adapter.operations, [])

    def test_cancel_during_cleanup_does_not_stop_or_relabel_the_run(self):
        adapter = fake()
        engine = new_engine(self.dir, adapter)
        original = adapter.delete_resource

        def cancelling(*arguments):
            engine.request_cancel()
            return original(*arguments)

        with patch.object(adapter, "delete_resource", cancelling):
            result = engine.run()
        self.assertEqual((result["run_status"], result["observed_test_outcome"], result["cleanup_outcome"]),
                         ("COMPLETED", "PASS", "SUCCEEDED"))

    def test_cancelled_run_keeps_unresolved_cleanup_visible(self):
        adapter = fake(fail_before={"DeleteBucket"})
        engine = new_engine(self.dir, adapter)
        original = adapter.get_object

        def cancelling(*arguments):
            engine.request_cancel()
            return original(*arguments)

        with patch.object(adapter, "get_object", cancelling):
            engine.run()
        adapter.faults.fail_before.clear()
        self.assertEqual((engine.state["run_status"], engine.state["cleanup_outcome"]), ("CANCELLED", "FAILED"))
        new_engine(self.dir, adapter).reconcile_and_cleanup()
        run = read_json(engine.output_dir / "run.json")["run"]
        self.assertEqual((run["run_status"], run["cleanup_outcome"]), ("CANCELLED", "SUCCEEDED"))

    def test_real_signals(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(number=number), tempfile.TemporaryDirectory() as directory:
                self.dir = Path(directory)
                before = signal.getsignal(number)
                with self.hook("put_object", lambda: os.kill(os.getpid(), number)):
                    code, output, _ = self.run_cli()
                self.assertEqual((code, output["run_status"], output["cleanup_outcome"]), (130, "CANCELLED", "SUCCEEDED"))
                self.assertIs(signal.getsignal(number), before)

    def test_signal_the_parent_asked_to_ignore_stays_ignored(self):
        previous = signal.signal(signal.SIGHUP, signal.SIG_IGN)  # what nohup does
        self.addCleanup(signal.signal, signal.SIGHUP, previous)
        with self.hook("put_object", lambda: os.kill(os.getpid(), signal.SIGHUP)):
            code, output, _ = self.run_cli()
        self.assertEqual((code, output["run_status"]), (0, "COMPLETED"))

    def test_second_signal_stops_now_and_reconcile_finishes(self):
        def twice():
            os.kill(os.getpid(), signal.SIGINT)
            os.kill(os.getpid(), signal.SIGINT)

        with self.hook("put_object", twice):
            code, output, _ = self.run_cli()
        self.assertEqual((code, output["error"]), (130, "interrupted"))
        self.assertIsNone(read_json(self.dir / "a/run-state.json")["run_status"])
        code, output, _ = self.run_cli("--settle-seconds", "0", command="reconcile")
        self.assertEqual((code, output["run_status"], output["cleanup_outcome"]), (0, "INTERRUPTED", "SUCCEEDED"))

    def test_run_statuses_without_cancellation(self):
        cases = {
            "COMPLETED": fake(),
            "ABORTED": FakeS3Adapter(cluster_identity="other"),
        }
        for status, adapter in cases.items():
            with self.subTest(status=status):
                self.assertEqual(new_engine(self.dir, adapter, run_id=status).run()["run_status"], status)
        self.assertEqual(cases["ABORTED"].operations, [])

    def test_process_death_before_the_scenario_is_skipped(self):
        adapter = fake()
        with patch.object(adapter, "missing_permissions", side_effect=SimulatedInterruption):
            with self.assertRaises(SimulatedInterruption):
                new_engine(self.dir, adapter).run()
        engine = new_engine(self.dir, adapter)
        self.assertEqual(engine.reconcile_and_cleanup(), ("NOT_REQUIRED", []))
        self.assertEqual((engine.state["run_status"], engine.state["observed_test_outcome"], engine.state["reason"]),
                         ("INTERRUPTED", "SKIPPED", "run_interrupted"))


class RunnerTests(SafetyTestCase):
    MACHINE_ID = "0123456789abcdef" * 2

    def setUp(self):
        super().setUp()
        self.machine_id = self.dir / "machine-id"
        self.machine_id.write_text(self.MACHINE_ID + "\n", encoding="ascii")
        patcher = patch.object(runner, "MACHINE_ID_PATH", self.machine_id)
        patcher.start()
        self.addCleanup(patcher.stop)

    def profile(self, value):
        profile = copy.deepcopy(PROFILE)
        profile["environment"]["runner_id_sha256"] = value
        return profile

    def test_runner_id_contract(self):
        expected = hashlib.sha256(f"avf-runner-v1:{self.MACHINE_ID}".encode()).hexdigest()
        self.assertEqual(self.cli("runner-id")[:2], (0, {"runner_id_sha256": expected}))
        for content in ("", "short", "uninitialized", self.MACHINE_ID.upper()):
            with self.subTest(content=content):
                self.machine_id.write_text(content, encoding="ascii")
                self.assertEqual(self.cli("runner-id")[0], 2)
        self.machine_id.unlink()
        self.assertEqual(self.cli("runner-id")[0], 2)

    def test_only_the_named_host_may_run(self):
        good = self.profile(runner.runner_id_sha256())
        runner.verify_runner(good, "AISTOR")
        runner.verify_runner(PROFILE, "FAKE_ADAPTER")
        with self.assertRaises(runner.RunnerRefused):
            runner.verify_runner(PROFILE, "AISTOR")  # a real target must name its host
        adapter = fake()
        wrong = new_engine(self.dir, adapter, profile=self.profile("0" * 64))
        for action in (wrong.run, wrong.reconcile_and_cleanup):
            with self.assertRaises(RunConflict):
                action()
        self.assertEqual((adapter.operations, wrong.output_dir.exists()), ([], False))
        self.assertEqual(new_engine(self.dir, profile=good).run()["run_status"], "COMPLETED")

    def test_profile_field_is_validated_and_attested(self):
        validate_profile(self.profile("a" * 64))
        self.assertNotEqual(profile_content_sha256(self.profile("a" * 64)), profile_content_sha256(PROFILE))
        for value in (None, "", "A" * 64, "a" * 63, 1):
            with self.subTest(value=value), self.assertRaises(ProfileError):
                validate_profile(self.profile(value))

    def test_cluster_lock_blocks_other_runs_and_reconciles(self):
        adapter = fake()
        engine = new_engine(self.dir, adapter)
        with runner.cluster_locks([IDENTITY], runner.lock_directory("FAKE_ADAPTER", self.dir)):
            for action in (engine.run, engine.reconcile_and_cleanup):
                with self.assertRaisesRegex(RunConflict, "using the cluster"):
                    action()
        self.assertEqual((adapter.operations, engine.output_dir.exists()), ([], False))
        self.assertEqual(engine.run()["run_status"], "COMPLETED")

    def test_lock_is_held_until_cleanup_ends(self):
        adapter = fake()
        blocked = []
        original = adapter.delete_resource

        def probe(*arguments):
            with self.assertRaises(RunConflict):
                new_engine(self.dir, fake(), run_id="other").run()
            blocked.append(True)
            return original(*arguments)

        with patch.object(adapter, "delete_resource", probe):
            new_engine(self.dir, adapter).run()
        self.assertTrue(blocked)

    def test_real_targets_use_one_fixed_host_directory(self):
        for root in (self.dir, self.dir / "elsewhere"):
            self.assertEqual(runner.lock_directory("AISTOR", root), Path("/run/lock/aistor-validation"))

    def test_locks_are_all_or_nothing(self):
        directory = self.dir / "locks"
        with runner.cluster_locks(["b"], directory):
            with self.assertRaises(runner.RunnerRefused):
                with runner.cluster_locks(["b", "a"], directory):
                    self.fail("must not start")
            with runner.cluster_locks(["a"], directory):  # "a" was released again
                pass

    def test_lock_is_released_when_a_process_is_killed(self):
        directory = self.dir / "locks"
        script = ("import sys, time; from pathlib import Path; from aistor_validation.runner import cluster_locks\n"
                  "with cluster_locks(['a'], Path(sys.argv[1])):\n    print('held', flush=True); time.sleep(60)\n")
        process = subprocess.Popen([sys.executable, "-B", "-c", script, str(directory)], cwd=ROOT,
                                   stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(process.stdout.readline(), "held\n")
            with self.assertRaises(runner.RunnerRefused):
                with runner.cluster_locks(["a"], directory):
                    self.fail("must not start")
        finally:
            process.kill()
            process.wait()
            process.stdout.close()
        with runner.cluster_locks(["a"], directory):
            pass

    def test_unsafe_lock_directory_is_refused(self):
        shared = self.dir / "shared"
        shared.mkdir()
        shared.chmod(0o777)
        link = self.dir / "link"
        link.symlink_to(self.dir / "real")
        (self.dir / "real").mkdir(mode=0o700)
        occupied = self.dir / "file"
        occupied.write_text("", encoding="utf-8")
        for directory in (shared, link, occupied):
            with self.subTest(directory=directory.name), self.assertRaises(runner.RunnerRefused):
                with runner.cluster_locks(["a"], directory):
                    self.fail("must not start")
        with patch.object(runner.os, "geteuid", return_value=os.geteuid() + 1):
            with self.assertRaises(runner.RunnerRefused):
                with runner.cluster_locks(["a"], self.dir / "real"):
                    self.fail("must not start")


class PackageTests(SafetyTestCase):
    def finished(self):
        engine = new_engine(self.dir)
        engine.run()
        return engine, file_sha256(engine.output_dir / "manifest.json")

    def test_finished_run_verifies_and_is_private(self):
        engine, digest = self.finished()
        manifest = verify_package(engine.output_dir, digest)
        self.assertEqual({entry["path"] for entry in manifest["files"]},
                         {"run.json", "report.html", "evidence.json", "registry.json", "run-state.json"})
        self.assertEqual(engine.output_dir.stat().st_mode & 0o777, 0o700)
        for path in engine.output_dir.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600, path.name)

    def test_every_kind_of_change_is_detected(self):
        engine, digest = self.finished()

        def flip(directory):
            data = bytearray((directory / "evidence.json").read_bytes())
            data[-3] ^= 1
            (directory / "evidence.json").write_bytes(data)

        def relink(directory):
            (directory / "report.html").rename(self.dir / "moved.html")
            (directory / "report.html").symlink_to(self.dir / "moved.html")

        changes = {
            "same-size edit": flip,
            "missing file": lambda d: (d / "report.html").unlink(),
            "extra file": lambda d: (d / "extra.txt").write_text("x"),
            "hidden extra file": lambda d: (d / ".extra").write_text("x"),
            "content in lock file": lambda d: (d / ".run.lock").write_text("x"),
            "extra directory": lambda d: (d / "extra").mkdir(),
            "link": relink,
            "fifo": lambda d: os.mkfifo(d / "pipe"),
            "edited manifest": lambda d: (d / "manifest.json").write_text("{}"),
        }
        for label, change in changes.items():
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                copied = Path(directory) / "package"
                shutil.copytree(engine.output_dir, copied)
                verify_package(copied, digest)
                change(copied)
                with self.assertRaises(PackageError):
                    verify_package(copied, digest)
        with self.assertRaises(PackageError):
            verify_package(engine.output_dir, "0" * 64)

    def test_unknown_versions_and_mismatched_reports_are_refused(self):
        engine, _ = self.finished()

        def rewrite(name, key, value):
            document = read_json(engine.output_dir / name)
            previous = document[key]
            document[key] = value
            (engine.output_dir / name).write_text(json.dumps(document), encoding="utf-8")
            return previous

        def remanifest():
            document = read_json(engine.output_dir / "manifest.json")
            entry = next(item for item in document["files"] if item["path"] == "run.json")
            entry.update(sha256=file_sha256(engine.output_dir / "run.json"),
                         size_bytes=(engine.output_dir / "run.json").stat().st_size)
            (engine.output_dir / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
            return file_sha256(engine.output_dir / "manifest.json")

        for name, key, value in (
            ("manifest.json", "schema_version", 2),
            ("manifest.json", "schema_version", True),
            ("manifest.json", "run_id", "another"),
            ("run.json", "schema_version", 1),
            ("run.json", "schema_version", 3),
        ):
            with self.subTest(name=name, key=key, value=value):
                previous = rewrite(name, key, value)
                with self.assertRaises(PackageError):
                    verify_package(engine.output_dir, remanifest())
                rewrite(name, key, previous)
        verify_package(engine.output_dir, remanifest())

    def test_reconcile_chains_manifests(self):
        adapter = fake(fail_before={"DeleteBucket"})
        engine = new_engine(self.dir, adapter)
        engine.run()
        path = engine.output_dir / "manifest.json"
        first = file_sha256(path)
        self.assertIsNone(read_json(path)["previous_manifest_sha256"])
        adapter.faults.fail_before.clear()
        new_engine(self.dir, adapter).reconcile_and_cleanup()
        self.assertEqual(read_json(path)["previous_manifest_sha256"], first)
        verify_package(engine.output_dir, file_sha256(path))

    def test_crash_while_replacing_a_manifest_keeps_the_chain(self):
        adapter = fake(fail_before={"DeleteBucket"})
        engine = new_engine(self.dir, adapter)
        engine.run()
        path = engine.output_dir / "manifest.json"
        first = file_sha256(path)
        adapter.faults.fail_before.clear()
        for target in ("write_reports", "write_manifest"):
            with patch(f"aistor_validation.engine.{target}", side_effect=SimulatedInterruption):
                with self.assertRaises(SimulatedInterruption):
                    new_engine(self.dir, adapter).reconcile_and_cleanup()
            self.assertFalse(path.exists())
            with self.assertRaises(PackageError):
                export_package(engine.output_dir, self.exports, RUN_ID)
        self.assertEqual(new_engine(self.dir, adapter).reconcile_and_cleanup(), ("SUCCEEDED", []))
        self.assertEqual(read_json(path)["previous_manifest_sha256"], first)
        self.assertEqual(read_json(engine.output_dir / "run.json")["run"]["run_status"], "COMPLETED")
        verify_package(engine.output_dir, file_sha256(path))

    def test_damaged_settled_run_is_not_given_a_new_manifest(self):
        engine, digest = self.finished()
        (engine.output_dir / "report.html").write_text("edited", encoding="utf-8")
        with self.assertRaises(PackageError):
            engine.reconcile_and_cleanup()
        with self.assertRaises(PackageError):
            verify_package(engine.output_dir, digest)
        self.assertEqual(file_sha256(engine.output_dir / "manifest.json"), digest)

    def test_leftover_temporary_file_is_removed_by_reconcile(self):
        adapter = fake(interrupt_after={"PutObject"})
        engine = new_engine(self.dir, adapter)
        with self.assertRaises(SimulatedInterruption):
            engine.run()
        leftover = engine.output_dir / ".run-state.json.123.tmp"
        leftover.write_text("{", encoding="utf-8")
        new_engine(self.dir, adapter).reconcile_and_cleanup()
        self.assertFalse(leftover.exists())
        verify_package(engine.output_dir, file_sha256(engine.output_dir / "manifest.json"))

    def test_cli_export_and_verify(self):
        self.assertEqual(self.run_cli()[0], 0)
        destination = self.exports
        arguments = ("--destination", destination, "--exported-by", "operator")
        code, receipt, _ = self.run_cli(*arguments, command="export")
        self.assertEqual((code, receipt["destination"], receipt["exported_by"]),
                         (0, str(destination / "a"), "operator"))
        self.assertEqual([path.name for path in destination.iterdir()], ["a"])
        self.assertEqual((destination / "a").stat().st_mode & 0o777, 0o700)
        check = ("verify", "--package", destination / "a", "--manifest-sha256")
        self.assertEqual(self.cli(*check, receipt["manifest_sha256"])[0], 0)
        self.assertEqual(self.run_cli(*arguments, command="export")[0], 1)  # never overwrites
        (destination / "a/run.json").write_text("{}", encoding="utf-8")
        self.assertEqual(self.cli(*check, receipt["manifest_sha256"])[0], 1)
        self.assertEqual(self.cli(*check, "nonsense")[0], 2)

    def test_export_refuses_damage_and_leaves_nothing(self):
        engine, _ = self.finished()
        (engine.output_dir / "report.html").write_text("edited", encoding="utf-8")
        with self.assertRaises(PackageError):
            engine.export(self.exports)
        self.assertFalse((self.exports).exists())

    def test_export_into_the_run_itself_is_refused(self):
        engine, digest = self.finished()
        link = self.dir / "link"
        link.symlink_to(engine.output_dir)
        for destination in (engine.output_dir, engine.output_dir / "sub", link):
            with self.subTest(destination=destination.name), self.assertRaises(PackageError):
                engine.export(destination)
        verify_package(engine.output_dir, digest)

    def test_bad_copy_is_detected_and_removed(self):
        engine, _ = self.finished()

        def corrupting(source, target):
            Path(target).write_bytes(Path(source).read_bytes() + (b" " if source.name == "run.json" else b""))

        with patch("aistor_validation.package.durable_copy", corrupting), self.assertRaises(PackageError):
            engine.export(self.exports)
        self.assertEqual(list((self.exports).iterdir()), [])

    def test_export_of_an_active_run_is_refused(self):
        engine, _ = self.finished()
        with engine._exclusive_run_lock(create=False), self.assertRaises(RunConflict):
            new_engine(self.dir).export(self.exports)


class TerminalSecretTests(SafetyTestCase):
    SECRET = 'pl4nted "s3cret/+é'  # no recognizable shape

    def setUp(self):
        super().setUp()
        patcher = patch.object(cli, "_resolve_known_secrets", return_value=(self.SECRET,))
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_clean(self, text):
        for fragment in ("pl4nted", "s3cret"):
            self.assertNotIn(fragment, text)

    def test_resolved_secret_is_removed_from_success_output(self):
        directory = self.dir / f"x{self.SECRET.replace('/', '')}"
        with patch.object(cli, "_resolve_known_secrets", return_value=(self.SECRET.replace("/", ""),)):
            code, output, text = self.run_cli("--output-dir", directory)
        self.assertEqual(code, 0)
        self.assertIn("[REDACTED]", output["report_json"])
        self.assert_clean(text)

    def test_resolved_secret_is_removed_from_errors(self):
        for error in (RunConflict(f"x {self.SECRET}"), AdapterError(self.SECRET), KeyboardInterrupt(self.SECRET),
                      PackageError(self.SECRET), OSError(self.SECRET)):
            with self.subTest(error=type(error).__name__), patch.object(cli.RunEngine, "run", side_effect=error):
                code, _, text = self.run_cli()
                self.assertNotEqual(code, 0)
                self.assert_clean(text)

    def test_secret_used_as_an_identifier_is_refused(self):
        with patch.object(cli, "_resolve_known_secrets", return_value=("plainsecret",)):
            for extra in (("--run-id", "plainsecret"), ("--simulated-identity", "x-plainsecret")):
                with self.subTest(extra=extra):
                    code, _, text = self.run_cli(*extra)
                    self.assertEqual(code, 2)
                    self.assertNotIn("plainsecret", text)
                    self.assertEqual(list(self.dir.iterdir()), [])
        with self.assertRaises(InvalidRunId):
            new_engine(self.dir, run_id="plainsecret", known_secrets=("plainsecret",))

    def test_resolved_secrets_reach_the_engine(self):
        with patch.object(cli, "RunEngine", side_effect=RunConflict("stop")) as engine:
            self.run_cli()
        self.assertEqual(engine.call_args.kwargs["known_secrets"], (self.SECRET,))


class FrameworkVersionTests(unittest.TestCase):
    def test_version_changes_with_any_line_of_code(self):
        with tempfile.TemporaryDirectory() as directory:
            for path in Path(engine_module.__file__).parent.glob("*.py"):
                (Path(directory) / path.name).write_bytes(path.read_bytes())
            with patch.object(engine_module, "__file__", str(Path(directory) / "engine.py")):
                self.assertTrue(engine_module.FRAMEWORK_VERSION.endswith(f"+{engine_module._code_digest()}"))
                with (Path(directory) / "scenarios.py").open("a") as file:
                    file.write("#")
                self.assertFalse(engine_module.FRAMEWORK_VERSION.endswith(engine_module._code_digest()))


if __name__ == "__main__":
    unittest.main()
