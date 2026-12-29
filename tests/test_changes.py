"""Withdrawn permissions, with the real tools/identity_changes.py, a fake mc and the local stand-in. No evidence about AIStor."""

import contextlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aistor_validation import change_steps, identity, runner
from aistor_validation.compare import CHANGES
from aistor_validation.config import profile_content_sha256
from aistor_validation.engine import RunConflict
from aistor_validation.errors import AdapterError
from aistor_validation.identity import STEPS, IdentityControl, IdentityNotAsPlanned
from aistor_validation.registry import OwnershipViolation
from aistor_validation.reporting import checks_by_hand, render_html
from aistor_validation.scenarios import ISOLATION_CHECKS, SCENARIOS
from aistor_validation.suite import scenarios_to_run
from tests import test_real_target, test_tenants
from tests.directory_stub import MC, Directory
from tests.s3_stub import error, send
from tests.test_fake_execution import PROFILE, ROOT
from tests.test_s3_adapter import drop

sys.path.insert(0, str(ROOT / "tools"))
import identity_changes as tool  # noqa: E402

GROUPS, CREDENTIALS, POLICIES = CHANGE_TESTS = ("IAM-TEN-006", "IAM-TEN-007", "IAM-TEN-012")
TOOL = ROOT / "tools/identity_changes.py"
FAST = {"LIMIT_SECONDS": 4.0, "QUIET_SECONDS": 0.4, "PAUSE_SECONDS": 0.02, "STEADY_ROUNDS": 2}


def tool_profile(identity_of_cluster="fake-deployment-a", **changes):
    profile = json.loads(json.dumps(PROFILE))
    profile["test_identity_alias"] = "secretref://lab-a"
    cluster = {"alias": "lab-a", "expected_identity": identity_of_cluster, "endpoint": "https://127.0.0.1:1", "credentials": {"tenant": "secretref://lab-a"}}
    profile["environment"].update(environment_disposition="DISPOSABLE", runner_id_sha256=runner.runner_id_sha256(), clusters=[cluster], **changes)
    cluster["disposable_attestation"] = {
        "cluster_identity": identity_of_cluster, "attested_by": "tester", "attested_at_utc": "2026-01-01T00:00:00Z",
        "profile_revision": profile["environment"]["profile_revision"], "profile_content_sha256": profile_content_sha256(profile),
        "no_customer_data_or_preservation_workloads": True}
    return profile


class ChangeTestCase(test_tenants.IsolationTests.__mro__[1]):
    """Reuses the helpers of the tenant tests, not their tests."""

    def setUp(self):
        super().setUp()
        self.directory = self.stub.directory = Directory(self.stub)
        for name, value in FAST.items():
            replaced = patch.object(change_steps, name, value)
            replaced.start()
            self.addCleanup(replaced.stop)
        memory = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(memory.cleanup)
        self.memory, self.starts, self.killed = Path(memory.name), 0, False
        files = tempfile.TemporaryDirectory()
        self.addCleanup(files.cleanup)
        self.files = Path(files.name)
        (self.files / "bin").mkdir()
        (self.files / "bin/mc").write_text(MC.format(python=sys.executable, url=f"{self.stub.url}/stand-in/admin-mc"))
        (self.files / "bin/mc").chmod(0o755)
        self.write_profile()
        self.records = self.files / "records"
        self.clean = json.dumps(self.directory.state, default=sorted, sort_keys=True)

    def write_profile(self, *arguments, **changes):
        (self.files / "profile.json").write_text(json.dumps(tool_profile(*arguments, **changes)))

    def start(self, *extra, finish=False, ready=True, cluster="lab-a", control=None):
        self.starts += 1
        self.control_directory = control or self.memory / f"control-{self.starts}"
        process = subprocess.Popen(
            [sys.executable, "-B", str(TOOL), "--profile", str(self.files / "profile.json"), "--cluster", cluster, "--records", str(self.records),
             *(["--finish"] if finish else ["--control", str(self.control_directory)]), "--late-seconds", "1", *extra],
            env={**os.environ, "PATH": f"{self.files / 'bin'}:{os.environ['PATH']}"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        for stream in (process.stdout, process.stderr):
            self.addCleanup(stream.close)
        control = IdentityControl(self.control_directory)
        deadline = time.monotonic() + 15
        while ready and not control.is_ready():
            self.assertTrue(process.poll() is None and time.monotonic() < deadline, process.poll())
            time.sleep(0.02)
        self.process = process
        return process, control

    def ended(self, process=None):
        """What the tool said. It may never show a secret or what mc printed."""
        out, said = (process or self.process).communicate(timeout=60)
        self.assertEqual(out, "")
        self.assertNotRegex(said, r"secret detail|synthetic-|[0-9a-f]{40}|someone")
        return (process or self.process).returncode, said

    def user_is(self, handler, name):
        return f"Credential={name}" in handler.headers.get("Authorization", "")

    def nothing_left(self):
        self.assertEqual(json.dumps({**self.directory.state, "off": [], "gone": []}, default=sorted, sort_keys=True), self.clean)
        self.assertEqual(list(self.records.glob("*.json")), [])
        if not self.killed:  # then the answers stay in memory, but what they open is gone
            self.assertFalse([p for p in self.memory.rglob("*") if p.is_file() and re.search(r"[0-9a-f]{40}|synthetic", p.read_text())])

    def run_change(self, scenario, *extra):
        self.in_new_directory()
        self.stub.requests.clear()
        _, control = self.start(*extra)
        self.engine_used = self.tenant_engine(scenario, identity=control)
        return self.engine_used.run()

    def outcome(self, scenario, *extra, cleanup="SUCCEEDED"):
        """Outcome, reason and failed checks. Nothing may be left behind, on either side."""
        result = self.run_change(scenario, *extra)
        self.report = self.check_files()
        self.tool_code, self.said = self.ended()
        self.nothing_left()
        self.assertEqual(result["cleanup_outcome"], cleanup, result["cleanup_errors"])
        self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))
        return result["observed_test_outcome"], result["reason"], {a["name"]: a["observed"] for a in result["assertions"] if not a["passed"]}


for _name in [name for name in dir(ChangeTestCase) if name.startswith("test_")]:
    setattr(ChangeTestCase, _name, None)


class PassTests(ChangeTestCase):
    def passes(self, scenario):
        self.assertEqual(self.outcome(scenario), ("PASS", "scenario_assertions_passed_in_simulation_only", {}), self.said)
        self.assertEqual(self.tool_code, 0)
        self.assertTrue(self.report["clean_pass"])
        self.assertEqual(self.report["run"]["identity_cleanup"], "CONFIRMED")
        used = {e["operation"] for e in self.report["evidence"]} - {
            "Assertion", "InspectBucket", "InspectObject", "InspectUpload", "ReadUserPolicy", "GetBucketPolicy", "ReadServerInfo"}
        self.assertEqual(used, set(SCENARIOS[scenario].operations))
        page = render_html(self.report)
        self.assertIn("When access stopped", page)
        for row in self.report["run"]["access_changes"]:
            self.assertIn(row["tried"], page)
        return self.report["run"]["access_changes"]

    def test_groups(self):
        rows = self.passes(GROUPS)
        self.assertEqual({r["change"]: sum(x["change"] == r["change"] for x in rows) for r in rows},
                         {"the group got a Deny": 3, "the user's own policy was taken": 6, "the user left the group": 6, "the group was disabled": 6})
        self.assertEqual({(r["expected"], r["last_answer"]) for r in rows}, {("refused", "AccessDenied")})

    def test_policies(self):
        rows = self.passes(POLICIES)
        self.assertEqual(len(rows), 9)

    def test_credentials(self):
        rows = self.passes(CREDENTIALS)
        found = {(r["change"], r["tried"]): (r["expected"], r["last_answer"]) for r in rows}
        self.assertEqual(found["the access key was disabled", "access key"], ("refused", "InvalidAccessKeyId"))
        self.assertEqual(found["the access key was disabled", "user"], ("works", "worked"))
        self.assertEqual(found["the temporary logins were revoked", "temporary login"], ("refused", "InvalidTokenId"))
        self.assertEqual(found["the user got a new secret", "user"], ("refused", "SignatureDoesNotMatch"))
        self.assertEqual(found["the user got a new secret", "access key"], ("either", "worked"))
        self.assertEqual(found["the user was removed", "link signed by the temporary login"], ("refused", "InvalidAccessKeyId"))

    def test_revoking_that_is_not_switched_on_passes_and_is_shown(self):
        self.directory.revokes = False
        rows = self.passes(CREDENTIALS)
        self.assertEqual({r["last_answer"] for r in rows if "revoked" in r["change"]}, {"not switched on on this cluster"})

    def test_slow_changes_pass_and_the_time_is_shown(self):
        self.directory.delay = 0.6
        rows = self.passes(POLICIES)
        self.assertTrue(all(0.2 <= r["last_accepted_after_seconds"] <= 2 for r in rows if r["expected"] == "refused"), rows)

    def test_contract(self):
        for scenario in CHANGE_TESTS:
            test = SCENARIOS[scenario]
            self.assertEqual((test.risk, test.on_real_cluster, test.identity), ("critical", scenario == POLICIES, True))
            self.assertNotIn(scenario, scenarios_to_run(False))
            for check in test.checks[:-3]:
                self.assertEqual(check.name in ISOLATION_CHECKS, bool(re.search("refused|ends_|deny_wins", check.name)), check.name)
        self.assertEqual({*tool.Changes.STEPS, "finish"}, set(STEPS))
        with patch.dict(SCENARIOS, {GROUPS: __import__("dataclasses").replace(SCENARIOS[GROUPS], on_real_cluster=True)}):
            self.assertNotIn(GROUPS, scenarios_to_run(False))
        self.assertTrue(CHANGES)


class HoleTests(ChangeTestCase):
    """Each kind of credential that does not notice a change is found by the right check."""

    def holes(self, scenario, command, check, kinds=("user", "key", "temporary"), names=None):
        names = names or {"user": "user: still", "key": "access key: still", "temporary": "temporary login: still"}
        with patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            self.directory.stale = {(kind, command) for kind in kinds}
            outcome, reason, failed = self.outcome(scenario)
        self.assertEqual((outcome, reason), ("FAIL", "assertion_failed"), failed)
        for kind in kinds:
            self.assertIn(names[kind], failed[check])
        self.assertIn("ListObjectsV2: worked", failed["refused_credentials_changed_nothing"])
        for kind in {*names} - {*kinds}:
            self.assertNotIn(names[kind], failed.get(check, ""))

    def test_group_deny_that_is_ignored(self):
        real = Directory.policies_of
        for kind, name in (("user", "user: still"), ("key", "access key: still"), ("temporary", "temporary login: still")):
            def without(directory, who, kind=kind):
                found = real(directory, who)
                if directory.of(who)[1] == kind:
                    found["Statement"] = [s for s in found["Statement"] if s["Effect"] == "Allow"]
                return found
            with self.subTest(kind), patch.object(Directory, "policies_of", without), patch.object(change_steps, "LIMIT_SECONDS", 0.8):
                outcome, _, failed = self.outcome(GROUPS)
                self.assertEqual(outcome, "FAIL")
                self.assertIn(name, failed["group_deny_wins"])
                self.setUp()
                self.assertIn("DeleteObject: worked", failed["refused_credentials_changed_nothing"])

    def test_leaving_the_group(self):
        self.holes(GROUPS, "group remove", "leaving_the_group_ends_access")

    def test_disabled_group(self):
        self.holes(GROUPS, "group disable", "disabled_group_ends_access")

    def test_withdrawn_policy(self):
        self.holes(POLICIES, "policy detach", "withdrawn_policy_ends_access")

    def test_one_credential_that_keeps_its_policy(self):
        self.holes(POLICIES, "policy detach", "withdrawn_policy_ends_access", ("temporary",))

    def test_disabled_key(self):
        self.holes(CREDENTIALS, "accesskey disable", "disabled_key_is_refused", ("key",))

    def test_deleted_key(self):
        self.holes(CREDENTIALS, "accesskey remove", "deleted_key_is_refused", ("key",))

    def test_revoked_logins(self):
        self.holes(CREDENTIALS, "accesskey sts-revoke", "revoked_temporary_logins_are_refused", ("temporary",))

    def test_disabled_user(self):
        self.holes(CREDENTIALS, "user disable", "disabled_user_is_refused")

    def test_removed_user(self):
        self.holes(CREDENTIALS, "user remove", "removed_user_is_refused")

    def test_old_policy_text(self):
        real = Directory.policy_create
        self.directory.policy_create = lambda name, text, given: None if name in self.directory.state["policies"] else real(self.directory, name, text, given)
        with patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            outcome, _, failed = self.outcome(POLICIES)
        self.assertEqual((outcome, set(failed)), ("FAIL", {"replaced_policy_ends_writes", "refused_credentials_changed_nothing"}))
        self.assertIn("PutObject: worked", failed["refused_credentials_changed_nothing"])

    def test_old_secret_that_still_works(self):
        with patch("tests.directory_stub.signed_with", lambda *_: True), patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            outcome, _, failed = self.outcome(CREDENTIALS)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("user: still", failed["old_secret_is_refused"])

    def test_credential_that_nobody_touched_stops(self):
        self.directory.after["accesskey disable"] = lambda: self.directory.user_disable(next(n for n in self.directory.state["people"] if n != "someone"), given="") \
            or self.directory.past.append((time.monotonic(), "user disable", json_copy(self.directory.state)))
        outcome, reason, failed = self.outcome(CREDENTIALS)
        self.assertEqual((outcome, reason), ("FAIL", "assertion_failed"))
        self.assertIn("access_works_before_each_change", failed)
        self.assertIn("temporary login after", failed["other_credentials_keep_working"])

    def test_policy_that_never_works(self):
        self.directory.policy_attach = lambda *_, given: None
        with patch.object(change_steps, "LIMIT_SECONDS", 0.5):
            outcome, _, failed = self.outcome(POLICIES)
        self.assertEqual((outcome, set(failed)), ("FAIL", {"access_works_before_each_change"}))


def json_copy(state):
    import copy
    return copy.deepcopy(state)


class DoubtTests(ChangeTestCase):
    """What proves nothing may neither pass nor be blamed on the product."""

    def once_changed(self, scenario, operation, answer, command, limit=0.8):
        """``answer`` replaces S3's answers from the moment the administrator's command is done."""
        self.directory.after[command] = lambda: self.stub.answers.update({operation: answer})
        self.addCleanup(self.stub.answers.clear)
        with patch.object(change_steps, "LIMIT_SECONDS", limit):
            return self.outcome(scenario)

    def test_faults_and_lost_answers_are_never_refusals(self):
        for answer in ((503, "SlowDown", None), lambda h: drop(h) if self.user_is(h, "avf-chg-") else None):
            with self.subTest(answer=answer):
                outcome, reason, failed = self.once_changed(POLICIES, "GetObject", answer, "policy detach")
                self.assertEqual((outcome, failed), ("INCONCLUSIVE", {}))
                self.assertEqual(self.report["scenarios"][0]["assertions"], [])
                self.assertEqual(self.report["run"]["identity_cleanup"], "CONFIRMED")
                self.setUp()

    def test_a_refusal_for_another_reason_does_not_count(self):
        def other(handler):
            return (send(handler, 403, error("InvalidAccessKeyId")) or "handled") if self.user_is(handler, "avf-chg-") else None
        outcome, _, failed = self.once_changed(POLICIES, "GetObject", other, "policy detach")
        self.assertEqual((outcome, failed), ("INCONCLUSIVE", {}))

    def test_refusal_of_everyone_is_not_the_change(self):
        def everyone(handler):
            return (send(handler, 403, error("AccessDenied")) or "handled") if self.user_is(handler, "avf-") else None
        outcome, reason, failed = self.once_changed(POLICIES, "GetObject", everyone, "policy detach")
        self.assertEqual((outcome, reason, failed), ("INCONCLUSIVE", "unrelated_user_was_refused_too", {}))

    def test_access_that_comes_back_is_not_over(self):
        """Refused at first, then accepted by another server, again and again."""
        calls = []

        def sometimes(handler):
            if not self.user_is(handler, "avf-chg-"):
                return None
            calls.append(1)
            if len(calls) % 9:
                return None
            bucket, _, key = handler.path.lstrip("/").partition("/")
            return send(handler, 200, self.stub.objects[bucket, key][0], {"ETag": '"x"'}) or "handled"
        outcome, _, failed = self.once_changed(POLICIES, "GetObject", sometimes, "policy detach")
        self.assertEqual(outcome, "FAIL")
        self.assertIn("still accepted", failed["withdrawn_policy_ends_access"])

    def test_every_request_uses_a_new_connection(self):
        seen = []
        real = self.stub.GetObject
        self.stub.GetObject = lambda handler, bucket, key, body: seen.append((handler.client_address, key)) or real(handler, bucket, key, body)
        self.outcome(POLICIES)
        watched = [address for address, key in seen if key.endswith(("kept.txt", "control.txt"))]
        self.assertGreater(len(watched), 50)
        self.assertGreater(len(set(watched)), len(watched) * 0.95)

    def test_other_lists_that_changed(self):
        self.directory.after["user disable"] = lambda: self.directory.state["people"].setdefault("newcomer", {"secret": "x", "status": "enabled", "policies": []})
        result = self.run_change(CREDENTIALS)
        self.assertEqual((result["observed_test_outcome"], result["reason"], result["identity_cleanup"]),
                         ("INCONCLUSIVE", "other_users_changed_or_not_compared", "CONFIRMED"))
        self.assertTrue(all(a["passed"] for a in result["assertions"]))
        self.assertEqual(self.ended()[0], 0)
        self.assertNotIn("newcomer", (self.engine_used.output_dir / "run.json").read_text())

    def test_lists_that_cannot_be_compared(self):
        """At the start they could be read, at the end never. That is no fact about the product either."""
        self.directory.answers["policy list"] = [None] + ["no answer"] * 9
        self.assertEqual(self.outcome(POLICIES)[:2], ("INCONCLUSIVE", "other_users_changed_or_not_compared"))

    def test_lists_that_need_another_look(self):
        self.directory.answers["policy list"] = [None, "no answer"]
        self.assertEqual(self.outcome(POLICIES)[0], "PASS")

    def test_changed_lists_never_hide_a_failure(self):
        self.directory.answers["policy list"] = [None] + ["no answer"] * 9
        self.directory.stale = {("key", "policy detach")}
        with patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            self.assertEqual(self.outcome(POLICIES)[:2], ("FAIL", "assertion_failed"))

    def test_refusal_of_everyone_is_no_loss_of_an_untouched_credential(self):
        def everyone(handler):
            return (send(handler, 403, error("AccessDenied")) or "handled") if self.user_is(handler, "avf-") else None
        self.assertEqual(self.once_changed(CREDENTIALS, "GetObject", everyone, "accesskey disable"),
                         ("INCONCLUSIVE", "unrelated_user_was_refused_too", {}))

    def test_untouched_credential_that_ends_in_an_unknown_way(self):
        """It worked once after the change, then never again."""
        seen = []

        def unknown(handler):
            if not handler.headers.get("x-amz-security-token"):
                return None
            seen.append(1)
            return None if len(seen) < 3 else send(handler, 403, error("AccountDisabled")) or "handled"
        outcome, _, failed = self.once_changed(CREDENTIALS, "GetObject", unknown, "accesskey disable")
        self.assertEqual((outcome, failed, self.report["scenarios"][0]["assertions"]), ("INCONCLUSIVE", {}, []))

    def test_tenant_a_without_a_clear_answer(self):
        """Then nobody knows whether only the changed user was refused."""
        outcome, reason, failed = self.once_changed(
            POLICIES, "GetObject", lambda h: (send(h, 503, error("SlowDown")) or "handled") if self.user_is(h, "avf-tenant-a") else None, "policy detach")
        self.assertEqual((outcome, reason, failed), ("INCONCLUSIVE", "connectivity_failure", {}))
        self.assertEqual(self.report["scenarios"][0]["assertions"], [])

    def test_credential_that_never_works(self):
        """After any change it would look as if it was refused because of that."""
        real = Directory.policies_of
        with patch.object(Directory, "policies_of", lambda d, who: {"Statement": []} if d.of(who)[1] == "temporary" else real(d, who)), \
                patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            _, _, failed = self.outcome(POLICIES)
        self.assertIn("temporary login: AccessDenied", failed["access_works_before_each_change"])

    def test_untouched_credential_that_is_refused_once(self):
        """Still a failure, but the report does not say that it stopped."""
        seen = []

        def once(handler):
            if handler.headers.get("x-amz-security-token"):
                seen.append(1)
                if len(seen) == 2:
                    return send(handler, 403, error("InvalidAccessKeyId")) or "handled"
        outcome, _, failed = self.once_changed(CREDENTIALS, "GetObject", once, "accesskey disable")
        self.assertEqual((outcome, set(failed)), ("FAIL", {"other_credentials_keep_working"}))
        self.assertIn("worked again later", failed["other_credentials_keep_working"])

    def test_groups_right_is_not_judged_while_the_users_own_remains(self):
        self.directory.stale = {("user", "policy detach")}
        with patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            outcome, _, failed = self.outcome(GROUPS)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("withdrawn_policy_ends_access", failed)
        self.assertNotIn("group_permission_works", [a["name"] for a in self.report["scenarios"][0]["assertions"]])

    def test_refused_requests_that_took_effect(self):
        def put(handler):
            if self.user_is(handler, "avf-chg-") and "/avf-" in handler.path and "new-" in handler.path:
                bucket, _, key = handler.path.partition("?")[0].lstrip("/").partition("/")
                self.stub.objects[bucket, key] = (b"x", {k.lower(): v for k, v in handler.headers.items() if k.lower().startswith("x-amz-meta-")})
                return send(handler, 403, error("AccessDenied")) or "handled"

        def delete(handler):
            if self.user_is(handler, "avf-chg-"):
                bucket, _, key = handler.path.partition("?")[0].lstrip("/").partition("/")
                self.stub.objects.pop((bucket, key))
                return send(handler, 403, error("AccessDenied")) or "handled"
        for operation, answer in (("PutObject", put), ("DeleteObject", delete)):
            with self.subTest(operation):
                _, _, failed = self.once_changed(POLICIES, operation, answer, "policy detach", limit=4)
                self.assertRegex(failed["refused_credentials_changed_nothing"], f"{operation}: (?!worked)")
                self.setUp()

    def test_user_right_that_never_worked(self):
        """The group's Deny can only win against it if it is there."""
        real = Directory.policy_attach
        self.directory.policy_attach = lambda name, option, to, given: real(self.directory, name, option, to, given) if option == "--group" else None
        with patch.object(change_steps, "LIMIT_SECONDS", 0.8):
            outcome, _, failed = self.outcome(GROUPS)
        self.assertEqual((outcome, set(failed)), ("FAIL", {"access_works_before_each_change"}))

    def test_file_that_changed(self):
        def damage():
            for name, (_, labels) in list(self.stub.objects.items()):
                if name[1].endswith("kept.txt"):
                    self.stub.objects[name] = (b"other", labels)
        self.directory.after["policy detach"] = damage
        self.assertIn("the file is different", self.outcome(POLICIES)[2]["refused_credentials_changed_nothing"])

    def test_tool_of_another_cluster(self):
        real = IdentityControl.ask
        with patch.object(IdentityControl, "ask", lambda *a: {**real(*a), "cluster_identity": "another"}):
            self.assertEqual(self.run_change(POLICIES)["reason"], "identity_changes_not_as_planned")
        self.assertEqual(self.ended()[0], 0)
        self.nothing_left()

    def test_link_refused_with_status_400(self):
        from aistor_validation.errors import PermissionDenied, ProductError
        for code, kind in (("ExpiredToken", PermissionDenied), ("MalformedPolicy", ProductError)):
            fake = type("S3", (), {"use_link": lambda *_, code=code: {"status": 400, "body": error(code)}})()
            with self.assertRaises(kind):
                change_steps._read_by_link(fake, "b", "k", "s")

    def test_a_write_without_an_answer_may_still_come(self):
        """The poll file then stays "delete intended" until its bucket is gone."""
        lost = []

        def lose(handler):  # one, among many that are refused
            if len(self.directory.past) > 1 and self.directory.past[-1][1] == "policy create" and not lost \
                    and self.user_is(handler, "avf-chg-") and "poll.txt" in handler.path:
                lost.append(handler.path)
                return drop(handler)
        self.stub.answers["PutObject"] = lose
        self.assertEqual(self.outcome(POLICIES)[0], "PASS")
        self.assertEqual(len(lost), 1)
        polls = [r for r in self.engine_used.registry.ordered_records() if r["name"].endswith("poll.txt")]
        self.assertTrue(polls and all("unanswered_change_utc" in r for r in polls), polls)

    def test_user_that_reaches_too_much(self):
        self.stub.holes = set()
        self.stub.answers["ScopeCheck"] = lambda h: (send(h, 404) or "handled") if self.user_is(h, "avf-chg-") else None
        outcome, _, failed = self.outcome(POLICIES)
        self.assertEqual((outcome, failed), ("INCONCLUSIVE", {}))


class TroubleTests(ChangeTestCase):
    """The run or the tool stops in between."""

    def test_the_run_needs_a_waiting_tool(self):
        with self.assertRaises(RunConflict):
            self.tenant_engine(GROUPS).run()
        with self.assertRaises(RunConflict):
            self.tenant_engine(GROUPS, identity=IdentityControl(self.memory / "none")).run()
        _, control = self.start()
        with self.assertRaises(RunConflict):
            self.tenant_engine("IAM-TEN-002", identity=control).run()
        self.process.kill()
        self.process.wait()
        with self.assertRaises(RunConflict):
            self.tenant_engine(GROUPS, identity=control).run()
        self.assertEqual(self.stub.requests, [])

    def test_failed_step(self):
        """Refused or unclear: nothing about the product, and everything goes."""
        for command, code in (("user add", "XMinioAdminInvalidArgument"), ("policy attach", "no answer"), ("policy detach", "+InternalError"),
                              ("accesskey create", "+no answer"), ("policy create", "+no answer")):
            with self.subTest(command=command, code=code):
                self.directory.answers = {command: [code]}
                nothing = command in ("user add", "policy create")  # then the run has made nothing yet
                outcome, reason, failed = self.outcome(POLICIES, cleanup="NOT_REQUIRED" if nothing else "SUCCEEDED")
                self.assertEqual((outcome, reason, failed), ("INCONCLUSIVE", "identity_changes_not_as_planned", {}))
                self.assertEqual(self.tool_code, 1)
                self.assertEqual(self.report["run"]["identity_cleanup"], "NOT_CONFIRMED")
                self.assertIn("--finish", render_html(self.report))

    def test_mc_that_hangs(self):
        self.directory.answers = {"policy attach": ["hangs"]}
        self.assertEqual(self.outcome(POLICIES, "--answer-seconds", "1")[:2], ("INCONCLUSIVE", "identity_changes_not_as_planned"))

    def test_time_is_up(self):
        self.assertEqual(self.outcome(GROUPS, "--max-seconds", "2")[:2], ("INCONCLUSIVE", "identity_changes_not_as_planned"))

    def test_tool_that_is_killed_while_access_is_watched(self):
        """Nothing it leaves behind may count, and the report says what to do."""
        self.killed = True
        self.directory.after["policy detach"] = lambda: __import__("threading").Timer(0.3, self.process.kill).start()
        with patch.object(change_steps, "QUIET_SECONDS", 2.0), patch.object(identity, "STEP_SECONDS", 5):
            result = self.run_change(POLICIES)
        self.assertEqual((result["observed_test_outcome"], result["reason"], result["identity_cleanup"]),
                         ("INCONCLUSIVE", "identity_changes_not_as_planned", "NOT_CONFIRMED"))
        self.assertEqual(result["assertions"], [])
        self.process.wait()
        self.assertEqual(self.ended(self.start(finish=True, ready=False)[0])[0], 0)
        self.nothing_left()

    def test_cleanup_is_no_fault_of_the_product(self):
        """The tool ends while access is watched, or while refused requests are tried. All refusals after that are its own."""
        def stop_and_wait():
            self.process.send_signal(signal.SIGTERM)
            deadline = time.monotonic() + 10
            while len(self.directory.state["people"]) > 1 and time.monotonic() < deadline:
                time.sleep(0.05)
        for scenario, command, operation in ((CREDENTIALS, "accesskey disable", "GetObject"), (POLICIES, "policy detach", "DeleteObject")):
            with self.subTest(operation):
                done = []

                def first(handler):
                    if "avf-chg-" in handler.headers.get("Authorization", "") and not done and "poll" not in handler.path:
                        done.append(stop_and_wait())
                self.directory.after[command] = lambda: self.stub.answers.update({operation: first})
                self.assertEqual(self.outcome(scenario), ("INCONCLUSIVE", "identity_changes_not_as_planned", {}))
                self.setUp()

    def test_right_that_the_cleanup_gives_back(self):
        """It takes the user out of the group first. For a moment the group's Deny is gone, but the user's own policy still works."""
        held = []

        def hold(handler):
            if "avf-chg-" in handler.headers.get("Authorization", "") and not held:
                held.append(1)
                self.process.send_signal(signal.SIGTERM)
                deadline = time.monotonic() + 10
                while any(g["members"] and n.startswith("avf-") for n, g in self.directory.state["groups"].items()) and time.monotonic() < deadline:
                    time.sleep(0.01)
        self.directory.after["policy attach"] = lambda: self.stub.answers.update(
            {"DeleteObject": hold} if any("no-delete" in str(call[1]) for call in self.directory.calls if call[0] == "policy attach") else {})
        self.directory.after["group remove"] = lambda: time.sleep(1)
        self.assertEqual(self.outcome(GROUPS), ("INCONCLUSIVE", "identity_changes_not_as_planned", {}))
        self.assertTrue(held)

    def end_the_tool(self, handler):
        """Until its user is gone. Then an answer that nobody knows."""
        self.process.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 10
        while len(self.directory.state["people"]) > 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        return send(handler, 400, error("SomethingNew")) or "handled"

    def test_unknown_answer_after_the_tool_ended(self):
        """The product may answer whatever it likes about a user that the tool has removed."""
        for scenario, operation, command in ((POLICIES, "GetObject", "policy detach"), (POLICIES, "AssumeRole", "accesskey create"),
                                             (POLICIES, "CreateMultipartUpload", "policy attach")):
            with self.subTest(operation):
                done = []

                def ends(handler):
                    if not done and (operation != "GetObject" or self.user_is(handler, "avf-chg-")):
                        done.append(1)
                        return self.end_the_tool(handler)
                self.directory.after[command] = lambda: self.stub.answers.update({operation: ends})
                self.assertEqual(self.outcome(scenario), ("INCONCLUSIVE", "identity_changes_not_as_planned", {}))
                self.assertTrue(done)
                self.setUp()

    def test_earlier_failure_stays_when_the_tool_ends(self):
        """The deletes still work after the withdrawal, and then the tool ends."""
        done = []

        def deletes(handler):
            if self.user_is(handler, "avf-chg-") and "target-" in handler.path:
                done.append(1)
                if len(done) == 2:
                    return self.end_the_tool(handler)
                bucket, _, key = handler.path.partition("?")[0].lstrip("/").partition("/")
                self.stub.objects.pop((bucket, key))
                return send(handler, 204) or "handled"
        self.directory.after["policy detach"] = lambda: self.stub.answers.update({"DeleteObject": deletes})
        outcome, _, failed = self.outcome(POLICIES)
        self.assertEqual((outcome, set(failed), len(done)), ("FAIL", {"refused_credentials_changed_nothing"}, 2))

    def test_slow_step_does_not_leave_the_user_there(self):
        """The run gives up, but still asks the tool to end."""
        self.directory.after["policy attach"] = lambda: time.sleep(2)
        with patch.object(identity, "STEP_SECONDS", 1):
            result = self.run_change(POLICIES)
        self.assertEqual((result["reason"], result["identity_cleanup"]), ("identity_changes_not_as_planned", "NOT_CONFIRMED"))
        started = time.monotonic()
        self.assertEqual(self.ended()[0], 0)
        self.assertLess(time.monotonic() - started, 20)
        self.nothing_left()

    def test_reconcile_says_what_to_look_at(self):
        self.assertIn("Ctrl-C", checks_by_hand({"identity_cleanup": "NOT_CONFIRMED"}))
        self.assertIsNone(checks_by_hand({"identity_cleanup": "CONFIRMED"}))

    def test_cancelled_run_ends_everything(self):
        self.directory.after["group add"] = lambda: self.engine_used.request_cancel()
        self.assertEqual(self.outcome(GROUPS)[:2], ("INCONCLUSIVE", "run_cancelled"))
        self.assertEqual((self.tool_code, self.report["run"]["identity_cleanup"]), (0, "CONFIRMED"))

    def test_interrupted_run_asks_for_the_end_and_can_be_reconciled(self):
        def interrupt(*_):
            raise KeyboardInterrupt
        with patch.object(change_steps._Changed, "until_quiet", interrupt), self.assertRaises(KeyboardInterrupt):
            self.run_change(POLICIES)
        self.ended()
        self.nothing_left()
        self.assertEqual(self.tenant_engine(POLICIES).reconcile_and_cleanup(0)[0], "SUCCEEDED")
        self.assertEqual((self.stub.buckets, self.stub.objects), ({}, {}))
        self.assertEqual(self.check_files()["run"]["identity_cleanup"], "NOT_CONFIRMED")

    def test_cleanup_that_fails_is_never_a_pass(self):
        self.directory.answers = {"group remove": [None] + ["XMinioAdminInvalidArgument"] * 99}
        result = self.run_change(GROUPS)
        code, said = self.ended()
        self.assertEqual((code, result["observed_test_outcome"], result["reason"]), (3, "INCONCLUSIVE", "identity_changes_not_as_planned"))
        self.assertIn("MAY STILL BE THERE", said)
        self.assertEqual(self.check_files()["run"]["identity_cleanup"], "NOT_CONFIRMED")
        self.assertEqual(self.start(ready=False)[0].wait(15), 2)  # first the rest must go
        self.assertIn("--finish", self.ended()[1])
        self.directory.answers = {}
        self.assertEqual(self.ended(self.start(finish=True, ready=False)[0])[0], 0)
        self.nothing_left()


class ToolTests(ChangeTestCase):
    def test_kill_at_any_step_and_finish(self):
        """Whatever the tool was doing, --finish removes exactly what it made."""
        self.killed = True
        steps = ("join-group", "give-group-full", "give-user-full", "new-key", "disable-key", "new-key", "disable-user")
        for count in range(len(steps) + 1):
            with self.subTest(count):
                process, control = self.start()
                control.login(control.ask("create"))
                for step in steps[:count]:
                    control.ask(step)
                process.kill()
                process.wait()
                self.assertFalse(control.is_ready())
                self.assertEqual(self.ended(self.start(finish=True, ready=False)[0])[0], 0)
                self.nothing_left()
        self.assertEqual(self.ended(self.start(finish=True, ready=False)[0]), (0, "nothing is left behind\n"))

    def test_kill_in_the_middle_of_a_command(self):
        self.killed = True
        for command in ("policy create", "user add", "accesskey create", "group add"):
            with self.subTest(command):
                process, control = self.start()
                self.directory.after[command] = lambda: process.kill()
                with patch.object(identity, "STEP_SECONDS", 1), self.assertRaises(IdentityNotAsPlanned):
                    for step in ("create", "join-group", "new-key"):
                        control.ask(step)
                self.directory.after.clear()
                process.wait()
                self.assertTrue(list(self.records.glob("*.json")))
                self.assertEqual(self.ended(self.start(finish=True, ready=False)[0])[0], 0)
                self.nothing_left()

    def test_signals_remove_everything(self):
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
            for during in (None, "policy create"):
                with self.subTest(number=number, during=during):
                    process, control = self.start()
                    if during:
                        self.directory.after[during] = lambda: process.send_signal(number)
                    with contextlib.suppress(IdentityNotAsPlanned) if during else contextlib.nullcontext():
                        control.ask("create")
                    if not during:
                        process.send_signal(number)
                    self.assertEqual(self.ended()[0], 1)
                    self.directory.after.clear()
                    self.assertTrue((self.control_directory / "ended.early").exists())
                    self.nothing_left()

    def test_ctrl_c_does_not_reach_mc(self):
        """The terminal sends it to the whole group of processes. The command in progress must still get its answer."""
        process, control = self.start()
        self.directory.after["policy create"] = lambda: (os.killpg(process.pid, signal.SIGINT), time.sleep(0.3))
        with contextlib.suppress(IdentityNotAsPlanned):
            control.ask("create")
        code, said = self.ended()
        self.assertEqual(code, 1)
        self.assertIn("made: create", said)
        self.assertNotIn("no clear answer", said)
        self.nothing_left()

    def test_policy_that_is_still_in_use(self):
        """mc then ends without an error code, so its answer decides."""
        changes = self.changes()
        self.directory.state["policies"][f"{changes.name}-full"] = {"Statement": []}
        self.directory.state["people"]["someone"]["policies"] = [f"{changes.name}-full"]
        with self.path(), self.assertRaisesRegex(tool.Failed, "XMinioIAMPolicyInUse"):
            changes.mc("policy", "remove", "lab-a", f"{changes.name}-full")

    def test_removed_but_still_there(self):
        """The commands succeed, but one thing stays."""
        changes = self.changes()
        self.directory.state["policies"][f"{changes.name}-full"] = {"Statement": []}
        self.directory.policy_remove = lambda name, given: None
        with self.path(), self.assertRaisesRegex(tool.Failed, "still there"):
            changes.remove()

    def changes(self):
        return tool.Changes("lab-a", "fake-deployment-a", "0123456789", 0, 20)

    def path(self):
        return patch.dict(os.environ, {"PATH": f"{self.files / 'bin'}:{os.environ['PATH']}"})

    def test_only_its_own_names(self):
        self.outcome(GROUPS)
        self.outcome(CREDENTIALS)
        for command, arguments, given in self.directory.calls:
            if command not in ("user list", "group list", "policy list"):
                named = [a for a in (*arguments, *given.split()[:1]) if not a.startswith(("-", "{")) and not re.fullmatch(r"\d+s", a)]
                self.assertTrue(named and all(re.fullmatch(r"avf-chg-[0-9a-f]{10}(\d\d|-full|-no-delete)?", a) for a in named), (command, arguments))
            self.assertNotRegex(" ".join(arguments), r"[0-9a-f]{40}")  # no secret on a command line

    def test_policies_cover_one_bucket_and_no_administration(self):
        for kind in (tool.FULL, tool.READ_ONLY, tool.NO_DELETE):
            for statement in tool.policy(kind, "0123456789")["Statement"]:
                self.assertTrue(all(a.startswith("s3:") and "*" not in a for a in statement["Action"]))
                self.assertTrue(all(r.startswith("arn:aws:s3:::avf-chg-0123456789-*") for r in statement["Resource"]))
        with self.assertRaises(ValueError):
            tool.policy("other", "0123456789")

    def test_name_that_is_taken(self):
        for where, name in (("people", ""), ("groups", ""), ("policies", "-full"), ("policies", "-no-delete")):
            with self.subTest(where=where, name=name):
                taken = {}

                def occupy(real=self.directory.mc, where=where, name=name):
                    def mc(asked):
                        found = re.search(r"avf-chg-[0-9a-f]{10}", json.dumps(asked))
                        if found and not taken:
                            taken["name"] = found[0] + name
                            self.directory.state[where][taken["name"]] = {"secret": "x", "status": "enabled", "policies": [], "members": [], "Statement": []}
                        return real(asked)
                    return mc
                with patch.object(self.directory, "mc", occupy()):
                    _, control = self.start()
                    with self.assertRaises(IdentityNotAsPlanned):
                        control.ask("create")
                    self.assertIn("a name is taken", self.ended()[1])
                self.assertIn(taken["name"], self.directory.state[where])  # someone else's, so it stays
                del self.directory.state[where][taken["name"]]
                self.nothing_left()

    def test_wrong_requests(self):
        for wanted in ("01.join-group.wanted", "01.finish.wanted", "01.rm-everything.wanted", "02.create.wanted"):
            with self.subTest(wanted):
                _, control = self.start()
                if wanted.startswith("02"):
                    control.ask("create")
                (self.control_directory / wanted).touch()
                self.assertEqual(self.ended()[0], 1)
                self.assertTrue((self.control_directory / "ended.early").exists())
                self.nothing_left()
        with self.assertRaises(ValueError):
            IdentityControl(self.memory).ask("rm-everything")

    def refused_start(self, *extra, **options):
        code, said = self.ended(self.start(*extra, ready=False, **options)[0])
        self.assertEqual((code, self.directory.calls), (2, []), said)
        return said

    def test_refused_starts(self):
        self.assertIn("in memory", self.refused_start(control=self.files / "control"))
        self.assertIn("alias", self.refused_start(cluster="lab-b"))
        self.refused_start("--max-seconds", "99999")
        self.refused_start(control=self.memory)  # it exists
        self.write_profile("another-cluster")
        self.assertIn("does not lead to", self.refused_start())
        self.write_profile()
        profile = json.loads((self.files / "profile.json").read_text())
        del profile["environment"]["clusters"][0]["disposable_attestation"]
        profile["environment"]["environment_disposition"] = "PRESERVATION_REQUIRED"
        (self.files / "profile.json").write_text(json.dumps(profile))
        self.refused_start()

    def test_only_one_at_a_time(self):
        self.start()
        first = self.process
        self.assertIn("runs already", self.refused_start())
        self.assertIn("runs already", self.refused_start(finish=True))
        first.send_signal(signal.SIGTERM)
        first.wait(10)

    def test_damaged_record(self):
        good = {"schema_version": 1, "cluster": "lab-a", "identity": "fake-deployment-a", "ident": "0123456789", "keys": 0}
        self.records.mkdir(mode=0o700)
        for damage in ({"ident": "0123456789*"}, {"ident": "../x"}, {"keys": -1}, {"keys": "1"}, {"more": 1}, {"schema_version": 2}):
            with self.subTest(damage):
                (self.records / "lab-a.json").write_text(json.dumps({**good, **damage}))
                self.assertIn("record cannot be used", self.refused_start(finish=True))
        for other in ({"cluster": "lab-b"}, {"identity": "another"}):  # what it names is still there, on the other cluster
            (self.records / "lab-a.json").write_text(json.dumps({**good, **other}))
            self.assertIn("another cluster", self.refused_start(finish=True))
            self.assertTrue((self.records / "lab-a.json").exists())
        (self.records / "lab-a.json").write_text(json.dumps({**good, "identity": "another-cluster"}))
        self.write_profile("another-cluster")
        self.assertIn("does not lead to", self.refused_start(finish=True))

    def test_someone_else_in_the_group_stays(self):
        _, control = self.start()
        ident = control.login(control.ask("create")).access_key
        control.ask("join-group")
        self.directory.state["groups"][ident]["members"].append("someone")
        with patch.object(identity, "FINISH_SECONDS", 30), self.assertRaises(IdentityNotAsPlanned):
            control.finish()
        self.assertEqual(self.ended()[0], 3)
        self.assertIn("someone", self.directory.state["groups"][ident]["members"])

    def test_late_effect_of_an_unclear_command_is_removed(self):
        """The policy appears a second time after everything was removed."""
        _, control = self.start("--late-seconds", "6")
        ident = control.login(control.ask("create")).access_key
        self.directory.answers["policy attach"] = ["no answer"]
        self.directory.after["user remove"] = lambda: __import__("threading").Timer(
            4, lambda: self.directory.state["policies"].update({f"{ident}-full": {"Statement": []}})).start()
        with contextlib.suppress(IdentityNotAsPlanned):
            control.ask("give-user-full")
        self.assertEqual(self.ended()[0], 1)
        time.sleep(4)
        self.nothing_left()

    def test_late_effect_of_an_unclear_answer_during_the_cleanup(self):
        _, control = self.start("--late-seconds", "9")
        ident = control.login(control.ask("create")).access_key
        self.directory.answers["user remove"] = ["+no answer"]
        self.directory.after["user remove"] = lambda: __import__("threading").Timer(
            7, lambda: self.directory.state["policies"].update({f"{ident}-full": {"Statement": []}})).start()
        self.assertEqual(control.finish(), "same")
        self.assertEqual(self.ended()[0], 0)
        time.sleep(1.5)
        self.nothing_left()

    def test_unknown_answer_is_not_absence(self):
        """Neither before the create, nor at the end."""
        for command in ("user info", "group info", "policy info"):
            for code in ("AccessDenied", "XMinioAdminNoSuchAccessKey", "no answer"):
                with self.subTest(command=command, code=code):
                    self.directory.answers = {command: [code]}
                    _, control = self.start()
                    with self.assertRaises(IdentityNotAsPlanned):
                        control.ask("create")
                    self.assertEqual(self.ended()[0], 1)
                    self.assertNotIn("policy create", [call[0] for call in self.directory.calls])
        self.directory.answers = {}
        changes = self.changes()
        with self.path():
            for code in ("AccessDenied", "no answer"):
                self.directory.answers = {"policy info": [code] * 9}
                with self.assertRaises(tool.Failed):
                    changes.remove()

    def test_answer_about_another_name(self):
        changes = self.changes()
        self.directory.user_info = lambda name, given: {"accessKey": "someone"}
        with self.path(), self.assertRaisesRegex(tool.Failed, "not clear"):
            changes.exists("user", changes.name)

    def test_the_end_is_told_before_anything_is_removed(self):
        _, control = self.start()
        control.ask("create")
        seen = []
        self.directory.after["user remove"] = lambda: seen.append((self.control_directory / "ended.early").exists())
        self.process.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended()[0], 1)
        self.assertEqual(seen, [True])
        with tempfile.TemporaryDirectory() as directory, open(Path(directory) / "ready", "w+b") as alive:
            tool.say_early(Path(directory) / "missing", alive)  # the file cannot be made, so the lock has to go
            self.assertTrue(alive.closed)

    def test_key_that_stays(self):
        _, control = self.start()
        control.login(control.ask("create"))
        control.ask("new-key")
        self.directory.accesskey_remove = lambda name, given: None
        self.process.send_signal(signal.SIGTERM)
        code, said = self.ended()
        self.assertEqual(code, 3)
        self.assertIn("a key is still there", said)

    def test_key_that_outlives_its_user(self):
        """AIStor lists nothing for a user that is gone, so only a request with the key's name finds it."""
        for goes in (True, False):
            with self.subTest(goes):
                _, control = self.start()
                control.login(control.ask("create"))
                for step in ("new-key", "new-key", "remove-user"):
                    control.ask(step)
                alive = {f"avf-chg-{control.ident}{n}" for n in ("01", "02")}

                def remove(name, given):
                    if name not in alive:
                        raise KeyError("XMinioInvalidIAMCredentials")
                    if goes:
                        alive.remove(name)
                self.directory.accesskey_remove = remove
                self.process.send_signal(signal.SIGTERM)
                self.assertEqual((self.ended()[0], len(alive)), (1, 0) if goes else (3, 2))
                self.setUp()

    def test_key_that_only_one_answer_calls_missing(self):
        """That code could mean something else, so the second question decides."""
        changes = tool.Changes("lab-a", "fake-deployment-a", "0123456789", 1, 20)
        self.directory.accesskey_info = lambda name, given: {"accessKey": name}
        with self.path(), self.assertRaisesRegex(tool.Failed, "still there"):
            changes.remove()

    def test_alias_that_moves_while_the_tool_runs(self):
        """On another cluster every name is absent. That says nothing about the user on the first one."""
        for when in ("before the cleanup", "during it", "during the last look"):
            with self.subTest(when):
                _, control = self.start()
                control.ask("create")

                def move():
                    self.stub.deployment_id = "another"
                    self.directory.state.update(people={}, groups={}, policies={})
                real, looks = Directory.accesskey_list, []
                if when == "during the last look":  # each look asks for this list twice
                    self.directory.accesskey_list = lambda user, given: (looks.append(1), len(looks) == 3 and move()) and real(self.directory, user, given)
                elif when == "during it":
                    self.directory.after["user remove"] = move
                else:
                    move()
                self.process.send_signal(signal.SIGTERM)
                code, said = self.ended()
                self.assertEqual(code, 3)
                self.assertNotIn("everything is removed", said)
                self.assertTrue(list(self.records.glob("*.json")))
                self.setUp()

    def test_no_step_on_another_cluster(self):
        """What is made there would stay: the cleanup looks at the first cluster."""
        for step in ("create", "new-secret", "make-full-read-only"):
            with self.subTest(step):
                _, control = self.start()
                if step != "create":
                    control.ask("create")
                before = json.dumps(self.directory.state, default=sorted)
                self.stub.deployment_id = "another"
                asked = len(self.directory.calls)
                with self.assertRaises(IdentityNotAsPlanned):
                    control.ask(step)
                self.assertEqual((json.dumps(self.directory.state, default=sorted), self.directory.calls[asked:]), (before, []))
                self.stub.deployment_id = "fake-deployment-a"
                self.assertEqual(self.ended()[0], 1)
                self.nothing_left()
                self.setUp()

    def test_cleanup_sends_nothing_to_another_cluster(self):
        self.stub.deployment_id = "another"
        with self.path(), self.assertRaisesRegex(tool.Failed, "does not lead"):
            self.changes().remove()
        self.assertEqual(self.directory.calls, [])

    def test_other_answers_do_not_mean_that_a_key_is_gone(self):
        """Clear or not: only the code for a missing key counts, for each of the two questions."""
        changes = tool.Changes("lab-a", "fake-deployment-a", "0123456789", 1, 20)
        for command, other in (("accesskey remove", "XMinioAdminNoSuchAccessKey"), ("accesskey info", "XMinioInvalidIAMCredentials")):
            for code in ("AccessDenied", "no answer", other):
                with self.subTest(command=command, code=code), self.path():
                    self.directory.answers = {command: [code]}
                    self.assertRaises(tool.Failed, changes.remove)
        with self.path():
            changes.remove()

    def finish_in_no_time(self, late, **changed):
        """How long it tried, with a clock that only moves when it sleeps."""
        changes, clock = self.changes(), [0.0]
        for name, value in changed.items():
            setattr(changes, name, value)
        with patch.object(tool.time, "monotonic", lambda: clock[0]), patch.object(tool.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s)), \
                patch.object(tool, "say", lambda *_: None):
            return changes.finish(late), clock[0]

    def test_when_it_gives_up(self):
        def fails():
            raise tool.Failed("no")
        done, seconds = self.finish_in_no_time(180, remove=fails)
        self.assertTrue(not done and 360 <= seconds < 400, seconds)
        made = iter(range(10 ** 6))
        with patch.object(tool.Changes, "made", property(lambda _: next(made), lambda *_: None), create=True):  # there is always more to remove
            done, seconds = self.finish_in_no_time(180, remove=lambda: None)
        self.assertTrue(not done and 730 <= seconds < identity.FINISH_SECONDS, seconds)

    def test_something_that_comes_back_does_not_hold_the_tool(self):
        _, control = self.start()
        name = control.login(control.ask("create")).access_key + "-full"
        real = self.directory.policy_remove
        self.directory.policy_remove = lambda asked, given: None if asked == name else real(asked, given)
        self.assertRaises(IdentityNotAsPlanned, control.finish)  # soon, not after the 15 minutes that it may take
        self.assertTrue((self.control_directory / "ended.early").exists())
        self.assertEqual(self.ended()[0], 3)

    def test_keys_end_by_themselves(self):
        _, control = self.start()
        control.ask("create")
        control.ask("new-key")
        call = next(arguments for command, arguments, _ in self.directory.calls if command == "accesskey create")
        self.assertEqual(call[call.index("--expiry-duration") + 1], "7200s")

    def test_answer_about_a_new_key_is_checked(self):
        for made in ({"accessKey": "another", "secretKey": "s" * 20}, {"secretKey": "s" * 20}, {"accessKey": "avf-chg-012345678901"}):
            changes = self.changes()
            self.directory.accesskey_create = lambda *_, given, made=made: made
            with self.subTest(made), self.path(), self.assertRaisesRegex(tool.Failed, "not confirmed"):
                changes.new_key()

    def test_test_that_asks_for_nothing_more(self):
        """It was killed. The tool does not wait until its whole time is up."""
        _, control = self.start("--wait-seconds", "3")
        control.ask("create")
        time.sleep(2)
        control.ask("join-group")  # each request starts the waiting anew
        time.sleep(2)
        self.assertTrue(control.is_running())
        code, said = self.ended()
        self.assertEqual(code, 1)
        self.assertIn("the time is up", said)
        self.nothing_left()

    def test_ctrl_z_does_not_stop_it(self):
        """Sending it proves nothing here: the kernel drops it for a process without a terminal."""
        process, _ = self.start()
        ignored = int(re.search(r"SigIgn:\s*(\w+)", Path(f"/proc/{process.pid}/status").read_text())[1], 16)
        for number in (signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU):
            self.assertTrue(ignored >> (number - 1) & 1, number)

    def test_late_effect_after_a_crash(self):
        """Nobody knows what the killed tool had asked for, so --finish keeps looking."""
        self.killed = True
        process, control = self.start()
        ident = control.login(control.ask("create")).access_key
        process.kill()
        process.wait()
        self.directory.after["user remove"] = lambda: __import__("threading").Timer(
            5, lambda: self.directory.state["policies"].update({f"{ident}-full": {"Statement": []}})).start()
        self.assertEqual(self.ended(self.start("--late-seconds", "7", finish=True, ready=False)[0])[0], 0)
        time.sleep(5)
        self.nothing_left()

    def test_strange_answer_does_not_end_the_cleanup(self):
        """An empty answer that is a success, once."""
        _, control = self.start()
        control.ask("create")
        control.ask("join-group")
        real, calls = self.directory.group_info, []
        self.directory.group_info = lambda name, given: calls.append(1) or ([] if len(calls) == 2 else real(name, given))
        self.process.send_signal(signal.SIGTERM)
        code, said = self.ended()
        self.assertEqual(code, 1)
        self.assertIn("unexpected: IndexError", said)
        self.nothing_left()

    def test_revoking_that_fails_does_not_keep_the_user(self):
        self.directory.answers["accesskey sts-revoke"] = ["no answer"] * 99
        _, control = self.start()
        control.ask("create")
        self.process.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended()[0], 1)
        self.nothing_left()

    def test_second_look_finds_more(self):
        """One server says that a policy is gone, the next one still has it."""
        _, control = self.start()
        name = control.login(control.ask("create")).access_key + "-full"
        real, gone = self.directory.policy_info, []

        def policy_info(asked, given):
            if asked == name and gone and len(gone) < 2:
                gone.append(1)
                self.directory.state["policies"][name] = {"Statement": []}
                raise KeyError("XMinioAdminNoSuchPolicy")
            return real(asked, given)
        self.directory.policy_info = policy_info
        self.directory.after["policy remove"] = lambda: gone or gone.append(1)
        self.process.send_signal(signal.SIGTERM)
        self.assertEqual(self.ended()[0], 1)
        self.nothing_left()

    def test_unknown_code_may_still_take_effect(self):
        changes = self.changes()
        with self.path():
            for code, unclear in (("SomethingNew", True), ("XMinioAdminNoSuchUser", False)):
                self.directory.answers = {"user disable": [code]}
                changes.unclear = False
                with self.assertRaises(tool.Failed) as caught:
                    changes.mc("user", "disable", "lab-a", changes.name)
                self.assertEqual((changes.unclear, caught.exception.code), (unclear, None if unclear else code))

    def test_number_of_keys_is_limited(self):
        changes = tool.Changes("lab-a", "fake-deployment-a", "0123456789", tool.MAX_KEYS, 20)
        with self.path(), self.assertRaisesRegex(tool.Failed, "too many"):
            changes.new_key()
        self.assertEqual(self.directory.calls, [])

    def test_in_memory(self):
        mounts = "/dev/x / xfs rw 0 0\ntmpfs /run tmpfs rw 0 0\n/dev/y /run/disk xfs rw 0 0\n"
        self.assertEqual([tool.in_memory(Path(p), mounts) for p in ("/run/a", "/run", "/run/disk/a", "/runner/a", "/tmp/a")], [True, True, False, False, False])


class CommandTests(test_real_target.RealTargetTestCase):
    """The whole sequence as an operator types it, with one profile, against the https stand-in."""

    def test_probe_confirm_tool_and_run(self):
        directory = self.stub.directory = Directory(self.stub)
        self.add_tenants(limits=test_tenants.test_suite.LIMITS)
        for name, value in FAST.items():
            replaced = patch.object(change_steps, name, value)
            replaced.start()
            self.addCleanup(replaced.stop)
        memory = tempfile.TemporaryDirectory(dir="/dev/shm")
        self.addCleanup(memory.cleanup)
        control, records = Path(memory.name) / "control", self.dir / "records"
        mc = self.dir / "bin/mc"
        mc.parent.mkdir()
        mc.write_text(MC.format(python=sys.executable, url=f"{self.stub.url}/stand-in/admin-mc"))
        mc.chmod(0o755)
        clean = json.dumps(directory.state, default=sorted, sort_keys=True)
        file = self.dir / "confirmation.json"
        run = ("run", "--scenario", POLICIES, "--probe-run", "probe")

        self.assertEqual(self.cli("run", run_id="probe")[0], 0)
        self.assertEqual(self.cli(*run, "--identity-control", control)[0], 2)  # not confirmed
        code, out = self.cli("confirm", "--scenario", POLICIES, "--confirmed-by", "tester", "--confirmation", file)
        self.assertEqual(code, 0, out)
        confirmed = (*run, "--confirmation", file)
        self.assertEqual(self.cli(*confirmed)[0], 2)  # no tool named
        self.assertEqual(self.cli(*confirmed, "--identity-control", control)[0], 2)  # it does not run yet
        self.assertEqual(directory.calls, [])
        process = subprocess.Popen(
            [sys.executable, "-B", str(TOOL), "--profile", str(self.dir / "profile.json"), "--cluster", "lab-a", "--control", str(control),
             "--records", str(records), "--late-seconds", "1"], text=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True,
            env={**os.environ, "PATH": f"{mc.parent}:{os.environ['PATH']}", "SSL_CERT_FILE": self.profile["environment"]["clusters"][0]["ca_bundle"]})
        self.addCleanup(process.stderr.close)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 15
        while not IdentityControl(control).is_ready() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        code, out = self.cli(*confirmed, "--identity-control", control)
        said = process.communicate(timeout=60)[1]
        self.assertEqual((code, process.returncode), (0, 0), (out, said))
        report = self.report()
        self.assertEqual((report["run"]["execution_target"], report["run"]["identity_cleanup"], report["scenarios"][0]["observed_test_outcome"]),
                         ("AISTOR", "CONFIRMED", "PASS"))
        self.assertIn("everything is removed", said)
        self.assertEqual(json.dumps({**directory.state, "off": [], "gone": []}, default=sorted, sort_keys=True), clean)
        self.assertEqual((self.stub.buckets, self.stub.objects, self.stub.uploads), ({}, {}, {}))


setUpModule, tearDownModule = test_real_target.setUpModule, test_real_target.tearDownModule


class AnswerTests(unittest.TestCase):
    def test_answer_that_is_a_link(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "other").write_text("{}")
            os.symlink(Path(directory) / "other", Path(directory) / "01.create.done")
            with self.assertRaises(IdentityNotAsPlanned):
                IdentityControl(directory)._read("01.create.done")

    def test_login_from_the_tool_is_checked(self):
        good = {"ident": "0123456789", "access_key": "avf-chg-0123456789", "secret_key": "s" * 40}
        self.assertEqual(IdentityControl("x").login(good).access_key, good["access_key"])
        self.assertEqual(IdentityControl("x").login({**good, "access_key": "avf-chg-012345678901"}).access_key, "avf-chg-012345678901")
        for damage in ({"ident": "x"}, {"access_key": "avf-runner"}, {"access_key": "avf-chg-1123456789"}, {"secret_key": "short"}, {"secret_key": None}):
            with self.subTest(damage), self.assertRaises(IdentityNotAsPlanned):
                IdentityControl("x").login({**good, **damage})
        control = IdentityControl("x")
        control.login(good)
        with self.assertRaises(IdentityNotAsPlanned):  # later another user
            control.login({"ident": "1123456789", "access_key": "avf-chg-1123456789", "secret_key": "s" * 40})
        self.assertTrue(issubclass(IdentityNotAsPlanned, AdapterError))

    def test_bucket_names(self):
        from aistor_validation.registry import ResourceRegistry
        with tempfile.TemporaryDirectory() as directory:
            registry = ResourceRegistry(Path(directory) / "r.json", "a-run-with-a-long-name-of-its-own")
            registry.initialize("0123456789abcdef" * 2)
            name = f"{registry.change_prefix('0123456789')}files"
            self.assertLessEqual(len(name), 63)
            fields = {"cluster_alias": "a", "cluster_identity": "b", "scenario_id": "c", "created_at_utc": "d"}
            registry.register_intent(resource_type="bucket", name=name, **fields)
            for bad in ("avf-chg-0123456789-other-files", "avf-chg-0123456789-", "avf-chg-012345678-" + registry.prefix[4:] + "files", "avf-chg-x-files"):
                with self.subTest(bad), self.assertRaises(OwnershipViolation):
                    registry.register_intent(resource_type="bucket", name=bad, **fields)
            for bad in ("", "012345678", "012345678X", "0123456789-"):
                with self.assertRaises(OwnershipViolation):
                    registry.change_prefix(bad)


if __name__ == "__main__":
    unittest.main()
