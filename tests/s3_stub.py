"""Small S3 stand-in on 127.0.0.1, with http or https. It imitates only what the tests need and proves nothing about AIStor."""

import json
import re
import ssl
import threading
import xml.etree.ElementTree as ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit


class Stub:
    """``answers[operation]`` replaces the normal answer: (status, code, headers) or a function(handler)."""

    def __init__(self, certificate=None):
        self.deployment_id = "fake-deployment-a"
        self.versions = ["test-version"]
        self.info_headers = {}
        self.buckets = {}
        self.objects = {}
        self.requests = []
        self.answers = {}
        self.store_tags = True
        self.metadata_case = str.lower  # what a server does to the names it returns
        self.versioned = False
        self.delete_markers = set()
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
        bucket, _, key = unquote(url.path).lstrip("/").partition("/")
        body = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        kind = "Object" if key else "Bucket"
        operation = {"PUT": "Put" if key or "tagging" in url.query else "Create", "GET": "Get", "HEAD": "Head", "DELETE": "Delete"}[
            handler.command
        ] + kind + ("Tagging" if "tagging" in url.query else "")
        if url.path == "/minio/admin/v4/info":
            operation = "ServerInfo"
        elif operation == "HeadBucket" and not bucket.startswith("avf-"):
            operation = "ScopeCheck"
        self.requests.append((operation, dict(handler.headers)))
        answer = self.answers.get(operation)
        if callable(answer):
            if answer(handler) is not None:
                return  # the function answered, or broke the connection
        elif answer is not None:
            status, code, headers = answer
            return send(handler, status, error(code), headers)
        getattr(self, operation)(handler, bucket, key, body)

    def ServerInfo(self, handler, bucket, key, body):
        info = {"mode": "online", "deploymentID": self.deployment_id, "servers": [{"version": v} for v in self.versions]}
        send(handler, 200, json.dumps(info).encode(), self.info_headers)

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
        text = re.sub(r'\sxmlns="[^"]+"', "", body.decode())
        if self.store_tags:
            self.buckets[bucket] = {t.findtext("Key"): t.findtext("Value") for t in ElementTree.fromstring(text).iter("Tag")}
        send(handler, 200)

    def HeadBucket(self, handler, bucket, key, body):
        send(handler, 200 if bucket in self.buckets else 404)

    def GetBucketTagging(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        tags = self.buckets[bucket]
        if not tags:
            return send(handler, 404, error("NoSuchTagSet"))
        items = "".join(f"<Tag><Key>{name}</Key><Value>{value}</Value></Tag>" for name, value in tags.items())
        send(handler, 200, f"<Tagging><TagSet>{items}</TagSet></Tagging>".encode())

    def DeleteBucket(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        if any(name == bucket for name, _ in self.objects):
            return send(handler, 409, error("BucketNotEmpty"))
        del self.buckets[bucket]
        send(handler, 204)

    def PutObject(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        metadata = {name.lower(): value for name, value in handler.headers.items() if name.lower().startswith("x-amz-meta-")}
        self.objects[(bucket, key)] = (body, metadata)
        send(handler, 200, headers={"ETag": '"stub"', **self.version()})

    def version(self):
        return {"x-amz-version-id": "v1"} if self.versioned else {}

    def GetObject(self, handler, bucket, key, body):
        stored = self.objects.get((bucket, key))
        if stored is None:
            return send(handler, 404, error("NoSuchKey"))
        send(handler, 200, stored[0], stored[1])

    def HeadObject(self, handler, bucket, key, body):
        stored = self.objects.get((bucket, key))
        if stored is None:
            gone = (bucket, key) in self.delete_markers
            return send(handler, 404, headers={"x-amz-delete-marker": "true"} if gone else None)
        send(handler, 200, stored[0], {self.metadata_case(k): v for k, v in stored[1].items()} | self.version())

    def DeleteObject(self, handler, bucket, key, body):
        self.objects.pop((bucket, key), None)
        if self.versioned:
            self.delete_markers.add((bucket, key))
        send(handler, 204, headers={"x-amz-delete-marker": "true", "x-amz-version-id": "v2"} if self.versioned else None)


def error(code):
    return f"<Error><Code>{code}</Code><Message>server text</Message></Error>".encode() if code else b""


def send(handler, status, body=b"", headers=None):
    headers = {"x-amz-request-id": "stub-request", "x-avf-test-stand-in": "yes", **(headers or {})}
    handler.send_response(status)
    for name, value in headers.items():
        if value is not None:
            handler.send_header(name, value)
    if status != 204:
        handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    if handler.command != "HEAD" and status != 204:
        handler.wfile.write(body)
