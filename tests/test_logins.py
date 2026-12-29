"""Access keys and temporary logins of a tenant, against the local stand-in and a fake mc. Nothing here is evidence about AIStor."""

import json
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from aistor_validation import login_steps, tenant_keys
from aistor_validation.compare import CHANGES
from aistor_validation.credentials import Credentials
from aistor_validation.engine import RunCancelled, RunEngine
from aistor_validation.errors import AdapterError, PermissionDenied, ProductError, RequestNotSent, RequestTimeout, ResponseLost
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

    for name, new in (("_wait_until", wait), ("_age_seconds", staticmethod(lambda moment: age(moment) + stub.ahead))):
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
                self.assertEqual(len(report["run"].get("temporary_logins", [])),
                                 sum(e["operation"] == "AssumeRole" and e["status"] == "STARTED" for e in report["evidence"]))
                self.assertFalse(SCENARIOS[scenario].on_real_cluster)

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
    from dataclasses import replace
    return replace(SCENARIOS[TEMPORARY], steps=steps)


NOTHING_CHANGED = "nothing_else_was_changed"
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
            ("empty list for others", RIGHTS))


class FaultTests(LoginTestCase):
    """Each test opens one hole in the stand-in. The right check must notice it, and nothing may stay behind."""

    def test_boundary(self):
        self.stub.faults = {"no boundary"}
        for scenario, checks in ((TEMPORARY, {"temporary_login_stays_in_its_tenant", "session_policy_adds_nothing", "session_policy_is_a_limit"}),
                                 (KEYS, {"access_key_stays_in_its_tenant", "key_policy_adds_nothing", "key_policy_is_a_limit"})):
            self.assertEqual(set(self.failed(scenario)), {*checks, NOTHING_CHANGED})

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
                         {"temporary_login_works", "session_policy_allows_what_it_names", "expired_login_is_refused"})

    def test_a_key_that_stopped_too_early(self):
        self.stub.answers["GetObject"] = lambda h: (send(h, 403, error("AccessDenied")) or "handled") if self.stub.ahead > 60 and "=avf-" in \
            h.headers.get("Authorization", "") and "tenant" not in h.headers["Authorization"] else None
        self.assertEqual(self.failed(KEYS), {"expired_key_is_refused": "a minute before: refused, after: refused"})

    def test_other_answers_to_an_expired_login(self):
        for status, code, outcome in ((404, "NoSuchKey", "FAIL"), (503, "SlowDown", "INCONCLUSIVE"), (403, "", "INCONCLUSIVE")):
            self.stub.answers["GetObject"] = lambda h: (send(h, status, error(code)) or "handled") if self.stub.ahead > 900 and \
                "TEMPORARY" in h.headers.get("Authorization", "") else None
            self.assertEqual(self.run_test(TEMPORARY)[0]["observed_test_outcome"], outcome, code)


def _fault(fault, scenario, checks):
    def test(self):
        self.stub.faults = {fault}
        failed = self.failed(scenario)
        self.assertEqual(set(failed), checks, failed)
        self.assertLessEqual(checks, ISOLATION_CHECKS)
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

    def test_a_lost_answer_is_inconclusive_and_clean(self):
        self.stub.answers["AssumeRole"] = drop
        result, report = self.run_test(TEMPORARY)
        self.assertEqual((result["observed_test_outcome"], result["cleanup_outcome"]), ("INCONCLUSIVE", "SUCCEEDED"))
        self.assertEqual(len(report["run"]["temporary_logins"]), 1)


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
        made = self.c.create(self.name, "mark", 60)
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

    def test_answers(self):
        def say(code, *documents):
            return tenant_keys._read(code, "\n".join(json.dumps(d) if isinstance(d, dict) else d for d in documents).encode())

        def problem(code):
            return {"status": "error", "error": {"cause": {"error": {"Code": code}}}}
        self.assertEqual(say(0), [])
        for wrong, kind, no_effect in (
            ((1, problem("AccessDenied")), PermissionDenied, True), ((0, problem("AccessDenied")), PermissionDenied, True),
            ((1, problem("XMinioAdminNoSuchUser")), ProductError, True), ((1, problem("InternalError")), ProductError, False),
            ((1, problem("SlowDownWrite")), ProductError, False), ((1, problem("a secret value")), ResponseLost, False),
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
                self.c.create(self.name, "mark", 60)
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
            seen.append((directory, directory.stat().st_mode & 0o777, (directory / "certs/CAs/cluster.pem").read_text(),
                         read_json(directory / "policy.json")))
            return 0, b""
        authority = self.dir / "ca.pem"
        authority.write_text("a certificate")
        with patch.object(tenant_keys, "_run", look), self.assertRaises(AdapterError):
            tenant_keys.TenantKeys(self.stub.url, Credentials(C, C_SECRET), str(authority)).create(self.name, "mark", 60, {"a": 1})
        directory, mode, text, policy = seen[0]
        self.assertEqual((mode, text, policy, directory.exists()), (0o700, "a certificate", {"a": 1}, False))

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
        test = SCENARIOS[RIGHTS]
        self.assertFalse(test.on_real_cluster)
        self.add_tenants(limits=test_tenants.test_suite.LIMITS)
        self.write_tenant("tenant-c", C, C_SECRET)
        self.stub.users[C] = (C_SECRET, read_json(ROOT / "examples/tenant-policies/avf-tenant-c.json"))
        cluster = self.profile["environment"]["clusters"][0]
        self.profile = self.make_profile(
            cluster={"tenant_users": {**cluster["tenant_users"], "tenant-c": "secretref://tenant-c"}}, limits=test_tenants.test_suite.LIMITS)
        self.assertEqual(self.cli("run", run_id="probe")[0], 0)
        self.assertEqual(self.cli("run", "--scenario", RIGHTS, "--probe-run", "probe", run_id="r0")[0], 2)  # not allowed yet
        self.assertEqual(self.stub.mc_calls, [])


setUpModule, tearDownModule = test_real_target.setUpModule, test_real_target.tearDownModule
del LoginTestCase


if __name__ == "__main__":
    unittest.main()
