"""Real S3 adapter built on boto3. The engine decides whether a real cluster may be used.

boto3 is configured to send each request once, to one endpoint, with only the credentials given
here. Retries, redirects, proxies, ~/.aws files and AWS_* variables could each hide what was sent.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from typing import Any, Iterator
from urllib.parse import quote, urlencode
from xml.etree import ElementTree

import boto3
import botocore.session
from botocore import exceptions as sdk
from botocore.auth import S3SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.config import Config
from botocore.configprovider import BOTOCORE_DEFAUT_SESSION_VARIABLES
from botocore.credentials import Credentials as SigningCredentials
from botocore.httpsession import URLLib3Session
from botocore.loaders import Loader
from urllib3.exceptions import HTTPError

from .config import LABEL_PATTERN, is_local_http
from .credentials import Credentials
from .registry import FIXED_BUCKET
from .tenant_keys import TenantKeys
from .errors import (
    AUTHORIZATION_CODES,
    BUSY_CODES,
    ServiceBusy,
    AdapterError,
    BucketNotEmpty,
    BucketVersioned,
    StorageFull,
    PermissionDenied,
    ProductError,
    RequestNotSent,
    RequestTimeout,
    ResourceAlreadyExists,
    ResourceNotFound,
    ResponseLost,
)


OWNED_PREFIX = "avf-"
MARKER_TAG = "avf-ownership-marker"
FIXED_TAG = ("avf-fixed-bucket", "replication")  # on buckets that were set up by hand and stay (ADR-0008)
STAND_IN_HEADER = "x-avf-test-stand-in"
ACCOUNT_INFO_PATH = "/minio/admin/v4/accountinfo"  # what mc calls AccountInfo
MAX_POLICY_BYTES = 20 * 1024  # the AWS limit for a bucket policy
MAX_POLICY_DEPTH = 20
SERVER_INFO_PATH = "/minio/admin/v4/info?metrics=false"
MAX_SERVER_INFO_BYTES = 8 * 1024 * 1024
BUSY_STATUSES = {408, 429, 502, 503, 504}
SUCCESS_STATUS = {"abort_multipart_upload": {204}, "delete_bucket_policy": {200, 204}, "put_bucket_policy": {200, 204}, "delete_bucket": {204}, "delete_object": {204}, "put_bucket_tagging": {200, 204}}  # else 200
# Documented refusals that S3 may send inside a 200 answer to a completion.
REFUSED_COMPLETIONS = {"EntityTooSmall", "InvalidPart", "InvalidPartOrder", "NoSuchUpload"}
ERROR_CODE = re.compile(r"[A-Za-z][A-Za-z0-9]{2,63}")
OBJECT_OPERATIONS = {
    "copy_object", "delete_object", "delete_object_tagging", "get_object", "get_object_tagging", "head_object",
    "put_object", "put_object_tagging",
}
# Read by boto3 or Python directly: they load code, write TLS keys to disk or add headers.
REFUSED_VARIABLES = (
    "AWS_LAMBDA_FUNCTION_NAME", "BOTOCORE_EXPERIMENTAL__PLUGINS", "BOTO_EXPERIMENTAL__ADD_PROXY_HOST_HEADER", "SSLKEYLOGFILE",
)


class UnexpectedAnswer(AdapterError):
    """Something other than S3 answered, or it tried to send us elsewhere. Proves nothing."""

    code = "UnexpectedAnswer"
    category = "connectivity"


class CredentialNotLimited(AdapterError):
    """The credential reaches beyond the framework's own names, so it is not the dedicated one."""

    code = "CredentialNotLimited"
    category = "authorization"


class S3Adapter:
    REQUIRED_PERMISSIONS = frozenset(
        {
            "admin:ServerInfo",
            "s3:CreateBucket",
            "s3:DeleteBucket",
            "s3:DeleteObject",
            "s3:GetBucketPolicy",
            "s3:GetBucketTagging",
            "s3:GetObject",
            "s3:ListBucket",
            "s3:PutBucketTagging",
            "s3:PutObject",
        }
    )

    def __init__(
        self,
        *,
        endpoint: str,
        credentials: Credentials,
        request_timeout_seconds: float,
        max_object_size_bytes: int,
        region: str = "us-east-1",
        ca_bundle: str | None = None,
    ):
        # Only a test server may use plain http, and only on this machine.
        self.execution_target = "LOCAL_STAND_IN" if is_local_http(endpoint) else "AISTOR"
        for name in REFUSED_VARIABLES:
            if os.environ.get(name):
                raise ValueError(f"unset the environment variable {name} first")
        if ca_bundle:
            open(ca_bundle, "rb").close()  # otherwise a missing file looks like a failed connection
        self.login = credentials
        self.clock_difference: float | None = None  # seconds by which the server of the last answer is ahead; None is unknown
        self._options = {
            "endpoint": endpoint, "request_timeout_seconds": request_timeout_seconds,
            "max_object_size_bytes": max_object_size_bytes, "region": region, "ca_bundle": ca_bundle,
        }
        self.keys = TenantKeys(endpoint, credentials, ca_bundle)
        self.last_answer: dict[str, Any] = {}
        self._sent_status: int | None = None
        self.secret_values = credentials.secret_values
        # Known only after check_target has asked the cluster itself.
        self.cluster_identity: str | None = None
        self.aistor_version: str | None = None
        self.server_count: int | None = None
        self.request_timeout_seconds = request_timeout_seconds
        self.max_object_size_bytes = max_object_size_bytes
        core = botocore.session.Session(
            # Drop every environment variable and configuration file source.
            session_vars={
                name: (None, None, default, convert)
                for name, (_, _, default, convert) in BOTOCORE_DEFAUT_SESSION_VARIABLES.items()
            }
        )
        core.set_config_variable("config_file", os.devnull)
        core.set_config_variable("credentials_file", os.devnull)
        # Without this, files in ~/.aws/models could replace the definition of S3 itself.
        core.register_component(
            "data_loader", Loader(extra_search_paths=[Loader.BUILTIN_DATA_PATH], include_default_search_paths=False)
        )
        session = boto3.session.Session(botocore_session=core)
        common = {
            "endpoint_url": endpoint, "region_name": region, "aws_access_key_id": credentials.access_key,
            "aws_secret_access_key": credentials.secret_key, "aws_session_token": credentials.session_token,
            "verify": ca_bundle or True,
        }
        once = Config(
            connect_timeout=request_timeout_seconds,
            read_timeout=request_timeout_seconds,
            retries={"total_max_attempts": 1, "mode": "standard"},
            proxies={},
            user_agent="aistor-validation",
        )
        self._make_sts = lambda: session.client("sts", config=once, **common)
        self._client = session.client(
            "s3",
            **common,
            config=once.merge(Config(
                signature_version="s3v4",  # the default for presigned links would be an older one
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            )),
        )
        self._endpoint = endpoint.rstrip("/")
        self._signer = S3SigV4Auth(
            SigningCredentials(credentials.access_key, credentials.secret_key, credentials.session_token), "s3", region
        )
        self._http = URLLib3Session(
            verify=ca_bundle or True, proxies={}, timeout=(request_timeout_seconds, request_timeout_seconds)
        )
        events = self._client.meta.events
        events.register_first("needs-retry.s3", _never_retry)
        events.register_first("before-call.s3", _never_redirect)
        # Wildcards run before "before-parse.s3.*", where boto3 rewrites the status.
        events.register_first("before-parse.*.*", self._note_status)
        events.register("before-parse.s3.GetBucketReplication", self._note_permanent_deletes)

    def missing_permissions(self) -> None:
        """S3 cannot list its own permissions; None means unknown."""

    def check_target(self) -> None:
        """Read-only. Run before anything is changed, by both run and reconcile.

        Asks the cluster for its deployment ID, and refuses a credential that can look at any
        bucket, such as an administrator's. It cannot prove narrower limits. The caller compares the ID with the profile.
        """
        self.cluster_identity = self.aistor_version = self.server_count = None
        headers, info = self._admin_read(SERVER_INFO_PATH)
        # A local port may be a tunnel to a real cluster, so a stand-in must identify itself.
        if self.execution_target == "LOCAL_STAND_IN" and headers.get(STAND_IN_HEADER) != "yes":
            raise UnexpectedAnswer("the local server is not the test stand-in")
        identity = info.get("deploymentID")
        if not isinstance(identity, str) or not LABEL_PATTERN.fullmatch(identity):
            raise UnexpectedAnswer("the cluster did not report a deployment ID")
        try:
            self._send("head_bucket", Bucket=f"scope-check-{uuid.uuid4().hex}")
        except PermissionDenied:
            pass
        except ResourceNotFound:
            raise CredentialNotLimited("the credential can look outside the framework's names") from None
        else:
            raise CredentialNotLimited("the credential can look outside the framework's names")
        servers = info.get("servers")
        if isinstance(servers, list) and servers:
            versions = {server.get("version") if isinstance(server, dict) else None for server in servers}
            version = versions.pop() if len(versions) == 1 else "MIXED"
            if isinstance(version, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:_-]{0,63}", version):
                self.aistor_version = version
            self.server_count = len(servers)
        self.cluster_identity = identity

    def check_tenant(self, user: str) -> None:
        """Read-only: this credential works, belongs to that tenant, and sees nothing outside the framework's names.

        Whether it reaches another tenant is what the tests find out, so it is not decided here.
        """
        if self._signer.credentials.access_key != f"avf-{user}":  # else the report would name the wrong user and policy
            raise CredentialNotLimited("the credential belongs to another user")

        def look(bucket: str) -> str:
            try:
                self._send("head_bucket", Bucket=f"{bucket}-{uuid.uuid4().hex}")
            except PermissionDenied:
                return "refused"
            except ResourceNotFound:
                pass
            return "visible"

        tenant = "-".join(user.split("-")[:2])
        if look(f"avf-{tenant}") != "visible" or look("scope-check") != "refused":
            raise CredentialNotLimited("the credential is not the expected one for this tenant")

    def as_login(self, credentials: Credentials) -> S3Adapter:
        """The same connection for another credential."""
        return S3Adapter(credentials=credentials, **self._options)

    def forget_connections(self) -> None:
        """The next request opens a new one, so that it can reach another server of the cluster."""
        self._client.close()
        self._http.close()

    def temporary_login(self, seconds: int, policy: dict[str, Any] | None = None, role: str | None = None) -> Credentials:
        """For the user of this credential, unless ``role`` names another one. The answer never reaches the evidence."""
        sts = self._make_sts()
        sts.meta.events.register_first("before-parse.*.*", self._note_status)
        sts.meta.events.register("before-parse.sts.AssumeRole", _same_error_form)
        # boto3 demands a role. AIStor documents that it ignores one that is not its own.
        options = {"RoleArn": role or "arn:aws:iam::000000000000:role/avf-ignored", "RoleSessionName": "avf", "DurationSeconds": seconds}
        if policy is not None:
            options["Policy"] = json.dumps(policy)
        try:
            found = self._send("assume_role", None, sts, **options)["Credentials"]
            return Credentials(found["AccessKeyId"], found["SecretAccessKey"], _filled(found["SessionToken"]))
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the temporary login could not be understood") from None

    def read_server_info(self) -> None:
        """Whether this credential may read it. The content is dropped."""
        self._admin_read(SERVER_INFO_PATH)

    def list_buckets(self) -> list[str]:
        """Every name this credential is shown. They may belong to others, so keep them out of the evidence."""
        try:
            return [bucket["Name"] for bucket in self._send("list_buckets").get("Buckets", [])]
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the list of buckets could not be understood") from None

    def _admin_read(self, path: str) -> tuple[Any, dict[str, Any]]:
        """A read-only admin request, sent like the S3 ones: once, with no redirect or proxy."""
        self.last_answer = {}
        with _transport_errors():
            request = AWSRequest("GET", self._endpoint + path, headers={"User-Agent": "aistor-validation"}, stream_output=True)
            self._signer.add_auth(request)
            response = self._http.send(request.prepare())
        self._remember({"HTTPStatusCode": response.status_code, "HTTPHeaders": response.headers})
        body = self._read_body(response.raw, MAX_SERVER_INFO_BYTES)
        if response.status_code in (401, 403):
            refusal = PermissionDenied("the service refused the credential or permission")
            code = re.search(rb'"Code"\s*:\s*"([A-Za-z]{3,64})"|<Code>([A-Za-z]{3,64})</Code>', body)
            from_service = _from_s3({"HTTPHeaders": response.headers})
            refusal.code = (code[1] or code[2]).decode() if code and from_service else "UnclearAnswer"
            raise refusal
        if response.status_code in BUSY_STATUSES:
            raise ServiceBusy("the service is busy")
        try:
            info = json.loads(body)
        except (ValueError, RecursionError):
            info = None
        if response.status_code != 200 or not isinstance(info, dict):
            raise UnexpectedAnswer("the server information could not be understood")
        return response.headers, info

    # -- operations --------------------------------------------------------------

    def create_bucket(self, name: str) -> None:
        _owned(name)
        self._send("create_bucket", Bucket=name)

    def tag_bucket(self, name: str, ownership_marker: str, **more: str) -> None:
        """Replaces all tags, so call it only on a bucket this run has just created."""
        _owned(name)
        tags = {MARKER_TAG: ownership_marker, **more}
        self._send("put_bucket_tagging", Bucket=name, Tagging={"TagSet": [{"Key": k, "Value": v} for k, v in tags.items()]})

    def bucket_tags(self, name: str) -> dict[str, str]:
        try:
            return {tag["Key"]: tag["Value"] for tag in self._send("get_bucket_tagging", Bucket=name)["TagSet"]}
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the tags could not be understood") from None

    def put_bucket_policy(self, name: str, document: dict[str, Any]) -> None:
        _owned(name)
        self._send("put_bucket_policy", Bucket=name, Policy=json.dumps(document))

    def delete_bucket_policy(self, name: str) -> None:
        _owned(name)
        self._send("delete_bucket_policy", Bucket=name)

    def put_object(self, bucket: str, key: str, body: bytes, metadata: dict[str, str], **conditions: str) -> None:
        """``conditions``: IfMatch, IfNoneMatch, ChecksumSHA256 or ContentMD5, named as in boto3."""
        _owned(bucket, key)
        if len(body) > self.max_object_size_bytes:
            raise RequestNotSent("object is larger than the configured limit")
        answer = self._send("put_object", Bucket=bucket, Key=key, Body=body, Metadata=metadata, **conditions)
        if not answer.get("ETag"):
            raise UnexpectedAnswer("the write was not confirmed with an ETag")
        _refuse_versions(answer)

    def get_object(self, bucket: str, key: str) -> bytes:
        return self._content(self._send("get_object", Bucket=bucket, Key=key))

    def _content(self, answer: dict[str, Any]) -> bytes:
        return self._read_body(answer["Body"]._raw_stream, self.max_object_size_bytes, answer.get("ContentLength"))

    def _read_body(self, stream: Any, limit: int, length: int | None = None) -> bytes:
        """``length`` is what the service announced. Less than that is a lost connection, not wrong content."""
        # boto3's own read() waits for a full chunk, so a slow trickle would outlast the deadline.
        deadline = time.monotonic() + self.request_timeout_seconds
        body = b""
        try:
            while chunk := stream.read1(65536):
                body += chunk
                if len(body) > limit:
                    raise UnexpectedAnswer("the answer is larger than the configured limit")
                if time.monotonic() > deadline:
                    raise RequestTimeout("the answer took too long")
        except HTTPError:
            raise ResponseLost("the answer was not received completely") from None
        finally:
            stream.close()
        if length is not None and len(body) != length:
            raise ResponseLost("the answer was not received completely")
        return body

    def read_object(
        self, bucket: str, key: str, *, byte_range: str | None = None, if_match: str | None = None,
        if_none_match: str | None = None,
    ) -> dict[str, Any]:
        """Like get_object, but "not modified" and "condition failed" are answers, not errors."""
        options = {"Range": byte_range, "IfMatch": if_match, "IfNoneMatch": if_none_match}
        try:
            answer = self._send("get_object", {200, 206}, Bucket=bucket, Key=key, **{k: v for k, v in options.items() if v})
        except AdapterError:
            status = self.last_answer.get("http_status")
            if status in (304, 412) and "request_id" in self.last_answer:
                return {"status": status, "body": b"", "etag": None, "content_range": None}
            raise
        if not answer.get("ETag"):  # without one, a condition on it could not be tested
            raise UnexpectedAnswer("the object was returned without an ETag")
        return {
            "status": self.last_answer["http_status"],
            "body": self._content(answer),
            "etag": answer.get("ETag"),
            "content_range": answer.get("ContentRange"),
        }

    def copy_object(
        self, bucket: str, source: str, key: str, metadata: dict[str, str] | None, source_bucket: str | None = None
    ) -> None:
        """Within one bucket, unless ``source_bucket`` names another. With ``metadata`` the copy gets that instead of the source's."""
        _owned(source_bucket or bucket, source)
        _owned(bucket, key)
        options = {} if metadata is None else {"MetadataDirective": "REPLACE", "Metadata": metadata}
        answer = self._send(
            "copy_object", Bucket=bucket, Key=key, CopySource={"Bucket": source_bucket or bucket, "Key": source}, **options)
        if not answer.get("CopyObjectResult", {}).get("ETag"):
            raise UnexpectedAnswer("the copy was not confirmed with an ETag")
        _refuse_versions(answer)

    def put_object_tags(self, bucket: str, key: str, tags: dict[str, str]) -> None:
        _owned(bucket, key)
        tag_set = [{"Key": name, "Value": value} for name, value in tags.items()]
        _refuse_versions(self._send("put_object_tagging", Bucket=bucket, Key=key, Tagging={"TagSet": tag_set}))

    def get_object_tags(self, bucket: str, key: str, **version: str) -> dict[str, str]:
        try:
            answer = self._send("get_object_tagging", Bucket=bucket, Key=key, **version)
        except ProductError as exc:
            if exc.code == "NoSuchTagSet":
                return {}
            raise
        try:
            return {tag["Key"]: tag["Value"] for tag in answer["TagSet"]}
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the tags could not be understood") from None

    def delete_object_tags(self, bucket: str, key: str) -> None:
        _owned(bucket, key)
        _refuse_versions(self._send("delete_object_tagging", {200, 204}, Bucket=bucket, Key=key))

    def list_objects(
        self, bucket: str, *, version: int = 2, prefix: str | None = None, delimiter: str | None = None,
        max_keys: int | None = None, start_after: str | None = None, position: str | None = None,
    ) -> dict[str, Any]:
        """One page. ``position`` is the previous page's ``next``."""
        options: dict[str, Any] = {"Prefix": prefix, "Delimiter": delimiter, "MaxKeys": max_keys}
        if version == 2:
            options.update(StartAfter=start_after, ContinuationToken=position)
        else:
            options.update(Marker=position)
        answer = self._send(
            "list_objects_v2" if version == 2 else "list_objects", Bucket=bucket,
            **{name: value for name, value in options.items() if value is not None},
        )
        try:
            keys = [entry["Key"] for entry in answer.get("Contents", [])]
            prefixes = [entry["Prefix"] for entry in answer.get("CommonPrefixes", [])]
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the listing could not be understood") from None
        if version == 2:
            following = answer.get("NextContinuationToken")
        else:  # AWS sends NextMarker only with a delimiter; otherwise the last key continues the listing
            following = answer.get("NextMarker") or (keys[-1] if keys else None)
        return {"keys": keys, "prefixes": prefixes, "truncated": answer.get("IsTruncated") is True, "next": following,
                "count": answer.get("KeyCount")}

    # Upload IDs stay out of the evidence: whoever knows one and may write can add to the upload.

    def create_upload(self, bucket: str, key: str, metadata: dict[str, str], tags: dict[str, str] | None = None) -> str:
        _owned(bucket, key)
        more = {"Tagging": urlencode(tags)} if tags else {}
        upload_id = self._send("create_multipart_upload", Bucket=bucket, Key=key, Metadata=metadata, **more).get("UploadId")
        if not upload_id:
            raise UnexpectedAnswer("the upload was started without an ID")
        return upload_id

    def upload_part(self, bucket: str, key: str, upload_id: str, number: int, body: bytes) -> dict[str, Any]:
        """Returns what completing the upload needs to know about this part."""
        _owned(bucket, key)
        if len(body) > self.max_object_size_bytes:
            raise RequestNotSent("the part is larger than the configured limit")
        answer = self._send("upload_part", Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=number, Body=body)
        if not answer.get("ETag"):
            raise UnexpectedAnswer("the part was not confirmed with an ETag")
        return {"PartNumber": number, "ETag": answer["ETag"]}

    def complete_upload(self, bucket: str, key: str, upload_id: str, parts: list[dict[str, Any]]) -> None:
        _refuse_versions(self._complete(bucket, key, upload_id, parts))

    def complete_version(self, bucket: str, key: str, upload_id: str, parts: list[dict[str, Any]]) -> str | None:
        """The same in a bucket that keeps versions. The ID of the new version, or None if the service named none."""
        return self._complete(bucket, key, upload_id, parts).get("VersionId")

    def _complete(self, bucket: str, key: str, upload_id: str, parts: list[dict[str, Any]]) -> dict[str, Any]:
        _owned(bucket, key)
        answer = self._send(
            "complete_multipart_upload", Bucket=bucket, Key=key, UploadId=upload_id, MultipartUpload={"Parts": parts}
        )
        if not answer.get("ETag"):
            raise UnexpectedAnswer("the completion was not confirmed with an ETag")
        return answer

    def copy_part(
        self, bucket: str, source: str, key: str, upload_id: str, number: int, first: int, last: int,
        source_bucket: str | None = None,
    ) -> dict[str, Any]:
        """Like upload_part, with bytes ``first`` to ``last`` of an object that is already in the cluster."""
        _owned(source_bucket or bucket, source)
        _owned(bucket, key)
        answer = self._send(
            "upload_part_copy", Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=number,
            CopySource={"Bucket": source_bucket or bucket, "Key": source}, CopySourceRange=f"bytes={first}-{last}",
        )
        etag = answer.get("CopyPartResult", {}).get("ETag")
        if not etag:
            raise UnexpectedAnswer("the copied part was not confirmed with an ETag")
        return {"PartNumber": number, "ETag": etag}

    def abort_upload(self, bucket: str, key: str, upload_id: str) -> None:
        _owned(bucket, key)
        self._send("abort_multipart_upload", Bucket=bucket, Key=key, UploadId=upload_id)

    def abort_uploads(self, name: str, upload_ids: list[str]) -> None:
        """Cleanup primitive, with the IDs that the ownership check has just seen."""
        bucket, _, key = name.partition("/")
        for upload_id in upload_ids:
            self.abort_upload(bucket, key, upload_id)

    def list_parts(self, bucket: str, key: str, upload_id: str) -> list[tuple[int, int]]:
        """Number and size of each part."""
        answer = self._send("list_parts", Bucket=bucket, Key=key, UploadId=upload_id)
        try:
            parts = [(part["PartNumber"], part["Size"]) for part in answer.get("Parts", [])]
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the parts could not be understood") from None
        if answer.get("IsTruncated") is not False:
            raise UnexpectedAnswer("there may be more parts than this run uploaded")
        return parts

    def list_uploads(self, bucket: str, key: str) -> list[str]:
        """IDs of the unfinished uploads for exactly this key. An incomplete list must never look like "none"."""
        answer = self._send("list_multipart_uploads", Bucket=bucket, Prefix=key)
        try:
            uploads = [upload["UploadId"] for upload in answer.get("Uploads", []) if upload["Key"] == key]
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the uploads could not be understood") from None
        if answer.get("IsTruncated") is not False:  # it must say so; an empty answer proves nothing
            raise UnexpectedAnswer("the list of uploads may not be complete")
        return uploads

    def uploads_page(
        self, bucket: str, *, prefix: str | None = None, page_size: int | None = None, position: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """One page of unfinished uploads, for a test of the listing itself. ``position`` is the previous page's ``next``."""
        options = {"Prefix": prefix, "MaxUploads": page_size, **(position or {})}
        answer = self._send("list_multipart_uploads", Bucket=bucket, **{k: v for k, v in options.items() if v is not None})
        following = {"KeyMarker": answer.get("NextKeyMarker"), "UploadIdMarker": answer.get("NextUploadIdMarker")}
        try:
            keys = [upload["Key"] for upload in answer.get("Uploads", [])]
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the uploads could not be understood") from None
        return {"keys": keys, "truncated": answer.get("IsTruncated") is True, "next": {k: v for k, v in following.items() if v}}

    def read_bucket_policy(self, bucket: str) -> dict[str, Any] | None:
        try:
            text = self._send("get_bucket_policy", Bucket=bucket).get("Policy")
        except AdapterError as exc:
            if exc.code == "NoSuchBucketPolicy":
                return None
            raise
        return _policy_document(text)

    def read_own_policy(self) -> dict[str, Any]:
        """The policy of the credential in use. The rest of the answer, such as bucket names, is dropped."""
        return _policy_document(self._admin_read(ACCOUNT_INFO_PATH)[1].get("Policy"))

    def head_object(self, bucket: str, key: str) -> dict[str, Any]:
        answer = self._send("head_object", Bucket=bucket, Key=key)
        _refuse_versions(answer)
        return {"content_length": answer.get("ContentLength"), "metadata": _metadata(answer)}

    # Buckets that keep versions. The methods above refuse them, so that hiding a file never counts as deleting it.

    def enable_versioning(self, name: str) -> None:
        _owned(name)
        self._send("put_bucket_versioning", Bucket=name, VersioningConfiguration={"Status": "Enabled"})

    def versioning(self, name: str) -> str:
        status = self._send("get_bucket_versioning", Bucket=name).get("Status", "never enabled")
        if status not in ("Enabled", "Suspended", "never enabled"):
            raise UnexpectedAnswer("the versioning status could not be understood")
        return status

    def put_version(self, bucket: str, key: str, body: bytes, metadata: dict[str, str], tags: dict[str, str] | None = None) -> str | None:
        """The ID of the new version, or None if the service named none."""
        _owned(bucket, key)
        if len(body) > self.max_object_size_bytes:
            raise RequestNotSent("object is larger than the configured limit")
        answer = self._send("put_object", Bucket=bucket, Key=key, Body=body, Metadata=metadata, **({"Tagging": urlencode(tags)} if tags else {}))
        if not answer.get("ETag"):
            raise UnexpectedAnswer("the write was not confirmed with an ETag")
        return answer.get("VersionId")

    def tag_version(self, bucket: str, key: str, version: str, tags: dict[str, str]) -> None:
        _owned(bucket, key)
        tag_set = [{"Key": name, "Value": value} for name, value in tags.items()]
        self._send("put_object_tagging", Bucket=bucket, Key=key, VersionId=version, Tagging={"TagSet": tag_set})

    def version_tags(self, bucket: str, key: str, version: str) -> dict[str, str]:
        return self.get_object_tags(bucket, key, VersionId=version)

    def replication_status(self, bucket: str, key: str, version: str) -> str:
        """PENDING, COMPLETED or FAILED on the source, REPLICA on a copy. Asking the source makes AIStor retry."""
        status = self._send("head_object", Bucket=bucket, Key=key, VersionId=version).get("ReplicationStatus", "none")
        return status if re.fullmatch(r"[A-Za-z-]{1,20}", status) else "unclear"

    def replication_rules(self, bucket: str) -> list[dict[str, Any]]:
        """What matters about each rule. A role that names a target could send the copies elsewhere."""
        self._permanent_deletes: list[bool] = []
        try:
            found = self._send("get_bucket_replication", Bucket=bucket)
        except ProductError as exc:
            if exc.code == "ReplicationConfigurationNotFoundError":
                return []
            raise
        try:
            return [
                {
                    "enabled": rule["Status"] == "Enabled", "all_files": _empty(rule.get("Prefix")) and _empty(rule.get("Filter")),
                    "delete_markers": rule.get("DeleteMarkerReplication", {}).get("Status") == "Enabled",
                    "permanent_deletes": permanent, "other_target": not _empty(found["ReplicationConfiguration"].get("Role")),
                    "destination": rule["Destination"]["Bucket"],
                }
                for rule, permanent in zip(found["ReplicationConfiguration"]["Rules"], self._permanent_deletes, strict=True)
            ]
        except (KeyError, TypeError, AttributeError, ValueError):
            raise UnexpectedAnswer("the replication rules could not be understood") from None

    def is_fixed_bucket(self, name: str) -> bool:
        try:
            return self.bucket_tags(name).get(FIXED_TAG[0]) == FIXED_TAG[1]
        except ProductError as exc:
            if exc.code == "NoSuchTagSet":
                return False
            raise

    def list_versions(self, bucket: str, key: str | None = None) -> dict[str, Any]:
        """Version IDs of one name, or of the whole bucket. An incomplete list must never look like "none"."""
        answer = self._send("list_object_versions", Bucket=bucket, **({"Prefix": key} if key else {}))
        try:
            files, markers = (
                [(entry["VersionId"], entry.get("IsLatest") is True) for entry in answer.get(kind, []) if key in (None, entry["Key"])]
                for kind in ("Versions", "DeleteMarkers")
            )
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the versions could not be understood") from None
        if answer.get("IsTruncated") is not False:
            raise UnexpectedAnswer("the list of versions may not be complete")
        return {
            "files": [version for version, _ in files], "markers": [version for version, _ in markers],
            "newest": [version for version, newest in files + markers if newest],
        }

    def read_version(self, bucket: str, key: str, version: str | None = None) -> dict[str, Any]:
        """One version, or the current one. "Not found" and "hidden by a delete marker" are answers here, not errors."""
        try:
            answer = self._send("get_object", Bucket=bucket, Key=key, **({"VersionId": version} if version else {}))
        except (BucketVersioned, ProductError) as exc:
            status = self.last_answer.get("http_status")
            if status not in (404, 405):
                raise
            return {"status": status, "body": None, "hidden": isinstance(exc, BucketVersioned)}
        return {"status": 200, "body": self._content(answer), "hidden": False}

    def version_metadata(self, bucket: str, key: str, version: str) -> dict[str, str]:
        return _metadata(self._send("head_object", Bucket=bucket, Key=key, VersionId=version))

    def hide_object(self, bucket: str, key: str) -> dict[str, Any]:
        """A delete that names no version. In a bucket that keeps versions it only adds a delete marker."""
        _owned(bucket, key)
        answer = self._send("delete_object", Bucket=bucket, Key=key)
        return {"marker": answer.get("DeleteMarker") is True, "version": answer.get("VersionId")}

    def delete_versions(self, name: str, versions: list[str]) -> None:
        """Permanent. The caller has just seen these IDs and proved ownership."""
        bucket, _, key = name.partition("/")
        _owned(bucket, key)
        if not all(versions):  # without an ID, the request would only hide the file
            raise RequestNotSent("a version to delete has no ID")
        for version in versions:
            self._send("delete_object", Bucket=bucket, Key=key, VersionId=version)

    def stored_checksum(self, bucket: str, key: str) -> str | None:
        """The SHA-256 checksum that the service keeps with the object, in base64."""
        return self._send("head_object", Bucket=bucket, Key=key, ChecksumMode="ENABLED").get("ChecksumSHA256")

    # Presigned links stay out of the evidence too: whoever knows one can use it until it expires.

    def presign(self, method: str, bucket: str, key: str, seconds: int, metadata: dict[str, str] | None = None) -> str:
        """The signature part of a link. Sends nothing. With ``metadata``, the link needs exactly these headers."""
        _owned(bucket, key)
        parameters: dict[str, Any] = {"Bucket": bucket, "Key": key, **({"Metadata": metadata} if metadata else {})}
        operation = "put_object" if metadata else "get_object"  # only decides which headers can be signed
        link = self._client.generate_presigned_url(operation, Params=parameters, ExpiresIn=seconds, HttpMethod=method)
        return link.partition("?")[2]

    def use_link(
        self, method: str, bucket: str, key: str, signature: str, body: bytes = b"", metadata: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Send one request with no credential but the link. A refusal is an answer here, not an error."""
        _owned(bucket, key)
        if len(body) > self.max_object_size_bytes:
            raise RequestNotSent("object is larger than the configured limit")
        self.last_answer = {}
        headers = {"User-Agent": "aistor-validation", **{f"x-amz-meta-{k}": v for k, v in (metadata or {}).items()}}
        url = f"{self._endpoint}/{quote(bucket)}/{quote(key)}" + (f"?{signature}" if signature else "")
        with _transport_errors():
            request = AWSRequest(method, url, headers=headers, data=body or None, stream_output=True)
            response = self._http.send(request.prepare())
        metadata_out = {"HTTPStatusCode": response.status_code, "HTTPHeaders": response.headers}
        self._remember(metadata_out)
        announced = response.headers.get("Content-Length", "")
        content = self._read_body(response.raw, self.max_object_size_bytes, int(announced) if announced.isdecimal() else None)
        if response.status_code >= 500 or response.status_code in BUSY_STATUSES:
            raise _service_error("use_link", {"ResponseMetadata": metadata_out})
        if not _from_s3(metadata_out) or (response.status_code != 200 and response.status_code < 400):
            raise UnexpectedAnswer("the answer did not come from S3")
        if response.headers.get("x-amz-version-id"):
            raise BucketVersioned("the bucket keeps versions")
        return {"status": response.status_code, "body": content, "etag": response.headers.get("ETag")}

    def put_with_link(self, bucket: str, key: str, signature: str, body: bytes, metadata: dict[str, str]) -> None:
        """An upload that must work, so a refusal is an error."""
        answer = self.use_link("PUT", bucket, key, signature, body, metadata)
        status = answer["status"]
        if status in (401, 403):
            raise PermissionDenied("the service refused the link")
        if status != 200:
            error = ProductError("the service refused the upload")
            error.refused = True
            raise error
        if not answer["etag"]:
            raise UnexpectedAnswer("the write was not confirmed with an ETag")

    def inspect_resource(self, resource_type: str, name: str) -> dict[str, Any]:
        """Existence and marker. Only a "not found" answer to HEAD means absent; anything unclear raises."""
        absent = {"exists": False, "ownership_marker": None}
        if resource_type == "object":
            bucket, _, key = name.partition("/")
            try:
                marker = self.head_object(bucket, key)["metadata"].get(MARKER_TAG)
            except ResourceNotFound:
                return absent
        elif resource_type == "bucket":
            try:
                self._send("head_bucket", Bucket=name)
            except ResourceNotFound:
                return absent
            marker = self._bucket_marker(name)
        elif resource_type == "upload":
            # An upload cannot show a marker. It is ours if it is for our key in a bucket with our marker.
            bucket, _, key = name.partition("/")
            if FIXED_BUCKET.fullmatch(bucket):  # no run's marker is on it, so the caller must decide by the name
                fixed, upload_ids = self.is_fixed_bucket(bucket), self.list_uploads(bucket, key)
                return {"exists": bool(upload_ids), "ownership_marker": None, "upload_ids": upload_ids, "in_fixed_bucket": fixed}
            found = self.inspect_resource("bucket", bucket)
            upload_ids = self.list_uploads(bucket, key) if found["exists"] else []
            return {**(found if upload_ids else absent), "upload_ids": upload_ids}
        elif resource_type == "versions":
            # The bucket and every stored version must carry the same marker; otherwise this names none, so that nobody can
            # take one of them for all. A delete marker carries none, so for it the marked bucket and our key decide.
            bucket, _, key = name.partition("/")
            found = self.inspect_resource("bucket", bucket)
            listed = self.list_versions(bucket, key) if found["exists"] else {"files": [], "markers": []}
            versions = listed["files"] + listed["markers"]
            if not versions:
                return {**absent, "versions": []}
            carried = {found["ownership_marker"], *(self.version_metadata(bucket, key, v).get(MARKER_TAG) for v in listed["files"])}
            return {"exists": True, "ownership_marker": carried.pop() if len(carried) == 1 else None, "versions": versions}
        elif resource_type == "replicated":
            # Nobody's run owns the bucket. Every stored version must carry the same marker; "only_markers" says that
            # there is no stored version to ask, so that the caller must decide by the name.
            bucket, _, key = name.partition("/")
            listed = self.list_versions(bucket, key)
            versions = listed["files"] + listed["markers"]
            if not versions:
                return {**absent, "versions": [], "only_markers": False}
            carried = {self.version_metadata(bucket, key, v).get(MARKER_TAG) for v in listed["files"]}
            fixed = self.is_fixed_bucket(bucket)
            return {"exists": True, "ownership_marker": carried.pop() if fixed and len(carried) == 1 else None,
                    "versions": versions, "only_markers": fixed and not listed["files"]}
        else:
            raise ValueError("unsupported resource type")
        return {"exists": True, "ownership_marker": marker}

    def _bucket_marker(self, name: str) -> str | None:
        try:
            answer = self._send("get_bucket_tagging", Bucket=name)
        except ResourceNotFound:  # but HeadBucket has just found it
            raise UnexpectedAnswer("the service gave contradictory answers about the bucket") from None
        except ProductError as exc:
            if exc.code == "NoSuchTagSet":
                return None
            raise
        try:
            return {tag["Key"]: tag["Value"] for tag in answer["TagSet"]}.get(MARKER_TAG)
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the tags could not be understood") from None

    def delete_object(self, bucket: str, key: str) -> None:
        _owned(bucket, key)
        _refuse_versions(self._send("delete_object", Bucket=bucket, Key=key))

    def delete_objects(self, bucket: str, keys: list[str]) -> dict[str, Any]:
        """Names that the service reports as deleted, and error codes for the others."""
        for key in keys:
            _owned(bucket, key)
        answer = self._send("delete_objects", Bucket=bucket, Delete={"Objects": [{"Key": key} for key in keys]})
        try:
            deleted = [entry["Key"] for entry in answer.get("Deleted", [])]
            errors = {entry["Key"]: str(entry.get("Code", "")) for entry in answer.get("Errors", [])}
        except (KeyError, TypeError):
            raise UnexpectedAnswer("the result of the delete could not be understood") from None
        for entry in answer.get("Deleted", []):
            _refuse_versions(entry)
        return {"deleted": deleted, "errors": {k: v if ERROR_CODE.fullmatch(v) else "unknown" for k, v in errors.items()}}

    def delete_bucket(self, name: str) -> None:
        _owned(name)
        self._send("delete_bucket", Bucket=name)

    def delete_resource(self, resource_type: str, name: str) -> None:
        """Cleanup primitive; callers must prove registry ownership first."""
        if resource_type == "bucket":
            self.delete_bucket(name)
        elif resource_type == "object":
            bucket, _, key = name.partition("/")
            self.delete_object(bucket, key)
        else:
            raise ValueError("unsupported resource type")

    # -- one request -------------------------------------------------------------

    def _send(self, operation: str, accept: set[int] | None = None, client: Any = None, /, **parameters: Any) -> dict[str, Any]:
        """Send once and translate the result. SDK error text is dropped: it can hold URLs and names."""
        self.last_answer = {}
        with _transport_errors():
            try:
                answer = getattr(client or self._client, operation)(**parameters)
            except sdk.ClientError as exc:
                metadata = exc.response.get("ResponseMetadata", {})
                error = _service_error(operation, exc.response)
                if self._sent_status == 200 and _from_s3(metadata):
                    metadata = {**metadata, "HTTPStatusCode": 200}
                    error = _error_in_success(str(exc.response.get("Error", {}).get("Code", "")))
                self._remember(metadata)
                raise error from None
        metadata = answer["ResponseMetadata"]
        self._remember(metadata)
        if not _from_s3(metadata) or metadata["HTTPStatusCode"] not in (accept or SUCCESS_STATUS.get(operation, {200})):
            raise UnexpectedAnswer("the answer is not a normal S3 success")
        return answer

    def _note_status(self, response_dict: dict[str, Any], **_: Any) -> None:
        """The status as sent. S3 can answer 200 with an error in the body, and boto3 then reports 500."""
        self._sent_status = response_dict["status_code"]
        try:
            self.clock_difference = parsedate_to_datetime(response_dict["headers"]["Date"]).timestamp() - time.time()
        except (KeyError, TypeError, ValueError):
            self.clock_difference = None

    def _note_permanent_deletes(self, response_dict: dict[str, Any], **_: Any) -> None:
        """AIStor's own setting DeleteReplication, for each rule. S3 does not have it, so boto3 drops it."""
        try:
            rules = ElementTree.fromstring(response_dict["body"]).findall("{*}Rule")
        except ElementTree.ParseError:
            return  # boto3 reports it
        self._permanent_deletes = [rule.findtext("{*}DeleteReplication/{*}Status") == "Enabled" for rule in rules]

    def _remember(self, metadata: dict[str, Any]) -> None:
        """Facts about the last answer, for evidence. The server controls the ID, so check its form."""
        request_id = str(metadata.get("HTTPHeaders", {}).get("x-amz-request-id", ""))
        self.last_answer = {"http_status": metadata["HTTPStatusCode"]} if metadata.get("HTTPStatusCode") else {}
        if re.fullmatch(r"[A-Za-z0-9._:+/=-]{1,128}", request_id):
            self.last_answer["request_id"] = request_id


@contextmanager
def _transport_errors() -> Iterator[None]:
    """Translate every way a request can fail without a usable answer. The SDK's text is dropped."""
    try:
        yield
    except AdapterError:
        raise
    except (sdk.ConnectTimeoutError, sdk.EndpointConnectionError):
        raise RequestNotSent("no connection was made") from None
    except sdk.ReadTimeoutError:
        raise RequestTimeout("no complete answer within the limit") from None
    except sdk.ParamValidationError:
        raise _rejected_locally() from None
    except (sdk.HTTPClientError, sdk.ConnectionError):  # includes TLS failures and closed connections
        raise ResponseLost("the connection failed; the request may have been applied") from None
    except HTTPError:  # boto3 does not translate a failure while reading an error body
        raise ResponseLost("the answer was not received completely") from None
    except Exception:  # boto3 also raises plain ValueError and KeyError for malformed answers
        raise UnexpectedAnswer("the answer could not be understood") from None


def _same_error_form(response_dict: dict[str, Any], **_: Any) -> None:
    """boto3 finds the error code of a login service only inside <ErrorResponse>. S3 sends <Error> alone, and AIStor might too."""
    body = response_dict["body"]
    if response_dict["status_code"] >= 400 and b"<ErrorResponse" not in body and (start := body.find(b"<Error>")) >= 0:
        response_dict["body"] = b"<ErrorResponse>" + body[start:] + b"</ErrorResponse>"


def _filled(value: str) -> str:
    """Without a session token it would not be a temporary login, and a test of the token would test nothing."""
    if not value:
        raise KeyError
    return value


def _empty(value: Any) -> bool:
    """A filter that leaves nothing out."""
    if isinstance(value, dict):
        return all(map(_empty, value.values()))
    return not value


def _metadata(answer: dict[str, Any]) -> dict[str, str]:
    """Header names have no case, so a server or proxy may return "Test-Run-Id" for "test-run-id"."""
    received = answer.get("Metadata", {})
    metadata = {name.lower(): value for name, value in received.items()}
    if len(metadata) != len(received):
        raise UnexpectedAnswer("two metadata names differ only in case")
    return metadata


def _from_s3(metadata: dict[str, Any]) -> bool:
    return bool(metadata.get("HTTPHeaders", {}).get("x-amz-request-id"))


def _error_in_success(code: str) -> AdapterError:
    """An error in the body of a 200 answer. The service had begun to report success, so the result is open."""
    if not ERROR_CODE.fullmatch(code):  # boto3 also calls a success an error if it cannot read it
        return UnexpectedAnswer("the answer could not be understood")
    if code in AUTHORIZATION_CODES:
        error: AdapterError = PermissionDenied("the service refused the credential or permission")
    elif code == "XMinioStorageFull":
        error = StorageFull("the cluster reports that its storage is full")
    elif code in BUSY_CODES:
        error = ServiceBusy("the service is busy")
    else:
        error = ProductError("the service returned an error")
        error.refused = code in REFUSED_COMPLETIONS
    error.may_have_applied = True
    error.code = code
    return error


def _service_error(operation: str, response: dict[str, Any]) -> AdapterError:
    metadata = response.get("ResponseMetadata", {})
    status = metadata.get("HTTPStatusCode", 0)
    code = str(response.get("Error", {}).get("Code", ""))
    if not _from_s3(metadata) or status < 400:
        # A load balancer's 404 must never count as proof that a resource is gone.
        return UnexpectedAnswer("the answer did not come from S3")
    if metadata.get("HTTPHeaders", {}).get("x-amz-delete-marker") == "true":
        return BucketVersioned("the object is hidden by a delete marker, not gone")
    if status == 507:
        error: AdapterError = StorageFull("the cluster reports that its storage is full")
    elif status >= 500:  # whatever the code says, a server fault leaves the result open
        busy = code in BUSY_CODES or status in BUSY_STATUSES
        error = ServiceBusy("the service is busy") if busy else ProductError("the service returned an error")
    elif code in {"BucketAlreadyExists", "BucketAlreadyOwnedByYou"}:
        error = ResourceAlreadyExists("the bucket already exists")
    elif code == "BucketNotEmpty":
        error = BucketNotEmpty("the bucket is not empty")
    elif code in AUTHORIZATION_CODES or status in (401, 403):
        error = PermissionDenied("the service refused the credential or permission")
    elif status == 404 and (
        code in {"NoSuchBucket", "NotFound", "404"} or (code == "NoSuchKey" and operation in OBJECT_OPERATIONS)
    ):
        error = ResourceNotFound("the resource does not exist")
    elif code in BUSY_CODES or status in BUSY_STATUSES:
        error = ServiceBusy("the service is busy")
    else:
        error = ProductError("the service returned an error")
    # The service controls this text, so keep it only when it looks like an S3 error code.
    if ERROR_CODE.fullmatch(code):
        error.code = code
    elif isinstance(error, PermissionDenied) and not operation.startswith("head_"):  # only HEAD has no body to say why
        error.code = "UnclearAnswer"
    error.refused = isinstance(error, ProductError) and status < 500
    return error


def _depth(value: Any) -> int:
    children = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    return 1 + max(map(_depth, children), default=0)


def _policy_document(value: Any) -> dict[str, Any]:
    try:
        document = json.loads(value) if isinstance(value, str) else value
        text = json.dumps(document, allow_nan=False)
        if isinstance(document, dict) and len(text) <= MAX_POLICY_BYTES and _depth(document) <= MAX_POLICY_DEPTH:
            return document
    except (ValueError, RecursionError):
        pass
    raise UnexpectedAnswer("the policy could not be understood")


def _refuse_versions(answer: dict[str, Any]) -> None:
    """Treat any version ID, even "null", as versioned. The policy grants nothing that could remove versions."""
    if answer.get("VersionId") or answer.get("DeleteMarker"):
        raise BucketVersioned("the bucket keeps versions")


def _rejected_locally() -> AdapterError:
    error = AdapterError("the request is not valid")
    error.may_have_applied = error.sent = False
    return error


def _owned(bucket: str, key: str | None = None) -> None:
    """Last line of defence: refuse to change anything outside the framework's names."""
    if not bucket.startswith(OWNED_PREFIX) or (key is not None and not key.startswith(OWNED_PREFIX)):
        raise _rejected_locally()


def _never_retry(**_: Any) -> bool:
    return False  # the first answer that is not None decides


def _never_redirect(params: dict[str, Any], **_: Any) -> None:
    """Tell boto3's region redirector that its one redirect is already used up."""
    params["context"].setdefault("s3_redirect", {})["redirected"] = True
