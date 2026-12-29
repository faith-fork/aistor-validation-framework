"""Users, groups and policies for the stand-in, changed through ``mc admin`` as an administrator does.

The answers copy the form of the real ``mc`` (RELEASE.2026-09-19T15-24-59Z) with a local, unlicensed AIStor server.
"""

import copy
import hmac
import json
import re
import time
from hashlib import sha256

MC = """#!{python} -IS
import json, os, sys, time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
arguments = sys.argv[1:]
if arguments[2:4] == ["policy", "create"]:
    arguments[6] = open(arguments[6], encoding="utf-8").read()
body = {{"arguments": arguments, "given": sys.stdin.read()}}
try:
    answer = build_opener(ProxyHandler({{}})).open(Request({url!r}, json.dumps(body).encode(), method="POST"), timeout=30).read().decode()
except HTTPError as exc:
    code = exc.read().decode()
    if code == "hangs":
        time.sleep(60)
    detail = {{"error": {{"Code": code}}}} if code != "no answer" else {{"message": "secret detail"}}
    print(json.dumps({{"status": "error", "error": {{"message": "secret detail", "cause": detail, "type": "fatal"}}}}))
    sys.exit(0 if arguments[2:4] == ["policy", "remove"] else 1)
print(answer, end="")
"""
OURS = re.compile(r"avf-chg-[0-9a-f]{10}(\d\d)?")
KINDS = {None: "user", "svcaccs": "key", "stsKeys": "temporary"}


class Directory:
    """``stale`` holds (kind of credential, command): that kind never notices the command. ``delay``: all changes come late."""

    def __init__(self, stub):
        self.stub = stub
        self.state = {"people": {"someone": {"secret": "x", "status": "enabled", "policies": []}}, "groups": {"others": {"status": "enabled", "members": ["someone"], "policies": []}},
                      "policies": {"readwrite": {"Version": "2012-10-17", "Statement": []}}, "off": set(), "gone": set()}
        self.past = [(0.0, "", copy.deepcopy(self.state))]
        self.stale, self.delay, self.calls = set(), 0.0, []
        self.answers = {}  # "kind verb": list of codes for the next calls, None for the normal answer; "+x" does it first
        self.revokes = True
        self.alias = "lab-a"
        self.after = {}  # "kind verb": function to call once it is done

    # -- what S3 requests see

    def seen_by(self, kind):
        found = self.past[0][2]
        for moment, command, state in self.past:
            if (kind, command) in self.stale or moment > time.monotonic() - self.delay:
                break
            found = state
        return found

    def of(self, name):
        """Parent, kind, and the state as this credential sees it. None if it is not one of ours."""
        login = self.stub.logins.get(name)
        parent = login["user"] if login else name
        if not OURS.fullmatch(name if login is None else parent):
            return None
        kind = KINDS[login["kind"] if login else None]
        return parent, kind, self.seen_by(kind)

    def refused(self, name, handler):
        parent, kind, state = self.of(name)
        person = state["people"].get(parent)
        if person is None or person["status"] != "enabled" or name in state["off"]:
            return "InvalidAccessKeyId"
        if name in state["gone"]:
            return "InvalidTokenId" if kind == "temporary" else "InvalidAccessKeyId"
        if kind == "user" and "Authorization" in handler.headers and not signed_with(handler, person["secret"]):
            return "SignatureDoesNotMatch"
        return None

    def policies_of(self, name):
        parent, _, state = self.of(name)
        names = list(state["people"].get(parent, {"policies": []})["policies"])
        for group in state["groups"].values():
            if parent in group["members"] and group["status"] == "enabled":
                names += group["policies"]
        return {"Version": "2012-10-17", "Statement": [s for n in names for s in state["policies"].get(n, {"Statement": []})["Statement"]]}

    # -- what the administrator does

    def mc(self, asked):
        """An answer, or (status, code)."""
        assert asked["arguments"][:2] == ["--json", "admin"], asked
        kind, *arguments = asked["arguments"][2:]
        if kind == "info":
            assert arguments == [self.alias], arguments
            return [{"info": {"deploymentID": self.stub.deployment_id}}]
        verb, alias, *arguments = arguments
        assert alias == self.alias
        command = f"{kind} {verb}"
        self.calls.append((command, arguments, asked["given"]))
        waiting = self.answers.get(command, [])
        injected = waiting.pop(0) if waiting else None
        if injected and not injected.startswith("+"):
            return 500, injected
        try:
            answer = getattr(self, command.replace(" ", "_").replace("-", "_"))(*arguments, given=asked["given"])
        except KeyError as exc:
            return 400, exc.args[0]
        if verb not in ("info", "list"):
            self.past.append((time.monotonic(), command, copy.deepcopy(self.state)))
        if command in self.after:
            self.after[command]()
        return (500, injected[1:]) if injected else answer if isinstance(answer, list) else [answer or {}]

    def find(self, what, name, code):
        if name not in self.state[what]:
            raise KeyError(code)
        return self.state[what][name]

    def person(self, name):
        return self.find("people", name, "XMinioAdminNoSuchUser")

    def group(self, name):
        return self.find("groups", name, "XMinioAdminNoSuchGroup")

    def user_info(self, name, given):
        person = self.person(name)
        return {"accessKey": name, "userStatus": person["status"], "policyName": ",".join(person["policies"])}

    def user_list(self, given):
        return [{**self.user_info(name, given), "updatedAt": str(time.time())} for name in self.state["people"]]

    def user_add(self, given):
        name, secret = given.split()
        self.state["people"].setdefault(name, {"policies": []}).update(secret=secret, status="enabled")
        return {"accessKey": name, "secretKey": secret}

    def user_disable(self, name, given):
        self.person(name)["status"] = "disabled"

    def user_enable(self, name, given):
        self.person(name)["status"] = "enabled"

    def user_remove(self, name, given):
        self.person(name)
        del self.state["people"][name]
        for group in self.state["groups"].values():
            group["members"] = [member for member in group["members"] if member != name]

    def group_info(self, name, given):
        group = self.group(name)
        return {"groupName": name, "groupStatus": group["status"], **({"members": group["members"]} if group["members"] else {})}

    def group_list(self, given):
        return {"groups": list(self.state["groups"])}

    def group_add(self, name, member, given):
        self.person(member)
        group = self.state["groups"].setdefault(name, {"status": "enabled", "members": [], "policies": []})
        group["members"] = sorted({*group["members"], member})

    def group_remove(self, name, member=None, *, given):
        group = self.group(name)
        if member:
            group["members"].remove(member)
        elif group["members"]:
            raise KeyError("XMinioAdminGroupNotEmpty")
        else:
            del self.state["groups"][name]

    def group_disable(self, name, given):
        self.group(name)["status"] = "disabled"

    def policy_info(self, name, given):
        return {"policy": name, "policyInfo": {"Policy": self.find("policies", name, "XMinioAdminNoSuchPolicy")}}

    def policy_list(self, given):
        return [{"policy": name} for name in self.state["policies"]]

    def policy_create(self, name, text, given):
        self.state["policies"][name] = json.loads(text)

    def policy_attach(self, name, option, to, given):
        self.find("policies", name, "XMinioAdminNoSuchPolicy")
        holder = self.person(to) if option == "--user" else self.group(to)
        holder["policies"] = sorted({*holder["policies"], name})

    def policy_detach(self, name, option, to, given):
        holder = self.person(to) if option == "--user" else self.group(to)
        holder["policies"] = [each for each in holder["policies"] if each != name]

    def policy_remove(self, name, given):
        self.find("policies", name, "XMinioAdminNoSuchPolicy")
        if any(name in holder["policies"] for holder in (*self.state["people"].values(), *self.state["groups"].values())):
            raise KeyError("XMinioIAMPolicyInUse")
        del self.state["policies"][name]

    def accesskey_create(self, user, *options, given):
        self.person(user)
        options = dict(zip(options[::2], options[1::2]))
        name = options["--access-key"]
        secret = f"synthetic-key-of-{name}"
        self.stub.logins[name] = {"user": user, "secret": secret, "token": None, "policy": None, "kind": "svcaccs", "description": None,
                                  "ends": self.stub.now() + int(options["--expiry-duration"][:-1])}
        return {"accessKey": name, "secretKey": secret}

    def key(self, name):
        if name in self.state["gone"] or self.stub.logins.get(name, {"user": None})["user"] not in self.state["people"]:
            raise KeyError("XMinioAdminNoSuchAccessKey")

    def accesskey_info(self, name, given):
        self.key(name)
        if name in self.state["off"]:  # as the real one says
            raise KeyError("XMinioAdminNoSuchAccessKey")
        return {"accessKey": name}

    def accesskey_list(self, user, given):
        if user not in self.state["people"]:  # the real one prints nothing
            return []
        found = {kind: [{"accessKey": n} for n, each in self.stub.logins.items() if each["user"] == user and each["kind"] == kind
                        and n not in self.state["gone"]] or None for kind in ("svcaccs", "stsKeys")}
        return {"user": user, **found}

    def accesskey_disable(self, name, given):
        self.key(name)
        self.state["off"].add(name)

    def accesskey_remove(self, name, given):
        try:
            self.key(name)
        except KeyError:
            raise KeyError("XMinioInvalidIAMCredentials") from None  # "The specified service account is not found"
        self.state["gone"].add(name)

    def accesskey_sts_revoke(self, user, option, given):
        self.person(user)
        if not self.revokes:
            raise KeyError("XMinioTokenRevokeNotEnabled")
        self.state["gone"] |= {n for n, each in self.stub.logins.items() if each["user"] == user and each["kind"] == "stsKeys"}


def signed_with(handler, secret):
    """Signature version 4 in the header, computed here again from what was received."""
    given = re.fullmatch(r"AWS4-HMAC-SHA256 Credential=[^/]+/([^,]+), SignedHeaders=([^,]+), Signature=(\w+)", handler.headers["Authorization"])
    scope, names, signature = given.groups()
    path, _, query = handler.path.partition("?")
    parts = sorted(part if "=" in part else f"{part}=" for part in query.split("&") if part)
    headers = "".join(f"{name}:{' '.join(handler.headers.get(name, '').split())}\n" for name in names.split(";"))
    payload = handler.headers.get("x-amz-content-sha256") or sha256(handler.body).hexdigest()
    request = "\n".join((handler.command, path, "&".join(parts), headers, names, payload))
    text = "\n".join(("AWS4-HMAC-SHA256", handler.headers["x-amz-date"], scope, sha256(request.encode()).hexdigest()))
    key = b"AWS4" + secret.encode()
    for part in (*scope.split("/"), text):
        key = hmac.digest(key, part.encode(), "sha256")
    return key.hex() == signature
