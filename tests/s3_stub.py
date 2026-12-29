"""Small S3 stand-in on 127.0.0.1, with http or https. It imitates only what the tests need and proves nothing about AIStor."""

import fnmatch
import hmac
import json
import re
import ssl
import threading
import time
import xml.etree.ElementTree as ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from base64 import b64encode
from datetime import datetime, timezone
from hashlib import md5, sha256
from html import escape
from posixpath import normpath
from urllib.parse import parse_qsl, quote, unquote, urlsplit


class Stub:
    """``answers[operation]`` replaces the normal answer: (status, code, headers) or a function(handler)."""

    def __init__(self, certificate=None):
        self.deployment_id = "fake-deployment-a"
        self.versions = ["test-version"]
        self.info_headers = {}
        self.buckets = {}
        self.objects = {}
        self.tags = {}
        self.checksums = {}
        self.secret_key = "synthetic-secret-value"  # of the tests' credential
        self.ahead = 0  # seconds by which its clock is set forward, so that a login expires without a wait
        self.mc_calls = []
        self.sts_errors = 0
        self.mc_answers = {}  # (access key, verb): function(handler, names, options) that answers instead
        self.users = {}  # access key: (secret, policy document). Anyone else is the runner, who may do everything
        self.logins = {}  # access key: an access key or temporary login of a user, made with mc or AssumeRole
        self.faults = set()  # what a faulty server does with these logins, see allowed() and StandInMc
        self.holes = set()  # (access key, operation) that is let through although the policy forbids it
        self.resolves_paths = False  # whether "../" in a path leads elsewhere, as in a faulty server
        self.directory = None  # users that an administrator changes, see tests/directory_stub.py
        self.uploads = {}  # ID: bucket, key, metadata and parts
        self.deletes_full_buckets = False
        self.uploads_block_delete = False  # whether a bucket with an unfinished upload can be deleted
        self.smallest_part = 5 * 1024 * 1024
        self.bucket_policy = None
        self.user_policy = {"Version": "2012-10-17", "Statement": []}
        self.requests = []
        self.answers = {}
        self.store_tags = True
        self.metadata_case = str.lower  # what a server does to the names it returns
        self.versioned = False  # only the headers of a bucket that keeps versions; "history" really keeps them
        self.history = {}  # bucket with versioning switched on: name: versions, the oldest first; no body: a delete marker
        self.delete_markers = set()
        self.version_prefix = "version"
        self.copies = {}  # bucket: the other Stub, to which its changes are copied
        self.rules = {}  # bucket: XML of its replication configuration
        self.copy_fault = None  # function(change, version): what to copy instead, "never", or None for "as it is"
        self.held = None  # a list: changes wait there until deliver()
        self.repeat_create_succeeds = False
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def handle_one_request(self):
                try:
                    super().handle_one_request()
                except (ConnectionError, ValueError):
                    self.close_connection = True

            def do_any(self):
                stub.handle(self)

            do_GET = do_PUT = do_HEAD = do_DELETE = do_POST = do_any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        if certificate:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*certificate)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"{'https' if certificate else 'http'}://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def operations(self):
        return [operation for operation, _ in self.requests]

    def handle(self, handler):
        url = urlsplit(handler.path)
        path = unquote(url.path)
        bucket, _, key = path.lstrip("/").partition("/")
        query = handler.query = dict(parse_qsl(url.query, keep_blank_values=True))
        body = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        handler.body = body
        kind = "Object" if key else "Bucket"
        operation = {"POST": "Post", "PUT": "Put" if key or "tagging" in url.query or "versioning" in query else "Create", "GET": "Get", "HEAD": "Head", "DELETE": "Delete"}[
            handler.command
        ] + kind + ("Tagging" if "tagging" in url.query else "")
        if "versioning" in query:
            operation += "Versioning"
        if "replication" in query:
            operation = "GetBucketReplication"
        if url.path == "/stand-in/mc":
            return self.mc(handler, json.loads(body))
        if url.path == "/stand-in/admin-mc":
            answer = self.directory.mc(json.loads(body))
            if isinstance(answer, tuple):
                return send(handler, answer[0], answer[1].encode())
            return send(handler, 200, "".join(json.dumps({"status": "success", **each}) + "\n" for each in answer).encode())
        if url.path == "/minio/admin/v4/info":
            operation = "ServerInfo"
        elif handler.command == "POST" and url.path == "/" and b"Action=AssumeRole" in body:
            operation = "AssumeRole"
        elif operation == "HeadBucket" and not bucket.startswith("avf-"):
            operation = "ScopeCheck"
        elif not bucket and handler.command == "GET" and url.path == "/":
            operation = "ListBuckets"
        elif operation in ("PutBucketPolicy", "CreateBucket", "DeleteBucket") and "policy" in query:
            operation = "DeleteBucketPolicy" if handler.command == "DELETE" else "PutBucketPolicy"
        elif url.path == "/minio/admin/v4/accountinfo":
            operation = "AccountInfo"
        elif "delete" in query:
            operation = "DeleteObjects"
        elif "uploadId" in query or "uploads" in query:
            operation = {"GET": "ListParts" if key else "ListMultipartUploads", "PUT": "UploadPartCopy" if handler.headers.get("x-amz-copy-source") else "UploadPart", "DELETE": "AbortMultipartUpload",
                         "POST": "CreateMultipartUpload" if "uploads" in query else "CompleteMultipartUpload"}[handler.command]
        elif operation == "GetBucket":
            operation = "GetBucketPolicy" if "policy" in query else "ListObjectVersions" if "versions" in query else "ListObjectsV2" if "list-type" in query else "ListObjects"
        elif operation == "PutObject" and handler.headers.get("x-amz-copy-source"):
            operation = "CopyObject"
        self.requests.append((operation, dict(handler.headers)))
        if "Authorization" not in handler.headers:  # only a link, or nothing
            operation = f"Presigned{operation}"
            self.requests[-1] = (operation, dict(handler.headers))
        answer = self.answers.get(operation)
        if callable(answer):
            if answer(handler) is not None:
                return  # the function answered, or broke the connection
        elif answer is not None:
            status, code, headers = answer
            return send(handler, status, error(code), headers)
        caller = self.user_of(handler, query)
        if self.directory and caller and self.directory.of(caller) and (refused := self.directory.refused(caller, handler)):
            return send(handler, 403, error(refused))
        if operation.startswith("Presigned") and not self.link_is_valid(handler):
            return send(handler, 403, error("AccessDenied"))
        if refused := self.login_refused(handler, query):
            return send(handler, 403, error(refused))
        user = self.user_of(handler, query)
        if user and operation != "AccountInfo" and (user, operation) not in self.holes and not all(
            self.allowed(user, action, resource) for action, resource in self.needed(handler, operation, bucket, key)
        ):
            return send(handler, 403, error("AccessDenied"))
        if self.resolves_paths and ".." in path:  # only after the policy was checked
            bucket, _, key = normpath(unquote(path)).lstrip("/").partition("/")
        getattr(self, operation.removeprefix("Presigned"))(handler, bucket, key, body)

    def user_of(self, handler, query):
        signed = re.search(r"Credential=([^/]+)/", handler.headers.get("Authorization", ""))
        name = signed[1] if signed else query.get("X-Amz-Credential", "").partition("/")[0]
        return name if name in self.users or name in self.logins or (self.directory and self.directory.of(name)) else None

    def login_refused(self, handler, query):
        """For an access key that is gone, or a temporary login that is not complete or not valid any more."""
        signed = re.search(r"Credential=([^/]+)/", handler.headers.get("Authorization", ""))
        name = signed[1] if signed else query.get("X-Amz-Credential", "").partition("/")[0]
        login = self.logins.get(name)
        if login is None:
            return "InvalidAccessKeyId" if re.fullmatch(r"avf-[0-9a-f]{14}\d\d|TEMPORARY\d+", name) else None
        token = handler.headers.get("x-amz-security-token") or query.get("X-Amz-Security-Token")
        if token != login["token"] and "any token" not in self.faults:
            return "InvalidTokenId"
        if self.now() > login["ends"] and "no expiry" not in self.faults:
            return "ExpiredToken"
        return None

    def utc(self, moment):
        """For the program under test, whose clock ``ahead`` does not move."""
        return datetime.fromtimestamp(int(moment - self.ahead), timezone.utc).isoformat().replace("+00:00", "Z")

    def now(self):
        return time.time() + self.ahead

    def secret_of(self, user):
        if self.directory and user not in self.logins and (found := self.directory.of(user)):
            return found[2]["people"][user]["secret"]
        return (self.logins.get(user) or {"secret": self.users.get(user, (self.secret_key,))[0]})["secret"]

    def allowed(self, user, action, resource):
        if login := self.logins.get(user):
            within = login["policy"] is None or "policy is no limit" in self.faults or self.permits(login["policy"], action, resource)
            if login["policy"] and "policy adds rights" in self.faults and self.permits(login["policy"], action, resource):
                return True
            if "no boundary" in self.faults:
                return True
            return within and (self.permits(self.directory.policies_of(user), action, resource) if self.directory and self.directory.of(user)
                               else self.allowed(login["user"], action, resource))
        if self.directory and self.directory.of(user):
            return self.permits(self.directory.policies_of(user), action, resource)
        return self.permits(self.users[user][1], action, resource)

    def permits(self, policy, action, resource):
        effects = {
            s["Effect"] for s in policy["Statement"] if any(fnmatch.fnmatchcase(action, a) for a in s["Action"])
            and any(fnmatch.fnmatchcase(f"arn:aws:s3:::{resource}", pattern) for pattern in s.get("Resource", ["*"]))
        }
        return effects == {"Allow"}

    def needed(self, handler, operation, bucket, key):
        """The permissions of AWS for each request; DeleteObjects decides for each file instead."""
        name, operation = f"{bucket}/{key}", operation.removeprefix("Presigned")
        actions = {
            "HeadObject": "GetObject", "CreateMultipartUpload": "PutObject", "UploadPart": "PutObject",
            "CompleteMultipartUpload": "PutObject", "CopyObject": "PutObject", "UploadPartCopy": "PutObject",
            "ListParts": "ListMultipartUploadParts", "ListObjectsV2": "ListBucket", "HeadBucket": "ListBucket",
            "ListMultipartUploads": "ListBucketMultipartUploads", "ListBuckets": "ListAllMyBuckets",
        }
        if operation in ("DeleteObjects", "AssumeRole"):
            return []
        if operation == "ServerInfo":
            return [("admin:ServerInfo", "")]
        found = [(f"s3:{actions.get(operation, operation)}", name if key else bucket)]
        if operation in ("CopyObject", "UploadPartCopy"):
            found.append(("s3:GetObject", unquote(handler.headers["x-amz-copy-source"]).lstrip("/")))
        return found

    def AssumeRole(self, handler, bucket, key, body):
        asked, user = dict(parse_qsl(body.decode())), self.user_of(handler, {})
        root = self.logins[user]["user"] if user in self.logins else user
        if asked["RoleArn"].startswith("arn:minio:") and "ignores the role" not in self.faults:
            root = asked["RoleArn"].rpartition("/")[2]
            if "login for anyone" not in self.faults:
                self.sts_errors += 1  # one form after the other, because AIStor's pages do not show it
                form = b"<ErrorResponse>%s</ErrorResponse>" if self.sts_errors % 2 else b"%s"
                return send(handler, 403, form % error("AccessDenied"))
        if "refuses wide policies" in self.faults and "s3:*" in asked.get("Policy", ""):
            return send(handler, 400, error("InvalidParameterValue"))
        number = len(self.requests)
        name, token = f"TEMPORARY{number}", f"synthetic-token-{number}-abcdefghijklmnop"
        self.logins[name] = {
            "user": root, "secret": f"synthetic-temporary-{number}", "token": token, "description": None, "kind": "stsKeys",
            "policy": json.loads(asked["Policy"]) if "Policy" in asked else None, "ends": self.now() + int(asked["DurationSeconds"])}
        send(handler, 200, (
            f"<AssumeRoleResponse><AssumeRoleResult><Credentials><AccessKeyId>{name}</AccessKeyId>"
            f"<SecretAccessKey>{self.logins[name]['secret']}</SecretAccessKey><SessionToken>{token}</SessionToken>"
            "<Expiration>2030-01-01T00:00:00Z</Expiration></Credentials></AssumeRoleResult></AssumeRoleResponse>").encode())

    def mc(self, handler, asked):
        """What tests/fake_mc.py was asked to do, decided as AIStor documents it."""
        (caller, secret, *token), arguments = asked["login"], asked["arguments"]
        assert arguments[:2] == ["--json", "admin"], arguments
        kind, verb, _, *arguments = arguments[2:]
        self.mc_calls.append((caller, kind, verb, arguments, asked["environment"]))
        plain, options = [], {}
        while arguments:
            word = arguments.pop(0)
            if word == "--self":
                continue
            if word.startswith("--"):
                options[word] = arguments.pop(0)
            else:
                plain.append(word)
        if answer := self.mc_answers.get((caller, verb)):
            if answer(handler, plain, options) is not None:
                return None
        login = self.logins.get(caller)
        if secret != self.secret_of(caller) or (login and [login["token"]] != (token or [None])):
            return send(handler, 403, b"SignatureDoesNotMatch")
        root = login["user"] if login else caller

        def say(*documents):
            send(handler, 200, "".join(json.dumps({"status": "success", **each}) + "\n" for each in documents).encode())

        if kind == "policy":
            return say({"policiesAttached": plain}) if "attaches policies" in self.faults else send(handler, 403, b"AccessDenied")
        if verb == "create":
            owner = plain[0] if plain else root
            denied = not self.permits({"Statement": [{"Effect": "Allow", "Action": ["*"]}, *self.users[root][1]["Statement"]]},
                                      "admin:CreateServiceAccount", "")
            if (denied and "ignores the deny" not in self.faults) or (owner != root and "keys for anyone" not in self.faults) or (
                    login and login["policy"] and not {"stronger keys", "keys with the same limit"} & self.faults):
                return send(handler, 403, b"AccessDenied")
            if "refuses wide policies" in self.faults and "s3:*" in options.get("--policy", ""):
                return send(handler, 400, b"XMinioMalformedIAMPolicy")
            name = options["--access-key"]
            if name in self.logins:
                return send(handler, 400, b"XMinioIAMServiceAccountNotAllowed")
            if int(options["--expiry-duration"][:-1]) <= 900:  # mc turns it into a time, which is nearer on arrival
                return send(handler, 500, b"InternalError")
            policy = json.loads(options["--policy"]) if "--policy" in options else None
            if login and "keys with the same limit" in self.faults:
                policy = login["policy"]
            self.logins[name] = {"user": owner, "secret": f"synthetic-key-{name}", "token": None, "policy": policy, "kind": "svcaccs",
                                 "description": options["--description"], "ends": self.now() + int(options["--expiry-duration"][:-1])}
            return say({"accessKey": name, "secretKey": self.logins[name]["secret"], "expiration": "2030-01-01T00:00:00Z"})
        current = {n: each for n, each in self.logins.items() if self.now() <= each["ends"] or "no expiry" in self.faults}
        if verb == "ls":
            owner = plain[0] if plain else root
            if owner != root and not {"shows keys to anyone", "lists the caller's keys"} & self.faults:
                return say() if "empty list for others" in self.faults else send(handler, 403, b"AccessDenied")
            owner = root if "lists the caller's keys" in self.faults else owner
            # A key that has ended is still named until the server starts again.
            found = {kind: [{"accessKey": n, "expiration": self.utc(each["ends"])} for n, each in self.logins.items()
                            if each["user"] == owner and each["kind"] == kind and (kind == "svcaccs" or n in current)] or None
                     for kind in ("svcaccs", "stsKeys")}
            return say({"user": owner, **found})
        if plain[0] not in (current if verb == "info" else self.logins) or self.logins[plain[0]]["user"] != root:
            return send(handler, 403, b"AccessDenied") if verb == "info" else send(handler, 400, b"XMinioInvalidIAMCredentials")
        if verb == "info":
            return say({"accessKey": plain[0], "parentUser": root, "description": current[plain[0]]["description"]})
        assert verb == "rm", verb
        if "keeps keys" not in self.faults:
            del self.logins[plain[0]]
        return say({"accessKey": plain[0]})

    def ListBuckets(self, handler, bucket, key, body):
        names = "".join(f"<Bucket><Name>{name}</Name></Bucket>" for name in [*self.buckets, "someone-elses-bucket"])
        send(handler, 200, f"<R><Buckets>{names}</Buckets></R>".encode())

    def PutBucketPolicy(self, handler, bucket, key, body):
        self.bucket_policy = json.loads(body)
        send(handler, 204)

    def DeleteBucketPolicy(self, handler, bucket, key, body):
        self.bucket_policy = None
        send(handler, 204)

    def link_is_valid(self, handler):
        """Signature version 4 in the query, computed here again from what was received."""
        path, _, query = handler.path.partition("?")
        given = dict(parse_qsl(query))
        if "X-Amz-Signature" not in given:
            return False
        signed = "&".join(sorted(part for part in query.split("&") if not part.startswith("X-Amz-Signature=")))
        names = given["X-Amz-SignedHeaders"].split(";")
        headers = "".join(f"{name}:{handler.headers.get(name, '')}\n" for name in names)
        request = "\n".join((handler.command, path, signed, headers, ";".join(names), "UNSIGNED-PAYLOAD"))
        moment, scope = given["X-Amz-Date"], given["X-Amz-Credential"].split("/", 1)[1]
        text = "\n".join(("AWS4-HMAC-SHA256", moment, scope, sha256(request.encode()).hexdigest()))
        user = self.user_of(handler, given)
        key = b"AWS4" + self.secret_of(user).encode()
        for part in (*scope.split("/"), text):
            key = hmac.digest(key, part.encode(), "sha256")
        start = datetime.strptime(moment, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - start).total_seconds()
        return key.hex() == given["X-Amz-Signature"] and age <= int(given["X-Amz-Expires"])

    def DeleteObjects(self, handler, bucket, key, body):
        text = re.sub(r'\sxmlns="[^"]+"', "", body.decode())
        names = [entry.findtext("Key") for entry in ElementTree.fromstring(text).iter("Object")]
        user, xml = self.user_of(handler, handler.query), ""
        for name in names:
            if user and (user, "DeleteObjects") not in self.holes and not self.allowed(user, "s3:DeleteObject", f"{bucket}/{name}"):
                xml += f"<Error><Key>{escape(name)}</Key><Code>AccessDenied</Code></Error>"
                continue
            self.objects.pop((bucket, name), None)
            xml += f"<Deleted><Key>{escape(name)}</Key></Deleted>"
        send(handler, 200, f"<R>{xml}</R>".encode())

    def UploadPartCopy(self, handler, bucket, key, body):
        source = unquote(handler.headers["x-amz-copy-source"]).lstrip("/").partition("/")[::2]
        first, last = map(int, handler.headers["x-amz-copy-source-range"].removeprefix("bytes=").split("-"))
        if upload := self.upload(handler, bucket, key):
            part = upload["parts"][int(handler.query["partNumber"])] = self.objects[source][0][first:last + 1]
            send(handler, 200, f'<R><ETag>"{md5(part).hexdigest()}"</ETag></R>'.encode())

    def ServerInfo(self, handler, bucket, key, body):
        info = {"mode": "online", "deploymentID": self.deployment_id, "servers": [{"version": v} for v in self.versions]}
        send(handler, 200, json.dumps(info).encode(), self.info_headers)

    def AccountInfo(self, handler, bucket, key, body):
        user = self.user_of(handler, {})
        info = {"AccountName": user or "avf-runner", "Policy": self.users[user][1] if user in self.users else self.directory.policies_of(user) if user and self.directory else self.user_policy, "Buckets": [{"name": "someone-elses-bucket"}]}
        send(handler, 200, json.dumps(info).encode())

    def GetBucketPolicy(self, handler, bucket, key, body):
        if self.bucket_policy is None:
            return send(handler, 404, error("NoSuchBucketPolicy"))
        send(handler, 200, json.dumps(self.bucket_policy).encode())

    def ListObjectsV2(self, handler, bucket, key, body):
        self.listing(handler, bucket, handler.query.get("continuation-token") or handler.query.get("start-after", ""), 2)

    def ListObjects(self, handler, bucket, key, body):
        self.listing(handler, bucket, handler.query.get("marker", ""), 1)

    def listing(self, handler, bucket, after, version):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        query = handler.query
        prefix, delimiter = query.get("prefix", ""), query.get("delimiter", "")
        entries = []  # (sort position, xml)
        for name in sorted(k for b, k in self.objects if b == bucket and k.startswith(prefix)):
            head, found, _ = name[len(prefix):].partition(delimiter) if delimiter else (name, "", "")
            entry = (prefix + head + found, "CommonPrefixes") if found else (name, "Contents")
            if entry not in entries and entry[0] > after:
                entries.append(entry)
        limit = int(query.get("max-keys", 1000))
        page, more = entries[:limit], len(entries) > limit
        xml = "".join(
            f"<Contents><Key>{quote(name)}</Key></Contents>" if kind == "Contents"
            else f"<CommonPrefixes><Prefix>{quote(name)}</Prefix></CommonPrefixes>" for name, kind in page
        )
        if more and version == 2:
            xml += f"<NextContinuationToken>{page[-1][0]}</NextContinuationToken>"
        if version == 2:
            xml += f"<KeyCount>{len(page)}</KeyCount>"
        xml = f"<EncodingType>url</EncodingType><IsTruncated>{str(more).lower()}</IsTruncated>{xml}"
        send(handler, 200, f"<ListBucketResult>{xml}</ListBucketResult>".encode())

    def CopyObject(self, handler, bucket, key, body):
        source = unquote(handler.headers["x-amz-copy-source"]).lstrip("/").partition("/")[::2]
        if source not in self.objects:
            return send(handler, 404, error("NoSuchKey"))
        content, metadata = self.objects[source]
        if handler.headers.get("x-amz-metadata-directive") == "REPLACE":
            metadata = sent_metadata(handler)
        self.objects[(bucket, key)] = (content, metadata)
        self.tags[(bucket, key)] = self.tags.get(source, {})
        send(handler, 200, b"<CopyObjectResult><ETag>\"stub\"</ETag></CopyObjectResult>", self.version())

    def PutObjectTagging(self, handler, bucket, key, body):
        if "versionId" in handler.query:
            if version := self.version_of(handler, bucket, key):
                version["tags"] = read_tags(body)
                send(handler, 200, headers={"x-amz-version-id": version["id"]})
                self.travel("tags", bucket, key, version)
            return
        self.tags[(bucket, key)] = read_tags(body)
        send(handler, 200)

    def GetObjectTagging(self, handler, bucket, key, body):
        if "versionId" in handler.query:
            if version := self.version_of(handler, bucket, key):
                send(handler, 200, tagging(version.get("tags", {})), {"x-amz-version-id": version["id"]})
            return
        send(handler, 200, tagging(self.tags.get((bucket, key), {})))

    def DeleteObjectTagging(self, handler, bucket, key, body):
        self.tags.pop((bucket, key), None)
        send(handler, 204)

    def CreateMultipartUpload(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        upload_id = f"upload-{len(self.requests)}"
        self.uploads[upload_id] = {"name": (bucket, key), "metadata": sent_metadata(handler), "parts": {},
                                   "tags": dict(parse_qsl(handler.headers.get("x-amz-tagging", "")))}
        send(handler, 200, f"<R><UploadId>{upload_id}</UploadId></R>".encode())

    def upload(self, handler, bucket, key):
        found = self.uploads.get(handler.query["uploadId"])
        if found is None or found["name"] != (bucket, key):
            send(handler, 404, error("NoSuchUpload"))
            return None
        return found

    def UploadPart(self, handler, bucket, key, body):
        if upload := self.upload(handler, bucket, key):
            upload["parts"][int(handler.query["partNumber"])] = body
            send(handler, 200, headers={"ETag": f'"{md5(body).hexdigest()}"'})

    def ListParts(self, handler, bucket, key, body):
        if upload := self.upload(handler, bucket, key):
            xml = "".join(f"<Part><PartNumber>{n}</PartNumber><Size>{len(b)}</Size></Part>" for n, b in sorted(upload["parts"].items()))
            send(handler, 200, f"<R><IsTruncated>false</IsTruncated>{xml}</R>".encode())

    def ListMultipartUploads(self, handler, bucket, key, body):
        query = handler.query
        after = (query.get("key-marker", ""), query.get("upload-id-marker", ""))
        found = sorted(
            (upload["name"][1], upload_id) for upload_id, upload in self.uploads.items()
            if upload["name"][0] == bucket and upload["name"][1].startswith(query.get("prefix", ""))
        )
        found = [entry for entry in found if entry > after]
        page = found[:int(query.get("max-uploads", 1000))]
        xml = "".join(f"<Upload><Key>{name}</Key><UploadId>{upload_id}</UploadId></Upload>" for name, upload_id in page)
        if len(found) > len(page):
            xml += f"<NextKeyMarker>{page[-1][0]}</NextKeyMarker><NextUploadIdMarker>{page[-1][1]}</NextUploadIdMarker>"
        send(handler, 200, f"<R><IsTruncated>{str(len(found) > len(page)).lower()}</IsTruncated>{xml}</R>".encode())

    def AbortMultipartUpload(self, handler, bucket, key, body):
        if self.upload(handler, bucket, key):
            del self.uploads[handler.query["uploadId"]]
            send(handler, 204)

    def CompleteMultipartUpload(self, handler, bucket, key, body):
        if not (upload := self.upload(handler, bucket, key)):
            return
        text = re.sub(r'\sxmlns="[^"]+"', "", body.decode())
        wanted = [(int(p.findtext("PartNumber")), p.findtext("ETag")) for p in ElementTree.fromstring(text).iter("Part")]
        numbers, parts = [number for number, _ in wanted], upload["parts"]
        if numbers != sorted(set(numbers)):
            return send(handler, 400, error("InvalidPartOrder"))
        if any(n not in parts or etag.strip('"') != md5(parts[n]).hexdigest() for n, etag in wanted):
            return send(handler, 400, error("InvalidPart"))
        if any(len(parts[n]) < self.smallest_part for n in numbers[:-1]):
            return send(handler, 400, error("EntityTooSmall"))
        del self.uploads[handler.query["uploadId"]]
        content = b"".join(parts[n] for n in numbers)
        if bucket in self.history:
            version = self.add_version(bucket, key, content, upload["metadata"])
            stored = self.history[bucket][key][-1]
            stored["tags"] = upload["tags"]
            self.travel("write", bucket, key, stored)
            return send(handler, 200, b'<R><ETag>"stub-2"</ETag></R>', {"x-amz-version-id": version})
        self.objects[(bucket, key)] = (content, upload["metadata"])
        send(handler, 200, b'<R><ETag>"stub-2"</ETag></R>', self.version())

    def PutBucketVersioning(self, handler, bucket, key, body):
        if b"<Status>Enabled</Status>" in body:
            self.history.setdefault(bucket, {})
        send(handler, 200)

    def GetBucketVersioning(self, handler, bucket, key, body):
        send(handler, 200, b"<R><Status>Enabled</Status></R>" if bucket in self.history else b"<R/>")

    def add_version(self, bucket, key, body=None, metadata=None):
        """Without a body, a delete marker."""
        version = {"id": f"{self.version_prefix}-{len(self.requests)}", "body": body, "metadata": metadata}
        self.history[bucket].setdefault(key, []).append(version)
        self.show_current(bucket, key)
        return version["id"]

    # Copies to another Stub. A change is "write", "tags" or "delete".

    def travel(self, change, bucket, key, version):
        if bucket not in self.copies:
            return
        version["status"] = "PENDING"
        if self.held is not None:
            self.held.append((change, bucket, key, version))
        else:
            self.copy(change, bucket, key, version)

    def deliver(self):
        held, self.held = self.held, None
        for change in held:
            self.copy(*change)

    def copy(self, change, bucket, key, version):
        there = self.copies[bucket].history[bucket]
        sent = self.copy_fault(change, version) if self.copy_fault else None
        if sent == "never":
            return
        version["status"] = "COMPLETED"
        if sent == "lost":
            return
        others = [v for v in there.get(key, []) if v["id"] != version["id"]]
        if change != "delete":
            place = [v["id"] for v in there.get(key, [])]
            others.insert(place.index(version["id"]) if version["id"] in place else len(others), {**version, "status": "REPLICA", **(sent or {})})
        there[key] = others
        self.copies[bucket].show_current(bucket, key)

    def GetBucketReplication(self, handler, bucket, key, body):
        if bucket not in self.rules:
            return send(handler, 404, error("ReplicationConfigurationNotFoundError"))
        send(handler, 200, self.rules[bucket].encode())

    def show_current(self, bucket, key):
        """Requests that name no version see only the newest one."""
        self.objects.pop((bucket, key), None)
        self.delete_markers.discard((bucket, key))
        versions = self.history[bucket].get(key)
        if not versions:
            self.history[bucket].pop(key, None)
        elif versions[-1]["body"] is None:
            self.delete_markers.add((bucket, key))
        else:
            self.objects[(bucket, key)] = (versions[-1]["body"], versions[-1]["metadata"])

    def version_of(self, handler, bucket, key):
        """The version that the request names. Answers itself if there is none or if it is a delete marker."""
        wanted = handler.query["versionId"]
        found = next((v for v in self.history.get(bucket, {}).get(key, []) if v["id"] == wanted), None)
        if found is None:
            send(handler, 404, error("NoSuchVersion"))
        elif found["body"] is None:
            send(handler, 405, error("MethodNotAllowed"), {"x-amz-delete-marker": "true"})
            return None
        return found

    def ListObjectVersions(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        xml = ""
        for name, versions in sorted(self.history.get(bucket, {}).items()):
            for version in reversed(versions) if name.startswith(handler.query.get("prefix", "")) else ():
                kind, newest = "Version" if version["body"] is not None else "DeleteMarker", str(version is versions[-1]).lower()
                xml += f"<{kind}><Key>{name}</Key><VersionId>{version['id']}</VersionId><IsLatest>{newest}</IsLatest></{kind}>"
        send(handler, 200, f"<R><IsTruncated>false</IsTruncated>{xml}</R>".encode())

    def ScopeCheck(self, handler, bucket, key, body):
        send(handler, 403)

    def CreateBucket(self, handler, bucket, key, body):
        if bucket in self.buckets and not self.repeat_create_succeeds:
            return send(handler, 409, error("BucketAlreadyOwnedByYou"))
        self.buckets.setdefault(bucket, {})
        send(handler, 200)

    def PutBucketTagging(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        if self.store_tags:
            self.buckets[bucket] = read_tags(body)
        send(handler, 200)

    def HeadBucket(self, handler, bucket, key, body):
        send(handler, 200 if bucket in self.buckets else 404)

    def GetBucketTagging(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        tags = self.buckets[bucket]
        if not tags:
            return send(handler, 404, error("NoSuchTagSet"))
        send(handler, 200, tagging(tags))

    def DeleteBucket(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        if not self.deletes_full_buckets and any(name == bucket for name, _ in [
            *self.objects, *((bucket, name) for name in self.history.get(bucket, {})), *(upload["name"] for upload in self.uploads.values() if self.uploads_block_delete)
        ]):
            return send(handler, 409, error("BucketNotEmpty"))
        del self.buckets[bucket]
        self.history.pop(bucket, None)
        send(handler, 204)

    def PutObject(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        stored = self.objects.get((bucket, key))
        wanted, sent = handler.headers.get("If-Match"), handler.headers.get("x-amz-checksum-sha256")
        if (stored and handler.headers.get("If-None-Match")) or (wanted and wanted != f'"{md5(stored[0]).hexdigest()}"'):
            return send(handler, 412, error("PreconditionFailed"))
        for given, actual in ((sent, sha256(body)), (handler.headers.get("Content-MD5"), md5(body))):
            if given and given != b64encode(actual.digest()).decode():
                return send(handler, 400, error("BadDigest"))
        if bucket in self.history:
            version = self.add_version(bucket, key, body, sent_metadata(handler))
            stored = self.history[bucket][key][-1]
            stored["tags"] = dict(parse_qsl(handler.headers.get("x-amz-tagging", "")))
            self.travel("write", bucket, key, stored)
            return send(handler, 200, headers={"ETag": '"stub"', "x-amz-version-id": version})
        self.objects[(bucket, key)] = (body, sent_metadata(handler))
        self.checksums[(bucket, key)] = sent
        self.tags.pop((bucket, key), None)
        send(handler, 200, headers={"ETag": '"stub"', **self.version()})

    def version(self):
        return {"x-amz-version-id": "v1"} if self.versioned else {}

    def GetObject(self, handler, bucket, key, body):
        if "versionId" in handler.query:
            if version := self.version_of(handler, bucket, key):
                send(handler, 200, version["body"], {**version["metadata"], "ETag": '"stub"', "x-amz-version-id": version["id"]})
            return
        stored = self.objects.get((bucket, key))
        if stored is None:
            gone = {"x-amz-delete-marker": "true"} if bucket in self.history and (bucket, key) in self.delete_markers else None
            return send(handler, 404, error("NoSuchKey"), gone)
        body, etag = stored[0], f'"{md5(stored[0]).hexdigest()}"'
        headers = {**stored[1], "ETag": etag}
        if handler.headers.get("If-Match", etag) != etag:
            return send(handler, 412, error("PreconditionFailed"))
        if handler.headers.get("If-None-Match") == etag:
            return send(handler, 304, headers={"ETag": etag})
        if wanted := handler.headers.get("Range"):
            first, last = map(int, wanted.removeprefix("bytes=").split("-"))
            headers["Content-Range"] = f"bytes {first}-{last}/{len(body)}"
            return send(handler, 206, body[first:last + 1], headers)
        send(handler, 200, body, headers)

    def HeadObject(self, handler, bucket, key, body):
        if "versionId" in handler.query:
            if version := self.version_of(handler, bucket, key):
                send(handler, 200, version["body"], {**version["metadata"], "x-amz-version-id": version["id"], "x-amz-replication-status": version.get("status")})
            return
        stored = self.objects.get((bucket, key))
        if stored is None:
            gone = (bucket, key) in self.delete_markers
            return send(handler, 404, headers={"x-amz-delete-marker": "true"} if gone else None)
        checksum = self.checksums.get((bucket, key)) if handler.headers.get("x-amz-checksum-mode") == "ENABLED" else None
        send(handler, 200, stored[0], {self.metadata_case(k): v for k, v in stored[1].items()} | self.version()
             | {"x-amz-checksum-sha256": checksum})

    def DeleteObject(self, handler, bucket, key, body):
        if wanted := handler.query.get("versionId"):
            versions = self.history.get(bucket, {}).get(key, [])
            gone = [version for version in versions if version["id"] == wanted]
            versions[:] = [version for version in versions if version["id"] != wanted]
            if bucket in self.history:
                self.show_current(bucket, key)
            for version in gone:
                self.travel("delete", bucket, key, version)
            return send(handler, 204, headers={"x-amz-version-id": wanted})
        if bucket in self.history:
            version = self.add_version(bucket, key)
            self.travel("write", bucket, key, self.history[bucket][key][-1])
            return send(handler, 204, headers={"x-amz-delete-marker": "true", "x-amz-version-id": version})
        self.objects.pop((bucket, key), None)
        if self.versioned:
            self.delete_markers.add((bucket, key))
        send(handler, 204, headers={"x-amz-delete-marker": "true", "x-amz-version-id": "v2"} if self.versioned else None)


def sent_metadata(handler):
    return {name.lower(): value for name, value in handler.headers.items() if name.lower().startswith("x-amz-meta-")}


def read_tags(body):
    text = re.sub(r'\sxmlns="[^"]+"', "", body.decode())
    return {t.findtext("Key"): t.findtext("Value") for t in ElementTree.fromstring(text).iter("Tag")}


def tagging(tags):
    items = "".join(f"<Tag><Key>{name}</Key><Value>{value}</Value></Tag>" for name, value in tags.items())
    return f"<Tagging><TagSet>{items}</TagSet></Tagging>".encode()


def error(code):
    return f"<Error><Code>{code}</Code><Message>server text</Message></Error>".encode() if code else b""


def send(handler, status, body=b"", headers=None):
    headers = {"x-amz-request-id": "stub-request", "x-avf-test-stand-in": "yes", **(headers or {})}
    handler.send_response(status)
    for name, value in headers.items():
        if value is not None:
            handler.send_header(name, value)
    if status not in (204, 304):
        handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if handler.command != "HEAD" and status not in (204, 304):
        handler.wfile.write(body)
