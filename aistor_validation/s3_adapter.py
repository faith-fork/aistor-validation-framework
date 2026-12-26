"""Real S3 adapter built on boto3. The engine accepts it only against a stand-in on this machine.

boto3 is configured to send each request once, to one endpoint, with only the credentials given
here. Retries, redirects, proxies, ~/.aws files and AWS_* variables could each hide what was sent.
"""

from __future__ import annotations

import ipaddress
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import boto3
import botocore.session
from botocore import exceptions as sdk
from botocore.config import Config
from botocore.configprovider import BOTOCORE_DEFAUT_SESSION_VARIABLES
from urllib3.exceptions import HTTPError

from .errors import (
    AdapterError,
    BucketNotEmpty,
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
STAND_IN_HEADER = "x-avf-test-stand-in"
AUTHORIZATION_CODES = {
    "AccessDenied", "ExpiredToken", "InvalidAccessKeyId", "InvalidToken", "RequestTimeTooSkewed", "SignatureDoesNotMatch",
}
BUSY_CODES = {"SlowDown", "ServiceUnavailable", "TooManyRequests", "XMinioServerNotInitialized"}


class ServiceBusy(AdapterError):
    code = "ServiceBusy"
    category = "connectivity"


class UnexpectedAnswer(AdapterError):
    """Something other than S3 answered, or it tried to send us elsewhere. Proves nothing."""

    code = "UnexpectedAnswer"
    category = "connectivity"


@dataclass(frozen=True)
class Credentials:
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    session_token: str | None = field(default=None, repr=False)

    def secret_values(self) -> tuple[str, ...]:
        """Everything that must be redacted from files and terminal output."""
        return tuple(filter(None, (self.access_key, self.secret_key, self.session_token)))


class S3Adapter:
    REQUIRED_PERMISSIONS = frozenset(
        {
            "s3:CreateBucket",
            "s3:DeleteBucket",
            "s3:DeleteObject",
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
        cluster_identity: str,
        request_timeout_seconds: float,
        max_object_size_bytes: int,
        region: str = "us-east-1",
        ca_bundle: str | None = None,
    ):
        """``cluster_identity`` must come from a check of the cluster, never from the profile."""
        # Only a test server may use plain http, and only on this machine.
        self.execution_target = "LOCAL_STAND_IN" if _is_local_http(endpoint) else "AISTOR"
        self.last_answer: dict[str, Any] = {}
        self.secret_values = credentials.secret_values
        self.cluster_identity = cluster_identity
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
        self._client = boto3.session.Session(botocore_session=core).client(
            "s3",
            endpoint_url=endpoint,
            region_name=region,
            aws_access_key_id=credentials.access_key,
            aws_secret_access_key=credentials.secret_key,
            aws_session_token=credentials.session_token,
            verify=ca_bundle or True,
            config=Config(
                connect_timeout=request_timeout_seconds,
                read_timeout=request_timeout_seconds,
                retries={"total_max_attempts": 1, "mode": "standard"},
                proxies={},
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )
        events = self._client.meta.events
        events.register_first("needs-retry.s3", _never_retry)
        events.register_first("before-call.s3", _never_redirect)

    def missing_permissions(self) -> None:
        """S3 cannot list its own permissions, so this returns None for "unknown".

        A local port may be a tunnel to a real cluster, so a stand-in must first identify itself.
        """
        if self.execution_target != "LOCAL_STAND_IN":
            return
        answers: list[Any] = []

        def remember(http_response: Any, **_: Any) -> None:
            answers.append(http_response.headers.get(STAND_IN_HEADER))

        self._client.meta.events.register("after-call.s3.HeadBucket", remember, unique_id="stand-in")
        try:
            self._send("head_bucket", Bucket=f"{OWNED_PREFIX}stand-in-check")
        except ResourceNotFound:
            pass
        finally:
            self._client.meta.events.unregister("after-call.s3.HeadBucket", unique_id="stand-in")
        if answers != ["yes"]:
            raise UnexpectedAnswer("the local server is not the test stand-in")

    # -- operations --------------------------------------------------------------

    def create_bucket(self, name: str, ownership_marker: str) -> None:
        """Send the marker with the create. Whether AIStor stores it must be read back."""
        _owned(name)
        self._send(
            "create_bucket",
            Bucket=name,
            CreateBucketConfiguration={"Tags": [{"Key": MARKER_TAG, "Value": ownership_marker}]},
        )

    def put_object(self, bucket: str, key: str, body: bytes, metadata: dict[str, str]) -> None:
        _owned(bucket, key)
        if len(body) > self.max_object_size_bytes:
            raise RequestNotSent("object is larger than the configured limit")
        self._send("put_object", Bucket=bucket, Key=key, Body=body, Metadata=metadata)

    def get_object(self, bucket: str, key: str) -> bytes:
        answer = self._send("get_object", Bucket=bucket, Key=key)
        # boto3's own read() waits for a full chunk, so a slow trickle would outlast the deadline.
        stream = answer["Body"]._raw_stream
        deadline = time.monotonic() + self.request_timeout_seconds
        body = b""
        try:
            while chunk := stream.read1(65536):
                body += chunk
                if len(body) > self.max_object_size_bytes:
                    raise UnexpectedAnswer("object is larger than the configured limit")
                if time.monotonic() > deadline:
                    raise RequestTimeout("object body took too long")
        except HTTPError:
            raise ResponseLost("object body was not received completely") from None
        finally:
            stream.close()
        if len(body) != answer.get("ContentLength", len(body)):
            raise ResponseLost("object body was not received completely")
        return body

    def head_object(self, bucket: str, key: str) -> dict[str, Any]:
        answer = self._send("head_object", Bucket=bucket, Key=key)
        return {"content_length": answer["ContentLength"], "metadata": dict(answer.get("Metadata", {}))}

    def inspect_resource(self, resource_type: str, name: str) -> dict[str, Any]:
        """Existence and marker. Only an S3 "not found" means absent; anything unclear raises."""
        try:
            if resource_type == "object":
                bucket, _, key = name.partition("/")
                marker = self.head_object(bucket, key)["metadata"].get(MARKER_TAG)
            elif resource_type == "bucket":
                self._send("head_bucket", Bucket=name)
                marker = self._bucket_marker(name)
            else:
                raise ValueError("unsupported resource type")
        except ResourceNotFound:
            return {"exists": False, "ownership_marker": None}
        return {"exists": True, "ownership_marker": marker}

    def _bucket_marker(self, name: str) -> str | None:
        try:
            tags = self._send("get_bucket_tagging", Bucket=name)["TagSet"]
        except ProductError as exc:
            if exc.code == "NoSuchTagSet":
                return None
            raise
        return next((tag["Value"] for tag in tags if tag["Key"] == MARKER_TAG), None)

    def delete_object(self, bucket: str, key: str) -> None:
        _owned(bucket, key)
        self._send("delete_object", Bucket=bucket, Key=key)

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

    def _send(self, operation: str, **parameters: Any) -> dict[str, Any]:
        """Send once and translate the result. SDK error text is dropped: it can hold URLs and names."""
        try:
            answer = getattr(self._client, operation)(**parameters)
        except sdk.ClientError as exc:
            self._remember(exc.response.get("ResponseMetadata", {}))
            raise _service_error(exc.response) from None
        except (sdk.ConnectTimeoutError, sdk.EndpointConnectionError):
            raise RequestNotSent("no connection was made") from None
        except sdk.ReadTimeoutError:
            raise RequestTimeout("no complete answer within the limit") from None
        except sdk.ParamValidationError:
            raise _rejected_locally() from None
        except (sdk.HTTPClientError, sdk.ConnectionError):  # includes TLS failures and closed connections
            raise ResponseLost("the connection failed; the request may have been applied") from None
        except sdk.BotoCoreError:
            raise UnexpectedAnswer("the answer could not be understood") from None
        metadata = answer["ResponseMetadata"]
        self._remember(metadata)
        if not _from_s3(metadata) or not 200 <= metadata["HTTPStatusCode"] < 300:
            raise UnexpectedAnswer("the answer did not come from S3")
        return answer

    def _remember(self, metadata: dict[str, Any]) -> None:
        """Facts about the last answer, for evidence. The server controls the ID, so check its form."""
        request_id = str(metadata.get("HTTPHeaders", {}).get("x-amz-request-id", ""))
        self.last_answer = {"http_status": metadata["HTTPStatusCode"]} if metadata.get("HTTPStatusCode") else {}
        if re.fullmatch(r"[A-Za-z0-9._:+/=-]{1,128}", request_id):
            self.last_answer["request_id"] = request_id


def _from_s3(metadata: dict[str, Any]) -> bool:
    return bool(metadata.get("HTTPHeaders", {}).get("x-amz-request-id"))


def _service_error(response: dict[str, Any]) -> AdapterError:
    metadata = response.get("ResponseMetadata", {})
    status = metadata.get("HTTPStatusCode", 0)
    code = str(response.get("Error", {}).get("Code", ""))
    if not _from_s3(metadata) or status < 400:
        # A load balancer's 404 must never count as proof that a resource is gone.
        return UnexpectedAnswer("the answer did not come from S3")
    if code in {"BucketAlreadyExists", "BucketAlreadyOwnedByYou"}:
        error: AdapterError = ResourceAlreadyExists("the bucket already exists")
    elif code == "BucketNotEmpty":
        error = BucketNotEmpty("the bucket is not empty")
    elif code in AUTHORIZATION_CODES or status in (401, 403):
        error = PermissionDenied("the service refused the credential or permission")
    elif code in {"NoSuchBucket", "NoSuchKey", "NotFound"} or (status == 404 and code == "404"):
        error = ResourceNotFound("the resource does not exist")
    elif code in BUSY_CODES or status in (429, 503):
        error = ServiceBusy("the service is busy")
    else:
        error = ProductError("the service returned an error")
    # The service controls this text, so keep it only when it looks like an S3 error code.
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,63}", code):
        error.code = code
    return error


def _rejected_locally() -> AdapterError:
    error = AdapterError("the request is not valid")
    error.may_have_applied = False
    return error


def _owned(bucket: str, key: str | None = None) -> None:
    """Last line of defence: refuse to change anything outside the framework's names."""
    if not bucket.startswith(OWNED_PREFIX) or (key is not None and not key.startswith(OWNED_PREFIX)):
        raise _rejected_locally()


def _is_local_http(endpoint: str) -> bool:
    """Refuse unsafe endpoints; say whether this one can only be a test server."""
    parts = urlsplit(endpoint)
    try:
        loopback = ipaddress.ip_address(parts.hostname or "").is_loopback
    except ValueError:
        loopback = False
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError("the endpoint must use https")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("the endpoint must be only a scheme, host and optional port")
    return parts.scheme == "http"


def _never_retry(**_: Any) -> bool:
    return False  # the first answer that is not None decides


def _never_redirect(params: dict[str, Any], **_: Any) -> None:
    """Tell boto3's region redirector that its one redirect is already used up."""
    params["context"].setdefault("s3_redirect", {})["redirected"] = True
