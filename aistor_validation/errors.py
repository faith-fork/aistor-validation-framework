"""Adapter error taxonomy.

``category`` decides how the engine classifies a scenario. ``may_have_applied`` says
whether a mutation could have taken effect although the caller saw an error; when
unsure an adapter must leave it True. ``refused`` is True only if the service clearly said no, so that
the refusal itself is an observation. ``sent`` is False only if the request never left this host.
``sent_by`` names the tenant user whose request it was; None means the runner's own user.
"""

from __future__ import annotations


AUTHORIZATION_CODES = {
    "AccessDenied", "ExpiredToken", "InvalidAccessKeyId", "InvalidToken", "InvalidTokenId", "RequestTimeTooSkewed", "SignatureDoesNotMatch",
}
BUSY_CODES = {
    "OperationAborted", "RequestTimeout", "ServiceUnavailable", "SlowDown", "TooManyRequests", "XMinioServerNotInitialized",
}


class AdapterError(RuntimeError):
    code = "AdapterError"
    category = "framework"
    may_have_applied = True
    refused = False
    sent = True
    sent_by: str | None = None

    @property
    def had_no_effect(self) -> bool:
        return self.refused or not self.may_have_applied


class SetupNotAsApproved(AdapterError):
    """What was set up by hand differs from the profile. Found before anything was written."""

    code = "SetupNotAsApproved"
    category = "setup"


class ProductError(AdapterError):
    """The service answered, and the answer was wrong for a supported request."""

    code = "ProductError"
    category = "product"


class ResourceNotFound(ProductError):
    code = "NotFound"
    may_have_applied = False


class BucketNotEmpty(ProductError):
    code = "BucketNotEmpty"
    may_have_applied = False


class ResourceAlreadyExists(AdapterError):
    """A create hit an existing resource, so that resource is not ours."""

    code = "ResourceAlreadyExists"
    category = "conflict"
    may_have_applied = False


class PermissionDenied(AdapterError):
    code = "AccessDenied"
    category = "authorization"
    may_have_applied = False


class RequestNotSent(AdapterError):
    code = "RequestNotSent"
    category = "connectivity"
    may_have_applied = False
    sent = False


class RequestTimeout(AdapterError):
    code = "RequestTimeout"
    category = "connectivity"


class ResponseLost(AdapterError):
    code = "ResponseLost"
    category = "connectivity"


class ServiceBusy(AdapterError):
    code = "ServiceBusy"
    category = "connectivity"


class BucketVersioned(AdapterError):
    """A delete would only hide the object, so nothing here can be called deleted."""

    code = "BucketVersioned"
    category = "versioned"


class StorageFull(AdapterError):
    """The cluster reports no room for the write. That is its condition, not a wrong answer."""

    code = "StorageFull"
    category = "capacity"


class LoginMissing(AdapterError):
    """Only a tenant itself can look at its keys and delete them, and its credential was not given."""

    code = "TenantCredentialMissing"
    category = "authorization"
    may_have_applied = sent = False


class RoleIgnored(AdapterError):
    """The cluster gave a login for the asking user instead of the one that was asked for. That breaks nothing, but shows nothing either."""

    code = "RoleIgnored"
    category = "ignored"


class ClocksDiffer(AdapterError):
    """An access key ends at a time that this host sets, so its end can only be tested if the cluster has the same time."""

    code = "ClocksDiffer"
    category = "clocks"


class ControlFailed(AdapterError):
    """A tenant that nobody changed was refused as well, so a refusal says nothing about the change."""

    code = "ControlFailed"
    category = "control"


class OthersChanged(AdapterError):
    """Users, groups or policies of others are not as before a test that changes its own. Nobody knows who did it."""

    code = "OthersChanged"
    category = "others"


class NotOffered(Exception):
    """The cluster does not let a tenant do what the test is about, so there is nothing to test. Holds the reason."""


class AssertionMismatch(Exception):
    """An observed value did not match the scenario contract. Not an adapter error."""
