"""Small S3 stand-in on 127.0.0.1, with http or https. It imitates only what the tests need and proves nothing about AIStor."""

import json
import re
import ssl
import threading
import xml.etree.ElementTree as ElementTree
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from hashlib import md5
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
        self.uploads = {}  # ID: bucket, key, metadata and parts
        self.uploads_block_delete = False  # whether a bucket with an unfinished upload can be deleted
        self.smallest_part = 5 * 1024 * 1024
        self.bucket_policy = None
        self.user_policy = {"Version": "2012-10-17", "Statement": []}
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
        query = handler.query = dict(parse_qsl(url.query, keep_blank_values=True))
        body = handler.rfile.read(int(handler.headers.get("Content-Length") or 0))
        kind = "Object" if key else "Bucket"
        operation = {"POST": "Post", "PUT": "Put" if key or "tagging" in url.query else "Create", "GET": "Get", "HEAD": "Head", "DELETE": "Delete"}[
            handler.command
        ] + kind + ("Tagging" if "tagging" in url.query else "")
        if url.path == "/minio/admin/v4/info":
            operation = "ServerInfo"
        elif operation == "HeadBucket" and not bucket.startswith("avf-"):
            operation = "ScopeCheck"
        elif url.path == "/minio/admin/v4/accountinfo":
            operation = "AccountInfo"
        elif "uploadId" in query or "uploads" in query:
            operation = {"GET": "ListParts" if key else "ListMultipartUploads", "PUT": "UploadPart", "DELETE": "AbortMultipartUpload",
                         "POST": "CreateMultipartUpload" if "uploads" in query else "CompleteMultipartUpload"}[handler.command]
        elif operation == "GetBucket":
            operation = "GetBucketPolicy" if "policy" in query else "ListObjectsV2" if "list-type" in query else "ListObjects"
        elif operation == "PutObject" and handler.headers.get("x-amz-copy-source"):
            operation = "CopyObject"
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

    def AccountInfo(self, handler, bucket, key, body):
        info = {"AccountName": "avf-runner", "Policy": self.user_policy, "Buckets": [{"name": "someone-elses-bucket"}]}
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
        self.tags[(bucket, key)] = read_tags(body)
        send(handler, 200)

    def GetObjectTagging(self, handler, bucket, key, body):
        send(handler, 200, tagging(self.tags.get((bucket, key), {})))

    def DeleteObjectTagging(self, handler, bucket, key, body):
        self.tags.pop((bucket, key), None)
        send(handler, 204)

    def CreateMultipartUpload(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        upload_id = f"upload-{len(self.requests)}"
        self.uploads[upload_id] = {"name": (bucket, key), "metadata": sent_metadata(handler), "parts": {}}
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
        xml = "".join(
            f"<Upload><Key>{upload['name'][1]}</Key><UploadId>{upload_id}</UploadId></Upload>"
            for upload_id, upload in self.uploads.items()
            if upload["name"][0] == bucket and upload["name"][1].startswith(handler.query.get("prefix", ""))
        )
        send(handler, 200, f"<R><IsTruncated>false</IsTruncated>{xml}</R>".encode())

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
        self.objects[(bucket, key)] = (b"".join(parts[n] for n in numbers), upload["metadata"])
        del self.uploads[handler.query["uploadId"]]
        send(handler, 200, b'<R><ETag>"stub-2"</ETag></R>', self.version())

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
        if any(name == bucket for name, _ in [
            *self.objects, *(upload["name"] for upload in self.uploads.values() if self.uploads_block_delete)
        ]):
            return send(handler, 409, error("BucketNotEmpty"))
        del self.buckets[bucket]
        send(handler, 204)

    def PutObject(self, handler, bucket, key, body):
        if bucket not in self.buckets:
            return send(handler, 404, error("NoSuchBucket"))
        self.objects[(bucket, key)] = (body, sent_metadata(handler))
        self.tags.pop((bucket, key), None)
        send(handler, 200, headers={"ETag": '"stub"', **self.version()})

    def version(self):
        return {"x-amz-version-id": "v1"} if self.versioned else {}

    def GetObject(self, handler, bucket, key, body):
        stored = self.objects.get((bucket, key))
        if stored is None:
            return send(handler, 404, error("NoSuchKey"))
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
