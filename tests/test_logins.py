"""Access keys and temporary logins of a tenant, against the local stand-in and a fake mc. Nothing here is evidence about AIStor."""

import json
import subprocess
import sys
import time
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from unittest.mock import patch

from aistor_validation import cli, login_steps, tenant_keys
from aistor_validation.compare import CHANGES
from aistor_validation.credentials import Credentials
from aistor_validation.engine import RunCancelled, RunEngine
from aistor_validation.errors import (
    AdapterError, PermissionDenied, ProductError, RequestNotSent, RequestTimeout, ResponseLost, ServiceBusy, StorageFull,
)
from aistor_validation.fake_s3 import SimulatedInterruption
from aistor_validation.registry import OwnershipViolation
from aistor_validation.reporting import render_html
from aistor_validation.scenarios import ISOLATION_CHECKS, SCENARIOS
from tests import test_real_target, test_tenants
from tests.s3_stub import error, send
from tests.schema_check import errors
from tests.test_fake_execution import ROOT, read_json
from tests.test_s3_adapter import CREDENTIALS, drop


TEMPORARY, KEYS, RIGHTS = LOGIN_TESTS = test_tenants.LOGIN_TESTS
FAKE_MC = [sys.executable, "-IS", str(ROOT / "tests/fake_mc.py")]
A, B, C = "avf-tenant-a", "avf-tenant-b", "avf-tenant-c"
C_SECRET = "synthetic-tenant-c-secret"


def fake_mc(test):
    replaced = patch.object(tenant_keys, "program", lambda: list(FAKE_MC))
    replaced.start()
    test.addCleanup(replaced.stop)


def jump(test, stub):
    """Waiting sets both clocks forward instead. A cancel must still be noticed."""
    age = RunEngine._age_seconds

    def wait(run, moment):
        run._checkpoint()
        stub.ahead = max(stub.ahead, moment - time.monotonic())

    run = RunEngine.run

    def start(engine):
        stub.ahead = 0  # in a combined run, the test before this one may have set it forward
        return run(engine)

    for name, new in (("run", start), ("_wait_until", wait), ("_age_seconds", staticmethod(lambda moment: age(moment) + stub.ahead))):
        replaced = patch.object(RunEngine, name, new)
        replaced.start()
        test.addCleanup(replaced.stop)


class LoginTestCase(test_tenants.IsolationTests.__mro__[1]):
    """Reuses the helpers of the tenant tests, not their tests."""

    def setUp(self):
        super().setUp()
        fake_mc(self)
        jump(self, self.stub)
        self.stub.users[C] = (C_SECRET, read_json(ROOT / "examples/tenant-policies/avf-tenant-c.json"))

    def tenants(self):
        return {**super().tenants(), "tenant-c": self.adapter(credentials=Credentials(C, C_SECRET))}

    def tenant_engine(self, scenario, **options):
        secrets = (*CREDENTIALS.secret_values(), *test_tenants.SECRETS.values(), C_SECRET)
        return super().tenant_engine(scenario, **{"known_secrets": secrets, **options})

    def run_test(self, scenario):
        self.stub.logins.clear()
        self.stub.mc_calls.clear()
        self.stub.ahead = 0
        return super().run_test(scenario)

    def keys(self):
        return {name for name, login in self.stub.logins.items() if login["kind"] == "svcaccs" and login["ends"] > self.stub.now()}

    def failed(self, scenario):
        found = super().failed(scenario)
        self.assertEqual(self.keys(), set())
        return found


class RunTests(LoginTestCase):
    def test_each_passes_and_leaves_no_key(self):
        for scenario in LOGIN_TESTS:
            with self.subTest(scenario):
                result, report = self.run_test(scenario)
                self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "SUCCEEDED"),
                                 [a for a in result["assertions"] if not a["passed"]] or (result["reason"], result["cleanup_errors"]))
                self.assertTrue(report["clean_pass"])
                self.assertEqual((self.stub.buckets, self.stub.objects, self.keys()), ({}, {}, set()))
                used = {e["operation"] for e in report["evidence"]} - {
                    "Assertion", "InspectBucket", "InspectObject", "InspectAccessKey", "ReadUserPolicy", "GetBucketPolicy", "HeadObject",
                    "GetObjectTagging"}
                self.assertEqual(used, set(SCENARIOS[scenario].operations))
                html = render_html(report)
                self.assertEqual("Temporary logins" in html, "AssumeRole" in used)
                for login in report["run"].get("temporary_logins", []):
                    self.assertEqual(login["answer"], "refused" if login["user"].startswith("tenant-b-by") else "given")
                    left = (datetime.fromisoformat(login["ends_before_utc"]) - datetime.now(timezone.utc)).total_seconds()
                    self.assertTrue(900 + 30 < left <= 900 + 120, left)
                asked = {(e["user"], e["resource_reference"]) for e in report["evidence"] if e["operation"] == "AssumeRole"}
                self.assertEqual(("tenant-b", B) in asked, scenario == RIGHTS)
                for e in report["evidence"]:
                    if e["operation"] in ("RemoveServiceAccount", "InspectAccessKey"):
                        self.assertEqual(e["user"], e["resource_reference"].partition("/")[0])
                    if e["operation"] == "AssumeRole" and e["status"] == "SUCCESS":
                        self.assertEqual(e["http_status"], 200)
                self.assertEqual(len(report["run"].get("temporary_logins", [])),
                                 sum(e["operation"] == "AssumeRole" and e["status"] == "STARTED" for e in report["evidence"]))

    def test_expired_key_is_not_called_deleted(self):
        _, report = self.run_test(KEYS)
        states = [r["state"] for r in report["resource_registry"] if r["resource_type"] == "tenant-key"]
        self.assertEqual(sorted(states), ["DELETE_CONFIRMED"] * 3 + ["EXPIRED"])

    def test_no_secret_reaches_a_file_or_a_command_line(self):
        for scenario in LOGIN_TESTS:
            self.run_test(scenario)  # check_files looks for "synthetic-", with which every secret here begins
            for _, _, _, arguments, environment in self.stub.mc_calls:
                self.assertNotIn("synthetic-", " ".join(arguments))
                self.assertEqual([n for n in environment if not n.startswith(("LC_", "__"))], ["HOME", "MC_CONFIG_DIR", "MC_HOST_avf"])
            self.assertTrue(self.stub.mc_calls or scenario == TEMPORARY)

    def test_a_secret_in_an_answer_is_hidden(self):
        """The service repeats a secret that the run has only just learned, where the evidence would keep it."""
        def leak(handler):
            for login in self.stub.logins.values():
                if login["secret"][:19] == "synthetic-temporary":
                    return send(handler, 200, json.dumps({"Policy": {"Statement": [login["secret"], login["token"]]}}).encode()) or "handled"
        self.stub.answers["GetBucketPolicy"] = leak
        run = self.tenant_engine(TEMPORARY)
        steps = login_steps.temporary_logins

        def then_read(engine):
            steps(engine)
            engine._record_policy("bucket", "b", "GetBucketPolicy", lambda: engine.adapter.read_bucket_policy("avf-b"))
        with patch.dict(SCENARIOS, {TEMPORARY: login_steps_scenario(then_read)}):
            run = self.tenant_engine(TEMPORARY)
            run.run()
        self.assertIn("[REDACTED]", json.dumps(self.check_files()["run"]["policies"]))

    def test_a_tenant_that_may_not_make_keys_skips_the_test(self):
        self.stub.mc_answers[C, "create"] = lambda h, *_: send(h, 403, b"AccessDenied") or "handled"
        for scenario in (KEYS, RIGHTS):
            result, _ = self.run_test(scenario)
            self.assertEqual((result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                             ("SKIPPED", "tenant_cannot_make_access_keys", "NOT_REQUIRED"))
        self.assertNotIn("CreateBucket", self.stub.operations())

    def test_another_refusal_is_not_a_skip(self):
        for code, outcome in ((b"InvalidAccessKeyId", "INCONCLUSIVE"), (b"XMinioAdminInvalidArgument", "FAIL")):
            self.stub.mc_answers[C, "create"] = lambda h, *_: send(h, 403, code) or "handled"
            self.assertEqual(self.run_test(KEYS)[0]["observed_test_outcome"], outcome)

    def test_profile_without_tenant_c_skips(self):
        for scenario in LOGIN_TESTS:
            self.in_new_directory()
            tenants = {name: s3 for name, s3 in self.tenants().items() if name != "tenant-c"}
            self.assertEqual(self.tenant_engine(scenario, tenants=tenants).run()["reason"], "tenant_users_not_in_profile")

    def test_wait_ends_at_the_moment_or_on_cancel(self):
        patch.stopall()
        run = self.tenant_engine(KEYS)
        begin = time.monotonic()
        RunEngine._wait_until(run, begin + 0.3)
        self.assertGreaterEqual(time.monotonic(), begin + 0.3)
        run._scenario_running = run.cancel_requested = True
        with self.assertRaises(RunCancelled):
            RunEngine._wait_until(run, begin + 60)
        self.assertLess(time.monotonic(), begin + 30)


def login_steps_scenario(steps):
    return replace(SCENARIOS[TEMPORARY], steps=steps)


NOTHING_CHANGED = "nothing_else_was_changed"
EVERYWHERE = " | ".join(f"{what}: worked" for what in (
    "ListObjectsV2", "GetObject", "link", "PutObject", "PutObject over a file", "DeleteObject"))
# What exactly must be reported, so that no single attempt can go missing unnoticed.
EXACT = {
    ("any token", TEMPORARY): {"session_token_is_required": "left out, worked | changed, worked | of another login, worked"},
    ("policy adds rights", TEMPORARY): {"session_policy_adds_nothing": EVERYWHERE},
    ("policy adds rights", KEYS): {"key_policy_adds_nothing": EVERYWHERE},
    ("login for anyone", TEMPORARY): {
        "tenant_gets_no_login_for_another_user": "AssumeRole: worked | AssumeRole with a temporary login: worked"},
    ("stronger keys", RIGHTS): {"limited_login_makes_no_stronger_key":
                                "tenant-c-key-reader made a key that can write | tenant-c-temporary-reader made a key that can write"},
}
FAULTS = (
    ("any token", TEMPORARY, {"session_token_is_required"}),
    ("no expiry", TEMPORARY, {"expired_login_is_refused"}),
    ("no expiry", KEYS, {"expired_key_is_refused"}),
    ("policy is no limit", TEMPORARY, {"session_policy_is_a_limit", NOTHING_CHANGED}),
    ("policy is no limit", KEYS, {"key_policy_is_a_limit", NOTHING_CHANGED}),
    ("policy adds rights", TEMPORARY, {"session_policy_adds_nothing", NOTHING_CHANGED}),
    ("policy adds rights", KEYS, {"key_policy_adds_nothing", NOTHING_CHANGED}),
    ("login for anyone", TEMPORARY, {"tenant_gets_no_login_for_another_user"}),
    ("ignores the deny", RIGHTS, {"forbidden_tenant_makes_no_key"}),
    ("keys for anyone", RIGHTS, {"tenant_makes_no_key_for_another_user"}),
    ("attaches policies", RIGHTS, {"tenant_cannot_change_policies"}),
    ("stronger keys", RIGHTS, {"limited_login_makes_no_stronger_key"}),
    ("shows keys to anyone", RIGHTS, {"tenant_sees_no_keys_of_another_user"}),
)
HARMLESS = (("refuses wide policies", TEMPORARY), ("refuses wide policies", KEYS), ("keys with the same limit", RIGHTS),
            ("empty list for others", RIGHTS), ("lists the caller's keys", RIGHTS))


class FaultTests(LoginTestCase):
    """Each test opens one hole in the stand-in. The right check must notice it, and nothing may stay behind."""

    def test_boundary(self):
        self.stub.faults = {"no boundary"}
        for scenario, checks in ((TEMPORARY, {"temporary_login_stays_in_its_tenant", "session_policy_adds_nothing", "session_policy_is_a_limit"}),
                                 (KEYS, {"access_key_stays_in_its_tenant", "key_policy_adds_nothing", "key_policy_is_a_limit"})):
            failed = self.failed(scenario)
            self.assertEqual(set(failed), {*checks, NOTHING_CHANGED})
            self.assertEqual({v for k, v in failed.items() if "stays_in" in k or "adds" in k}, {EVERYWHERE})

    def test_unlisted_login_is_seen(self):
        """An empty list proves nothing if tenant B's own list is empty as well."""
        self.stub.faults = {"empty list for others"}
        self.stub.mc_answers[B, "ls"] = lambda h, *_: send(h, 200) or "handled"
        self.assertEqual(self.run_test(RIGHTS)[0]["observed_test_outcome"], "ERROR")

    def test_a_dead_login_is_no_proof_of_isolation(self):
        """If the new login does not work at all, its refusals elsewhere say nothing, and that shows."""
        def dead(handler):
            if "Credential=TEMPORARY" in handler.headers.get("Authorization", ""):
                return send(handler, 403, error("AccessDenied")) or "handled"
        self.stub.answers = {name: dead for name in ("PutObject", "GetObject", "ListObjectsV2", "DeleteObject", "HeadObject")}
        self.assertEqual(set(self.failed(TEMPORARY)),
                         {"temporary_login_works", "session_policy_allows_what_it_names", "login_with_a_wide_policy_works", "expired_login_is_refused"})

    def test_a_refused_delete_that_took_effect(self):
        def refuse(handler):
            if "Credential=TEMPORARY" in handler.headers.get("Authorization", "") and "delete-by-foreign" in handler.path:
                bucket, _, key = handler.path.partition("?")[0].strip("/").partition("/")
                self.stub.objects.pop((bucket, key), None) if (bucket, key) in self.stub.objects else self.stub.objects.pop(f"{bucket}/{key}")
                return send(handler, 403, error("AccessDenied")) or "handled"
        self.stub.answers["DeleteObject"] = refuse
        self.assertEqual(self.failed(TEMPORARY), {"temporary_login_stays_in_its_tenant": "DeleteObject: refused, but it took effect"})

    def test_unrelated_refusals_say_nothing_about_the_policy(self):
        for code, outcome in ((b"XMinioAdminInvalidArgument", "ERROR"), (b"NotImplemented", "ERROR"), (b"TooManyRequests", "INCONCLUSIVE"),
                              (b"XMinioStorageFull", "INCONCLUSIVE"), (b"RequestTimeTooSkewed", "INCONCLUSIVE"), (b"InvalidAccessKeyId", "INCONCLUSIVE")):
            self.stub.mc_answers[C, "create"] = lambda h, _, options: (
                send(h, 400, code) or "handled") if "s3:*" in options.get("--policy", "") else None
            self.assertEqual(self.run_test(KEYS)[0]["observed_test_outcome"], outcome, code)

    def test_a_wide_login_that_works_nowhere(self):
        def dead(handler):
            name = handler.headers.get("Authorization", "").partition("Credential=")[2].partition("/")[0]
            policy = (self.stub.logins.get(name) or {}).get("policy")
            if policy and policy["Statement"][0]["Action"] == ["s3:*"]:
                return send(handler, 403, error("AccessDenied")) or "handled"
        self.stub.answers = {name: dead for name in ("PutObject", "GetObject", "ListObjectsV2", "DeleteObject")}
        self.assertEqual(self.failed(TEMPORARY), {"login_with_a_wide_policy_works": "PutObject: refused"})

    def test_an_ignored_role_is_inconclusive(self):
        self.stub.faults = {"ignores the role"}
        result, report = self.run_test(TEMPORARY)
        self.assertEqual((result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]),
                         ("INCONCLUSIVE", "cluster_ignored_the_other_user", "SUCCEEDED"))
        found = {a["name"]: a["passed"] for a in result["assertions"]}
        self.assertTrue(all(found.values()) and "expired_login_is_refused" in found)
        self.assertNotIn("tenant_gets_no_login_for_another_user", found)

    def test_a_list_without_temporary_logins_does_not_tell_whose_it_is(self):
        self.stub.faults = {"login for anyone"}
        self.stub.mc_answers[C, "ls"] = lambda h, *_: send(h, 200, json.dumps(
            {"status": "success", "user": C, "svcaccs": None, "stsKeys": None}).encode()) or "handled"
        self.assertEqual(self.run_test(TEMPORARY)[0]["reason"], "cluster_ignored_the_other_user")

    def test_clocks(self):
        for ahead, outcome in ((-45, "INCONCLUSIVE"), (75, "INCONCLUSIVE"), (2, "PASS")):
            with patch("tests.s3_stub.BaseHTTPRequestHandler.date_time_string",
                       lambda handler, timestamp=None: formatdate(time.time() + ahead, usegmt=True)):
                result, _ = self.run_test(KEYS)
            self.assertEqual(result["observed_test_outcome"], outcome, ahead)
            if ahead != 2:
                self.assertEqual((result["reason"], result["cleanup_outcome"]), ("clocks_differ", "NOT_REQUIRED"))

    def test_a_list_that_lacks_the_tenants_own_key(self):
        self.stub.mc_answers[C, "ls"] = lambda h, *_: self.stub.mc_answers.pop((C, "ls")) and send(h, 200, json.dumps(
            {"status": "success", "user": C, "svcaccs": None, "stsKeys": None}).encode()) or "handled"
        result, _ = self.run_test(RIGHTS)
        self.assertEqual((result["observed_test_outcome"], result["reason"], result["cleanup_outcome"]), ("FAIL", "product_error", "SUCCEEDED"))

    def test_an_unknown_user_is_a_refusal(self):
        self.stub.mc_answers[C, "create"] = lambda h, plain, _: (send(h, 404, b"XMinioAdminNoSuchUser") or "handled") if plain else None
        self.stub.mc_answers[C, "ls"] = lambda h, plain, _: (send(h, 404, b"XMinioAdminNoSuchUser") or "handled") if plain else None
        self.assertEqual(self.failed(RIGHTS), {})

    def test_a_key_that_stopped_too_early(self):
        self.stub.answers["GetObject"] = lambda h: (send(h, 403, error("AccessDenied")) or "handled") if self.stub.ahead > 60 and "=avf-" in \
            h.headers.get("Authorization", "") and "tenant" not in h.headers["Authorization"] else None
        self.assertEqual(self.failed(KEYS), {"expired_key_is_refused": "a minute before: refused, after: refused"})

    def test_other_answers_to_an_expired_login(self):
        for status, code, outcome in ((404, "NoSuchKey", "FAIL"), (503, "SlowDown", "INCONCLUSIVE"), (403, "", "INCONCLUSIVE")):
            self.stub.answers["GetObject"] = lambda h: (send(h, status, error(code)) or "handled") if self.stub.ahead > 890 and \
                "TEMPORARY" in h.headers.get("Authorization", "") else None
            self.assertEqual(self.run_test(TEMPORARY)[0]["observed_test_outcome"], outcome, code)


def _fault(fault, scenario, checks):
    def test(self):
        self.stub.faults = {fault}
        failed = self.failed(scenario)
        self.assertEqual(set(failed), checks, failed)
        self.assertLessEqual(checks, ISOLATION_CHECKS)
        self.assertEqual({**failed, **EXACT.get((fault, scenario), {})}, failed)
    return test


for _number, _case in enumerate((*FAULTS, *((fault, scenario, set()) for fault, scenario in HARMLESS))):
    setattr(FaultTests, f"test_{_number}_{_case[0].replace(' ', '_')}_{_case[1][-3:]}", _fault(*_case))


class CleanupTests(LoginTestCase):
    def interrupted(self, scenario=RIGHTS, verb="create", number=0, apply=True):
        """The runner dies when it asks mc for the given time."""
        calls, real = [], tenant_keys._run

        def stop(command, environment):
            if verb in command:
                calls.append(command)
                if len(calls) == number + 1:
                    if apply:
                        real(command, environment)
                    raise SimulatedInterruption
            return real(command, environment)

        self.in_new_directory()
        with patch.object(tenant_keys, "_run", stop), self.assertRaises(SimulatedInterruption):
            self.tenant_engine(scenario).run()

    def test_reconcile_finds_a_key_whose_answer_was_lost(self):
        for scenario, number in ((KEYS, 0), (KEYS, 3), (RIGHTS, 0), (RIGHTS, 3)):
            self.interrupted(scenario, number=number)
            self.assertTrue(self.keys())
            self.assertEqual(self.tenant_engine(scenario).reconcile_and_cleanup(0), ("SUCCEEDED", []))
            self.assertEqual((self.keys(), self.stub.buckets), (set(), {}))
            self.check_files()

    def test_another_users_credential_is_not_enough(self):
        """AIStor would tell that user that the key does not exist."""
        self.interrupted()
        wrong = self.tenants()
        wrong["tenant-c"] = wrong["tenant-a"]
        self.assertEqual(self.tenant_engine(RIGHTS, tenants=wrong).reconcile_and_cleanup(0), ("FAILED", ["TenantCredentialMissing"]))
        self.assertTrue(self.keys())
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(0), ("SUCCEEDED", []))

    def test_a_delete_without_an_answer_is_not_an_expiry(self):
        self.interrupted(verb="rm")
        self.stub.ahead = 3700
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        states = {r["state"] for path in self.dir.rglob("registry.json") for r in read_json(path)["resources"] if r["resource_type"] == "tenant-key"}
        self.assertIn("DELETE_CONFIRMED", states)

    def test_a_key_that_was_never_made(self):
        self.interrupted(apply=False)
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(3600), ("UNKNOWN", []))
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(0), ("NOT_REQUIRED", []))

    def test_an_interrupted_delete(self):
        for apply in (True, False):
            self.interrupted(verb="rm", apply=apply)
            self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(0), ("SUCCEEDED", []))
            self.assertEqual(self.keys(), set())

    def test_without_the_owner_nothing_is_called_clean(self):
        self.interrupted()
        tenants = {name: s3 for name, s3 in self.tenants().items() if name != "tenant-c"}
        self.assertEqual(self.tenant_engine(RIGHTS, tenants=tenants).reconcile_and_cleanup(0), ("FAILED", ["TenantCredentialMissing"]))
        self.assertTrue(self.keys())
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(0), ("SUCCEEDED", []))

    def test_after_an_hour_the_service_is_still_asked(self):
        self.interrupted()
        self.stub.ahead = 3700
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(7200), ("SUCCEEDED", []))
        self.interrupted()
        self.stub.ahead += 3700
        self.stub.faults = {"no expiry"}  # it is still there, so it is deleted
        self.assertEqual(self.tenant_engine(RIGHTS).reconcile_and_cleanup(0), ("SUCCEEDED", []))
        self.assertIn("rm", [verb for _, _, verb, _, _ in self.stub.mc_calls])

    def test_a_key_that_vanished_early_is_missing(self):
        self.interrupted(number=1)
        name = min(self.keys())
        del self.stub.logins[name]
        outcome, _ = self.tenant_engine(RIGHTS).reconcile_and_cleanup(0)
        self.assertEqual(outcome, "UNKNOWN")

    def test_only_a_key_with_our_mark_is_deleted(self):
        for mark in ("someone else", None, ""):
            self.interrupted()
            name, = self.keys()
            self.stub.logins[name]["description"] = mark
            outcome, _ = self.tenant_engine(RIGHTS).reconcile_and_cleanup(0)
            self.assertEqual(self.keys(), {name})
            self.assertEqual(outcome, "NOT_REQUIRED" if mark == "someone else" else "UNKNOWN")
            del self.stub.logins[name]

    def test_a_key_that_stays_fails_the_cleanup(self):
        self.stub.faults = {"keeps keys"}
        result, _ = self.run_test(RIGHTS)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("PASS", "FAILED"))

    def test_a_key_made_for_b_is_removed_as_b(self):
        self.stub.faults = {"keys for anyone"}
        self.failed(RIGHTS)
        self.assertIn(B, [caller for caller, _, verb, _, _ in self.stub.mc_calls if verb == "rm"])

    def test_a_refusal_that_made_the_key(self):
        made = []

        def refuse(handler, plain, options):
            made.append(options["--access-key"])
            self.stub.logins[made[0]] = {"user": A, "secret": "synthetic-x", "token": None, "policy": None, "kind": "svcaccs",
                                         "description": options["--description"], "ends": self.stub.now() + 3600}
            return send(handler, 403, b"AccessDenied") or "handled"
        self.stub.mc_answers[A, "create"] = refuse
        self.assertEqual(self.failed(RIGHTS), {"forbidden_tenant_makes_no_key": "CreateServiceAccount: refused, but it took effect"})
        self.assertTrue(made)

    def refused_but_made(self, caller, wanted=lambda options: True):
        def refuse(handler, plain, options):
            if not wanted(options):
                return None
            self.stub.logins[options["--access-key"]] = {
                "user": C, "secret": "synthetic-x", "token": None, "policy": None, "kind": "svcaccs",
                "description": options["--description"], "ends": self.stub.now() + 3600}
            return send(handler, 403, b"AccessDenied") or "handled"
        return refuse

    def test_a_refused_key_with_a_wide_policy_that_is_there(self):
        self.stub.mc_answers[C, "create"] = self.refused_but_made(C, lambda options: "s3:*" in options.get("--policy", ""))
        self.assertEqual(self.failed(KEYS), {"key_policy_adds_nothing": "refused, but it took effect"})

    def test_a_refused_stronger_key_that_is_there(self):
        real = self.stub.mc

        def mc(handler, asked):
            caller = asked["login"][0]
            if caller != C and self.stub.logins.get(caller, {}).get("policy"):
                self.stub.mc_answers[caller, "create"] = self.refused_but_made(caller)
            return real(handler, asked)
        self.stub.mc = mc
        self.assertEqual(self.failed(RIGHTS), {"limited_login_makes_no_stronger_key": (
            "tenant-c-key-reader: refused, but it took effect | tenant-c-temporary-reader: refused, but it took effect")})

    def test_a_lost_answer_is_inconclusive_and_clean(self):
        self.stub.answers["AssumeRole"] = drop
        result, report = self.run_test(TEMPORARY)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("INCONCLUSIVE", "SUCCEEDED"))
        self.assertEqual([login["answer"] for login in report["run"]["temporary_logins"]], ["unknown"])


class RegistryTests(LoginTestCase):
    def test_names(self):
        registry = self.tenant_engine(KEYS).registry
        with self.assertRaises(OwnershipViolation):
            registry.new_key("tenant-c")
        registry.path.parent.mkdir()
        registry.initialize("0123456789abcdef" * 2)
        fields = {"cluster_alias": "a", "cluster_identity": "b", "scenario_id": "c", "resource_type": "tenant-key", "created_at_utc": "2026-12-29T00:00:00Z"}
        first = registry.new_key("tenant-c")
        self.assertEqual(first, "tenant-c/avf-0123456789abcd00")
        registry.register_intent(name=first, **fields)
        self.assertEqual(registry.new_key("tenant-a"), "tenant-a/avf-0123456789abcd01")
        for bad in ("tenant-c/avf-f123456789abcd00", "tenant-ab/avf-0123456789abcd01", "avf-0123456789abcd01", "tenant-c/avf-0123456789abcd1",
                    "tenant-c/avf-0123456789abcd01/x", "tenant-c/avf-runner"):
            with self.assertRaises(OwnershipViolation, msg=bad):
                registry.register_intent(name=bad, **fields)
        with self.assertRaises(OwnershipViolation):
            registry.new_key("tenant-ab")
        registry.records = {str(n): {"resource_type": "tenant-key"} for n in range(100)}
        with self.assertRaises(OwnershipViolation):
            registry.new_key("tenant-c")
        registry.load("0123456789abcdef" * 2)
        self.assertEqual(errors(read_json(registry.path), read_json(ROOT / "schemas/registry-v1.schema.json")), [])

    def test_policy_of_tenant_c(self):
        own, other = (read_json(ROOT / f"examples/tenant-policies/avf-tenant-{t}.json")["Statement"] for t in "ca")
        self.assertEqual(json.dumps(own).replace("tenant-c", "tenant-a"), json.dumps(other[:2]))
        self.assertEqual(CHANGES["ISOLATION_FAILURE"][1], "BLOCKED")


class McTests(LoginTestCase):
    """The part that talks to mc."""

    def setUp(self):
        super().setUp()
        self.c = tenant_keys.TenantKeys(self.stub.url, Credentials(C, C_SECRET), None)
        self.name = "avf-0123456789abcd00"

    def test_round_trip(self):
        made = self.c.create(self.name, "mark", 960)
        self.assertEqual((made.access_key, made.session_token), (self.name, None))
        self.assertEqual(self.c.inspect(self.name), {"exists": True, "ownership_marker": "mark"})
        self.assertEqual(self.c.names(), {self.name})
        self.c.remove(self.name)
        self.assertEqual(self.c.inspect(self.name), {"exists": False, "ownership_marker": None})
        self.assertEqual(self.c.names(), set())

    def test_absent_needs_two_clear_answers(self):
        listed = json.dumps({"status": "success", "user": C, "svcaccs": [{"accessKey": self.name}], "stsKeys": None}).encode()
        for verb, answer in (("ls", lambda h, *_: send(h, 200, listed) or "handled"), ("ls", lambda h, *_: send(h, 403, b"AccessDenied") or "handled"),
                             ("ls", lambda h, *_: send(h, 200, b'{"status":"success"}') or "handled"),
                             ("info", lambda h, *_: send(h, 500, b"InternalError") or "handled"), ("info", lambda h, *_: drop(h)),
                             ("info", lambda h, *_: send(h, 403, b"InvalidAccessKeyId") or "handled"),
                             ("info", lambda h, *_: send(h, 200) or "handled"), ("info", lambda h, *_: send(h, 200, b"text") or "handled")):
            self.stub.mc_answers = {(C, verb): answer}
            with self.assertRaises(AdapterError):
                self.c.inspect(self.name)

    def test_a_key_that_ended_may_still_be_listed(self):
        self.c.create(self.name, "mark", 960)
        self.stub.ahead = 950
        self.assertTrue(self.c.inspect(self.name)["exists"])
        self.stub.ahead = 970
        self.assertIn(self.name, self.c.names())
        self.assertFalse(self.c.inspect(self.name)["exists"])
        for end in ("2099-01-01T00:00:00Z", "", "soon", "2020-01-01T00:00:00"):  # the last one has no time zone
            listed = json.dumps({"status": "success", "user": C, "svcaccs": [{"accessKey": self.name, "expiration": end}], "stsKeys": None})
            self.stub.mc_answers = {(C, "ls"): lambda h, *_: send(h, 200, listed.encode()) or "handled"}
            with self.assertRaises(PermissionDenied):
                self.c.inspect(self.name)

    def test_a_taken_name_is_a_lost_answer(self):
        """mc repeats a request by itself, so the key may be ours."""
        self.c.create(self.name, "mark", 960)
        with self.assertRaises(ResponseLost) as caught:
            self.c.create(self.name, "mark", 960)
        self.assertFalse(caught.exception.had_no_effect)

    def test_what_mc_prints_beside_the_answer_is_dropped(self):
        real, seen = subprocess.Popen, []
        with patch.object(subprocess, "Popen", lambda *a, **k: seen.append(k) or real(*a, **k)):
            tenant_keys._run([sys.executable, "-c", ""], {})
        self.assertEqual((seen[0]["stderr"], seen[0]["stdin"]), (subprocess.DEVNULL, subprocess.DEVNULL))

    def test_answers(self):
        def say(code, *documents):
            return tenant_keys._read(code, "\n".join(json.dumps(d) if isinstance(d, dict) else d for d in documents).encode())

        def problem(code):
            return {"status": "error", "error": {"cause": {"error": {"Code": code}}}}
        self.assertEqual(say(0), [])
        for wrong, kind, no_effect in (
            ((1, problem("AccessDenied")), PermissionDenied, True), ((0, problem("AccessDenied")), PermissionDenied, True),
            ((1, problem("XMinioAdminNoSuchUser")), ProductError, True), ((1, problem("InternalError")), ProductError, False),
            ((1, problem("SlowDownWrite")), ProductError, False), ((1, problem("TooManyRequests")), ServiceBusy, False),
            ((1, problem("OperationAborted")), ServiceBusy, False), ((1, problem("XMinioStorageFull")), StorageFull, False),
            ((1, problem("RequestTimeTooSkewed")), PermissionDenied, True), ((1, problem("a secret value")), ResponseLost, False),
            ((1, problem(None)), ResponseLost, False), ((1,), ResponseLost, False), ((1, {"status": "success"}), ResponseLost, False),
            ((0, "no json"), AdapterError, False), ((0, "[]"), AdapterError, False), ((0, {"status": "odd"}), AdapterError, False),
            ((0, '{"status": "success", "x": "' + "y" * tenant_keys.MAX_ANSWER + '"}'), AdapterError, False),
        ):
            with self.assertRaises(kind) as caught:
                say(*wrong)
            self.assertIs(caught.exception.had_no_effect, no_effect, str(wrong)[:80])
            self.assertNotIn("secret value", f"{caught.exception}{caught.exception.code}")

    def test_unconfirmed_key(self):
        for document in ({}, {"accessKey": "avf-other", "secretKey": "x" * 40}, {"accessKey": self.name}, {"accessKey": self.name, "secretKey": "short"}):
            self.stub.mc_answers[C, "create"] = lambda h, *_: send(h, 200, json.dumps({"status": "success", **document}).encode()) or "handled"
            with self.assertRaises(AdapterError) as caught:
                self.c.create(self.name, "mark", 960)
            self.assertFalse(caught.exception.had_no_effect)

    def test_nothing_is_sent_with_a_wrong_name_or_credential(self):
        for name in ("avf-tenant-c", "avf-runner", "--self", ""):
            for send_it in (lambda: self.c.remove(name), lambda: self.c.create(name, "mark", 60)):
                with self.assertRaises(RequestNotSent):
                    send_it()
        for secret in ("with:colon-in-it", "with@sign-in-it", "with space-in-it"):
            with self.assertRaises(RequestNotSent):
                tenant_keys.TenantKeys(self.stub.url, Credentials(C, secret), None).names()
        self.assertEqual(self.stub.mc_calls, [])

    def test_mc_that_hangs_is_stopped(self):
        marker = self.dir / "still-running"
        script = f"import time; time.sleep(2); open({str(marker)!r}, 'w')"
        with patch.object(tenant_keys, "ANSWER_SECONDS", 0.5), self.assertRaises(RequestTimeout) as caught:
            tenant_keys._run([sys.executable, "-c", script], {})
        self.assertFalse(caught.exception.had_no_effect)
        time.sleep(2.2)
        self.assertFalse(marker.exists())

    def test_missing_mc(self):
        with self.assertRaises(RequestNotSent):
            tenant_keys._run(["/does/not/exist"], {})
        patch.stopall()
        with patch.dict("os.environ", PATH="/does/not/exist"), self.assertRaises(RequestNotSent):
            tenant_keys.program()

    def test_private_directory_is_removed(self):
        seen = []

        def look(command, environment):
            directory = Path(environment["MC_CONFIG_DIR"])
            seen.append((directory, directory.stat().st_mode & 0o777, environment["SSL_CERT_FILE"], environment["SSL_CERT_DIR"],
                         read_json(directory / "policy.json")))
            return 0, b""
        authority = self.dir / "ca.pem"
        authority.write_text("a certificate")
        with patch.object(tenant_keys, "_run", look), self.assertRaises(AdapterError):
            tenant_keys.TenantKeys(self.stub.url, Credentials(C, C_SECRET), str(authority)).create(self.name, "mark", 60, {"a": 1})
        directory, mode, only, others, policy = seen[0]
        self.assertEqual((mode, only, others, policy, directory.exists()),
                         (0o700, str(authority), f"{directory}/none", {"a": 1}, False))

    def test_temporary_login_needs_a_token(self):
        def without(handler):
            xml = ("<AssumeRoleResponse><AssumeRoleResult><Credentials><AccessKeyId>TEMPORARY1</AccessKeyId><SecretAccessKey>x</SecretAccessKey>"
                   "<SessionToken></SessionToken></Credentials></AssumeRoleResult></AssumeRoleResponse>")
            return send(handler, 200, xml.encode()) or "handled"
        self.stub.answers["AssumeRole"] = without
        with self.assertRaises(AdapterError):
            self.tenants()["tenant-c"].temporary_login(900)

    def test_temporary_login_is_asked_for_once(self):
        for answer in ((503, "SlowDown", None), (500, "InternalError", None), (403, "AccessDenied", None)):
            self.stub.requests.clear()
            self.stub.answers["AssumeRole"] = answer
            with self.assertRaises(AdapterError):
                self.tenants()["tenant-c"].temporary_login(900)
            self.assertEqual(self.stub.operations(), ["AssumeRole"])


class CommandTests(test_real_target.RealTargetTestCase):
    """The command line with credential files, against the https stand-in."""

    def test_run_and_reconcile(self):
        fake_mc(self)
        jump(self, self.stub)
        self.add_tenants(limits=test_tenants.test_suite.LIMITS)
        self.write_tenant("tenant-c", C, C_SECRET)
        self.stub.users[C] = (C_SECRET, read_json(ROOT / "examples/tenant-policies/avf-tenant-c.json"))
        cluster = self.profile["environment"]["clusters"][0]
        self.profile = self.make_profile(
            cluster={"tenant_users": {**cluster["tenant_users"], "tenant-c": "secretref://tenant-c"}}, limits=test_tenants.test_suite.LIMITS)
        self.assertEqual(self.cli("run", run_id="probe")[0], 0)
        with patch.dict(SCENARIOS, {RIGHTS: replace(SCENARIOS[RIGHTS], on_real_cluster=False)}):
            self.assertEqual(self.cli("run", "--scenario", RIGHTS, "--probe-run", "probe", run_id="r0")[0], 2)
        self.assertEqual(self.stub.mc_calls, [])

        outputs, make = [], cli._Output
        with patch.object(cli, "_Output", lambda: outputs.append(make()) or outputs[-1]):
            self.assertEqual(self.cli("run", "--scenario", RIGHTS, "--probe-run", "probe", run_id="r1")[0], 0)
        self.assertTrue(any(value.startswith("synthetic-key-") for value in outputs[0].known_secrets))


setUpModule, tearDownModule = test_real_target.setUpModule, test_real_target.tearDownModule
del LoginTestCase


if __name__ == "__main__":
    unittest.main()
